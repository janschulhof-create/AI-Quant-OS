/** Czech names of system states. An unknown code is shown as it is, never guessed. */
const STATES: Record<string, string> = {
  "NO TRADE": "Neobchoduje", trading: "Obchoduje",
  NORMAL: "V pořádku", HALT_NEW_ORDERS: "Nové příkazy zastaveny", CANCEL_AND_HALT: "Příkazy zrušeny a zastaveny", FLATTEN: "Uzavírání pozic",
  OK: "V pořádku", ok: "V pořádku", WARN: "Upozornění", warning: "Upozornění", CRITICAL: "Závažné", critical: "Závažné",
  error: "Chyba", info: "Informace", UNKNOWN: "Neznámý stav", FAILED: "Selhalo", failed: "Selhalo", denied: "Zamítnuto", DEAD: "Trvale selhalo",
  ACTIVE: "Aktivní", active: "Aktivní", disabled: "Vypnuto", ENABLED: "Zapnuto", true: "Zapnuto", false: "Vypnuto",
  PENDING: "Čeká", RUNNING: "Běží", DONE: "Hotovo", SUCCEEDED: "Hotovo", DEFERRED: "Odloženo",
  REJECTED: "Zamítnuto", VALIDATED: "Ověřeno", PASS: "Prošlo", FAIL: "Neprošlo", CHAMPION: "Hlavní strategie", PAPER_TRADING: "Obchoduje na papíře",
  RETIRED: "Vyřazeno", SUSPENDED: "Pozastaveno", IDEA: "Nápad", open: "Otevřený", filled: "Vyplněný", cancelled: "Zrušený",
  high: "Vysoký", medium: "Střední", low: "Nízký", viewer: "Čtenář", operator: "Operátor", admin: "Správce",
};
export const cs = (s: string): string => (Object.hasOwn(STATES, s) ? STATES[s] : s);
