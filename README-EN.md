# Virtual Wealth (VirtualNet) — Prepaid Card Bank + Store, Python Standard Library Only

**Current version: V0.7** — A complete educational/simulation project: wallet,
transfers, prepaid card issuing (single and bulk up to 1,000,000 cards with an
operator production dashboard), post-recovery card management (top-up and
cancellation), a store with guests, order tracking and a sliding cart, a real
double-entry accounting layer, and an operator console for top-ups and
production. No third-party packages: Python 3.8+ and SQLite only, works
offline on Windows/Linux/macOS.

> Warning: all balances, cards and products are virtual; this is not a real
> financial institution and accepts no real money — do not enter real data.

## Quick start

| OS | Method |
|---|---|
| Windows | Double-click `run.bat` (or `py -3 run.py`) |
| Linux/macOS | `python3 run.py` |

Then open `http://127.0.0.1:8765` — the browser opens automatically and the
server is loopback-only. The database `data/virtualnet.sqlite3` is created and
migrated automatically on first run, and the `data/card_pepper.key` (CVV
secret) is generated once — back it up and never publish it.

## About the project

- **Project website:** [Virtual Wealth — official site](https://mrmohamedhamam1984-alt.github.io/virtual-wealth/) —
  an overview of the project, its features and links.
- **Cloud demo:** [Open Virtual Wealth](https://virtual-wealth.fly.dev) — try the
  wallet, cards, store and order tracking right in your browser, no install.
- **Local run:** `python3 run.py` — works fully offline.
- **Automated tests:**

| Command | What it checks |
|---|---|
| `test.bat` (or `python -m unittest discover -s tests -v`) | 91 tests: acceptance + bank + HTTP |
| `python bench/test_cards_e2e.py` | 43 checks: issuing, purchase, protection on a clean DB |
| `python bench/test_store_scale.py` | 49 checks: full store + operator production + concurrency + 1M orders |
| `python bench/test_v07.py` | 33 checks: recovered-card top-up/cancel + production dashboard + holder name + repeat purchase |
| `python bench/bench_millions.py issue 1000000 10` | Measures issuing at 1M scale (on a temp tree) |

## Million-scale numbers (summary; details in `bench/benchmark-millions.txt`)

- Issuing 1,000,000 cards: **~30k cards/sec** (~34s total).
- Full purchase at 1M cards: **1.29ms** per operation, rejection 0.80ms.
- Order tracking at 1,000,082 orders: **p95 = 2.64ms**, operator dashboard 3ms.
- Bank reconciliation for 1,012,201 users: **5.2 seconds, zero drift**.

## Documentation map (`docs/`)

| Start here | For |
|---|---|
| `docs/README.md` | Documentation index and reading order |
| `docs/user-guide.md` | Step-by-step usage |
| `docs/architecture.md` + `docs/data-model.md` | Architecture and schema |
| `docs/api-reference.md` | HTTP endpoint reference |
| `docs/operations.md` | Backup, rollback and security |
| `docs/testing.md` + `docs/acceptance-tests.md` | Tests and acceptance matrix |
| `README-IMPROVEMENTS.md` | What V0.6 added and how it was measured |
| `CHANGELOG.md` | Release history V0.1 → V0.7 |
| `docs/release-github.md` | GitHub release and offline Windows packaging steps |

## Security in brief

- CVV is never stored in plaintext: HMAC fingerprint with a local pepper key
  (`data/card_pepper.key`).
- Public cards are recovered with an independent secret whose hash is stored
  only; the CVV is never re-shown.
- `data/` is fully local and never published — the root `.gitignore` blocks it.
- The server is loopback-only; publishing it as a public service requires TLS
  and an access layer before any real use.

## License

MIT — see `LICENSE`.
