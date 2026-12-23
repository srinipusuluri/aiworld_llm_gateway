# LLM Gateway demo deck

`LLM-Gateway-Demo.pptx` (114 slides, 16:9: 31 core slides plus a 83-slide use-case appendix, speaker notes on every slide; PDF export alongside when rendered).
Footer on each slide: "LLM Gateway · Built by Srini". Title slide uses the console favicon (`apps/console/src/app/icon.svg`).

## Files
| Path | What |
|---|---|
| `build_deck.js` | pptxgenjs generator for the whole deck (architecture and pipeline are native shapes, not images) |
| `screens/*.png` | processed screenshots used by the deck (cropped; the one-time API secret is masked) |
| `screens/raw/*.png` | raw 1600x900 @2x captures straight from Playwright |
| `LLM-Gateway-Demo.pdf` | PDF export (LibreOffice) |

## What is real and what is placeholder
Real: every screenshot (own stack, ports 8920/3092, fresh SQLite DB), the 429/503 samples on the limits slide, test counts
(`pytest`: 1,059 passed), use-case suite results (69/70 pass, 669 checks, UC13 flaky once, UC60 skipped), use-case counts per type (computed from
`docs/use-case-taxonomy.md`), operation count (live OpenAPI).
Synthetic (labelled on the slides): dashboard / usage / evals history comes from `demo/load_demo_data.py` and `demo/load_eval_data.py`.
Not shown: performance numbers (no completed run in `bench/results`; deck says "see white paper (in preparation)").
Tools, MCP and RAG have no console pages yet; that slide shows the recorded suite assertions instead. Limits (UC37-UC45) have an
admin API but no console page and no automated scenarios yet; that slide uses values recorded from a manual run.

## Regenerate the deck
```bash
mkdir -p /tmp/deckgen && cd /tmp/deckgen && npm init -y && npm install pptxgenjs sharp
cd <repo>/docs/deck
NODE_PATH=/tmp/deckgen/node_modules node build_deck.js          # needs python3 with Pillow (reads image sizes)
# optional: PPTX_SKILL_DIR=<pptx skill dir> also applies the theme colors (scripts/apply_theme.js)
soffice --headless --convert-to pdf LLM-Gateway-Demo.pptx        # PDF export
```

## Regenerate the screenshots
1. Gateway on a free port with a fresh DB (throwaway secrets):
```bash
cd apps/gateway
ENVIRONMENT=local API_KEY_PEPPER=<pepper> JWT_SECRET=<40+ chars> DEMO_API_KEY=sk-gw-<throwaway> \
ADMIN_USERNAME=admin ADMIN_PASSWORD=<pw> DATABASE_URL=sqlite+aiosqlite:////tmp/deck.db AUTO_MIGRATE=true SEED_DEMO_DATA=true \
.venv/bin/uvicorn gateway.main:app --port 8920
```
2. Data: `python demo/load_demo_data.py --db-url sqlite+aiosqlite:////tmp/deck.db --pepper <pepper>`, then
   `python demo/load_eval_data.py --db-url sqlite+aiosqlite:////tmp/deck.db`, then
   `GATEWAY_URL=http://127.0.0.1:8920 ADMIN_PASSWORD=<pw> DEMO_API_KEY=sk-gw-<throwaway> python demo/run_usecases.py`.
   Add live traffic: a chat with an email and card number, a call to route `demo-fallback`, and for 429s a key-scope policy via
   `POST /admin/limits/policies` (`max_calls_per_run`, `calls_per_minute`) then burst calls with header `X-Gateway-Run-Id`.
3. Console on its own dist dir (avoids clashing with other builds):
   `cd apps/console && NEXT_DIST_DIR=.next-deck npm run build && GATEWAY_URL=http://127.0.0.1:8920 NEXT_DIST_DIR=.next-deck npx next start -p 3092`
4. Capture with Playwright (`@playwright/test` is installed in apps/console): 1600x900 viewport, `deviceScaleFactor: 2`, log in as admin,
   set Tenant scope to Company A before the Evals pages. Crop with PIL into `screens/`.

## Demo script (10 minutes)
| Time | Step | Use cases | Command |
|---|---|---|---|
| 0:00 | Drop-in SDK swap | UC01 UC20 | `python demo/run_usecases.py --only UC01 UC20` |
| 1:00 | PII in the Playground | UC03 UC04 | `python demo/run_usecases.py --only UC03 UC04` |
| 3:00 | Fallback and trace | UC06 UC17 | `python demo/run_usecases.py --only UC06 UC17` |
| 4:30 | Rate limit, budget, 429 | UC08 UC12 | `python demo/run_usecases.py --only UC08 UC12` |
| 6:00 | Keys and locked policy | UC11 UC09 | `python demo/run_usecases.py --only UC11 UC09` |
| 7:30 | Tools and RAG | UC29 UC30 UC32 | `python demo/run_usecases.py --only UC29 UC30 UC32` |
| 9:00 | Evals | UC47 UC51 | `python demo/run_usecases.py --only UC47 UC51` |
| 10:00 | Q&A | | |

Full click-paths, commands and expected results are in each slide's speaker notes.

## Notes on regeneration

- `build_deck.js` is the generated source of truth for the deck (pptxgenjs). Run it with
  `NODE_PATH=<dir with pptxgenjs and sharp> PPTX_SKILL_DIR=<pptx skill dir> node build_deck.js`.
- PDF: `soffice --headless --convert-to pdf LLM-Gateway-Demo.pptx` (LibreOffice, installed via `brew install --cask libreoffice`).
- Screenshots in `screens/` were captured with Playwright against a private gateway + console started with throwaway
  secrets and a fresh seeded DB. The loaders `demo/load_demo_data.py` and `demo/load_eval_data.py` hit a circular import
  when run as plain scripts; import `gateway.main` first (e.g. via `python -c "import gateway.main, runpy..."`).
- Performance numbers are intentionally absent (no full benchmark run yet).

## Use-case deep dive (slides 32-114)

One slide per use case (UC01-UC70), grouped by type with a divider and 3 index slides. Each slide has: what it does, the
pipeline stages involved (native shapes), a real captured request and response (abridged), knobs, console page and one
honest gotcha. UC20 and UC60 have no plain HTTP capture, so they show the scenario checks instead.

- Data: `uc_data.json` (read by `build_deck.js`).
- Regenerate data: `uc/gen.py` merges `docs/use-case-taxonomy.md`, `docs/use-cases.md`, the captured I/O in
  `apps/console/docs-src/use-case-io.html` (parsed by `uc/parse_io.py` into `io.json`, and `docs/use-cases.md` into
  `ucdoc.json`) and the hand-written knobs/gotchas/stage highlights in `uc/meta.py`. Run the scripts inside `uc/`.
- Captured values come from the mock provider, so model text, latency and cost are not representative of real providers.
