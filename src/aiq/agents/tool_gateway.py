"""Tool gateway: the only way a runtime agent can affect the system.

Each agent has an explicit allow-list (config/agents/runtime_agents.yaml). Arguments are schema-validated.
A hard deny-list makes financially or operationally critical tools ungrantable to ANY agent, even if the config is
edited. Every call (allowed or denied) is appended to an audit log."""
from __future__ import annotations

import fnmatch
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, canonical, utcnow

# Never grantable to an LLM agent, whatever the configuration says.
HARD_DENY = ["execution.*", "risk.set_*", "risk.release_kill_switch", "deployment.*", "registry.authorize_live",
             "registry.transition_live*", "secrets.*", "config.write*", "holdout.*",
             "auth.*", "users.*", "owner.*"]   # dashboard accounts, sessions and owner keys are never agent tools


class ToolDenied(PermissionError):
    pass


class ToolAuditRow(Base):
    __tablename__ = "tool_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    agent: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(128))
    allowed: Mapped[int] = mapped_column(Integer)
    detail: Mapped[str] = mapped_column(Text, default="")


@dataclass
class Tool:
    name: str
    args_model: type[BaseModel]
    fn: Callable[[BaseModel], dict]


class ToolGateway:
    def __init__(self, permissions: dict[str, list[str]], sf: sessionmaker[Session]):
        self.permissions = permissions
        self.tools: dict[str, Tool] = {}
        self.sf = sf

    def register(self, tool: Tool) -> None:
        self.tools[tool.name] = tool

    def is_allowed(self, agent: str, tool: str) -> bool:
        if any(fnmatch.fnmatch(tool, pat) for pat in HARD_DENY):
            return False
        return tool in self.permissions.get(agent, [])

    def _audit(self, agent: str, tool: str, allowed: bool, detail: str) -> None:
        with self.sf.begin() as s:
            s.add(ToolAuditRow(agent=agent, tool=tool, allowed=int(allowed), detail=detail[:2000]))

    def call(self, agent: str, tool: str, args: dict) -> dict:
        if not self.is_allowed(agent, tool) or tool not in self.tools:
            self._audit(agent, tool, False, canonical(args)[:500])
            raise ToolDenied(f"agent {agent!r} may not call {tool!r}")
        t = self.tools[tool]
        parsed = t.args_model.model_validate(args)
        self._audit(agent, tool, True, parsed.model_dump_json()[:500])
        return t.fn(parsed)
