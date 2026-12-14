# Trans Scout: notes for Claude

Read PLAN.md first. It holds the decisions, the pricing function and the negotiation rules.

## What this is
A local bot that finds 6L80E GM vehicles with a failed transmission or AFM/DOD system for sale on KSL,
Facebook Marketplace and Copart near Eagle Mountain, UT. It values each vehicle as if repaired,
negotiates lowball offers on FB/KSL, and shows everything in a phone web app (PWA reached through Tailscale).

## Hard rules
- **Runs fully locally.** Runtime AI is Ollama on this PC's GPU. Never add calls to the Claude/Anthropic API
  or any cloud LLM at runtime.
- **Copart is view-only and logged out.** Never write code that logs in, bids, buys, watchlists or messages on
  Copart. Qualifying lots are listed in the app by lot number; the user decides.
- **Messaging limits:** at most 2 counters per conversation, never offer above walk_away, one conversation per
  listing and per seller, messages only 8am-9pm, daily caps from settings.toml. Respect `approve_mode`.
- **Above target:** ask the user (push with buttons). **On accept:** stop and hand off. Never arrange pickup.
- **Be gentle with sites:** cadence, jitter and backoff come from settings.toml. On any captcha or checkpoint,
  stop that collector and back off. Never add captcha solving or fingerprint-evasion tricks.
- **Secrets** live in `.env` and browser profiles in `data/`; both are gitignored. Never commit them.
- **The app is private:** bind it to localhost and the Tailscale interface only. Never expose it publicly.

## Conventions
- Python 3.12, type hints, frozen dataclasses in `trans_scout/models.py`, small modules (<400 lines).
- `pricing/` and `negotiation/state.py` are pure functions with no I/O. Change them only with tests.
- Every tunable number lives in `config/settings.toml`; fitment data lives in `config/fitment.yaml`.
- Tests: `pytest`. Collectors are tested against saved fixtures in `tests/fixtures/`, never live sites.

## How to add a site
1. Save sample search and listing pages to `tests/fixtures/<site>/`.
2. Write `trans_scout/collectors/<site>.py` implementing `Collector`.
3. Add parser tests against the fixtures.
4. Register the collector and its cadence in `config/settings.toml`.

## How to fix a broken collector
Save the new page as a fixture, update the parser until the tests pass, then run one live search by hand.
