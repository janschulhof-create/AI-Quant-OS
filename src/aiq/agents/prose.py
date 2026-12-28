"""Length limits for descriptive model output.

The API does not enforce `maxLength` / `maxItems` (the SDK only mentions them in the schema description), so a reply
that is a few characters or one list item too long used to be rejected as a whole after it had been billed.
`Prose` and `ProseList` shorten such a value visibly and log it. Use them ONLY for text that people read. Anything
that is executed, evaluated or defines a rule (code, parameters, entry/exit/sizing logic, enums, verdicts) keeps a
plain limit and is still rejected, because a shortened rule is a different rule.
"""
from __future__ import annotations

import logging
from typing import Any

from pydantic import BeforeValidator

log = logging.getLogger("aiq.llm")
MARK = " […]"          # no letters or digits: `claim_support` reads the text afterwards


def _clip_text(limit: int):
    def clip(v: Any) -> Any:
        if not isinstance(v, str) or len(v) <= limit:
            return v
        head = v[:limit - len(MARK) + 1]           # +1: a word that ends exactly at the cut is kept whole
        cut = head.rfind(" ")
        log.warning("model text of %d characters shortened to the limit of %d", len(v), limit)
        return (head[:cut] if cut > 0 else head[:-1]).rstrip() + MARK
    return clip


def _clip_list(limit: int):
    def clip(v: Any) -> Any:
        if not isinstance(v, list) or len(v) <= limit:
            return v
        log.warning("model list of %d items shortened to the limit of %d", len(v), limit)
        return v[:limit]
    return clip


def Prose(limit: int) -> BeforeValidator:  # noqa: N802 - used like a type: Annotated[str, Prose(400)]
    return BeforeValidator(_clip_text(limit))


def ProseList(limit: int) -> BeforeValidator:  # noqa: N802
    return BeforeValidator(_clip_list(limit))
