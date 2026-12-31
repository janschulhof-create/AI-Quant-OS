# Dashboard redesign: evidence (2026-12-31)

Owner's request: a modern, clear and interactive dashboard. Scope: `frontend/` and read-only fields (`days`, `drift_band`,
`yearly_month`) in `GET /api/holding`. No change to authentication, roles, the kill switch rules, risk limits or trading.
No new dependency. System codes and messages from the backend stay in English; the interface around them is Czech, and
the original code of a state is in its tooltip.

## Browser check
Headless Chromium against the built dashboard and the real backend with SYNTHETIC prices (260 calendar days, and 4 days):
12 pages (every page except sign-in and the strategy detail) at 1360 px light, 1360 px dark and 390 px. No page error, no console or CSP error, no sideways scrolling.

Interactions checked: the period switch changes the result and the chart; the comparison shows both series in one readout;
the dark theme is remembered; a table sorts both ways, searches, and opens and closes a row; a failed refresh is
announced; the phone menu opens and closes after a choice; sign-in returns to the requested page (menu pages and the strategy detail) and never leaves the app.

Chart colours checked for colour-blind readers (blue and orange, separation 26.6 light and 27.5 dark, limit 8).

## Independent review (2026-12-31, commit `6ee64f8`)
No critical or high finding, 1 medium, 6 low. Fixed: the system tile on the start page now includes the last full check and both
record chains and shows the worst state (medium); the refresh warning is cleared when its data leave the screen; search also
matches Czech states and local dates; the safety statement is visible text on every page; the strategy detail is kept after
sign-in; documents corrected. The start page asks for the system state every 5 minutes, because each answer re-checks the chains.
