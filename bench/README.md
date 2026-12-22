# LLM Gateway benchmark harness

Reproducible experiments (E1-E12) and figure generator for the LLM Gateway white paper.
Everything here is self-contained under `bench/`; gateway source is never modified.

## Quick start

    make bench-quick     # tiny N, under 10 min, produces every figure and table (PRELIMINARY)
    make bench           # paper configuration (--full), roughly 2-2.5 h on an idle machine

Or directly:

    uv venv --python 3.12 bench/.venv && uv pip install --python bench/.venv/bin/python -r bench/requirements.txt
    bench/.venv/bin/python bench/run_all.py --quick
    bench/.venv/bin/python bench/run_all.py --full --only E1,E3
    bench/.venv/bin/python bench/run_all.py --figures-only      # regenerate figures/tables from saved JSON

Options: `--quick | --full`, `--only E1,E5`, `--out-suffix X` (default `_quick` in quick mode),
`--figures-only`, `--skip-figures`.

## Layout

| Path | Content |
|---|---|
| `run_all.py` | orchestrator |
| `experiments/eNN_*.py` | one module per experiment (`run`, `make_figures`, `make_tables`, `summary_md`) |
| `common/` | stats (bootstrap/t/Wilson CIs), env logging, process management, fake upstream, client/load generator, synthetic PII corpus, TeX tables, config (FULL/QUICK) |
| `data/e4_prompts.py` | hand-written attack/benign prompt corpus for E4 |
| `figgen/` | plot style and architecture / pipeline / standards-heatmap diagrams |
| `figures/` | PDF (vector) and 300 dpi PNG; `captions.md` |
| `results/` | `E*.json`, `tables/*.tex` (booktabs), `summary.md` |

## Experiments

E1 gateway overhead vs direct (configs A-E, per-stage spans); E2 throughput and saturation;
E3 PII detection and streaming leak; E4 injection/moderation detection; E5 resilience (retry, breaker, failover);
E6 cache; E7 limits and safety (quotas, concurrency, loop guard, kill switch); E8 cost accounting accuracy;
E9 routing strategies; E10 tenant isolation and auth negatives; E11 streaming TTFT and inter-chunk gaps;
E12 engineering metrics (LOC, tests, coverage in full mode only).

## Results JSON

Each `results/E*.json` contains `experiment`, `mode`, `config` (parameters), `env`, `data` (raw samples and summaries with 95% CIs)
and, in quick mode, `preliminary: true`. The `env` block records CPU model, cores, RAM, OS, Python and package versions,
`gateway_code_sha256` (over `apps/gateway/gateway/**/*.py`), `loadavg_at_start`, and a `warning` if load1 > 2.0.
Quick outputs are marked PRELIMINARY in JSON only, not in figures.

## Method notes

- Seeded; warm-up discarded; 95% CIs via bootstrap, t, or Wilson intervals.
- Each experiment starts its own gateway (uvicorn, one worker) on a free port in 8950-8999 with throwaway secrets and a fresh
  SQLite DB under `bench/.work/` (gitignored), against a local fake OpenAI-compatible upstream through the real adapter.
- Only processes started by the harness are stopped (cleanup in `finally` and `atexit`). Ports 8840 and 3077 are never used.
- Run `--full` on an idle machine; the env log warns if load is high.

## Limitations

Single-process limits state (in-memory KV); no Postgres comparison; the E4 corpus is small and hand-written (indicative, not a benchmark);
the synthetic tokenizer is approximate; window-reset test (E7) and coverage (E12) run only in `--full`.
