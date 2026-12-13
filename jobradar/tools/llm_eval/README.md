# LLM comparison (2026-10-11)

Scripts used to pick the LLM. Not part of the package and not run by the app. They use the
app's own prompt, rules and scoring, read `jobradar.db` read-only, check the IP country first,
and never print API keys. Run from `~/jobradar-system/jobradar` with `.venv/bin/python tools/llm_eval/<script> <results.json>`.

| File | What it does |
|---|---|
| `eval_models.py <out.json>` | Picks 30 canonical jobs (10 known cases by company/title + 20 random by score band, seed 11) and runs gemini-3.1-flash-lite, gpt-6-luna and gpt-6-luna `reasoning_effort=low`; stores fields, tokens, cost and the app score per arm |
| `eval_high.py <results.json>` | Adds gpt-6-luna `reasoning_effort=high` to an existing results file |
| `eval_v3.py <results.json>` | Re-runs the jobs with the current prompt through the app's `OpenAICompatibleProvider` (no temperature, medium) and the current scoring |
| `grade_dump.py <results.json> [start] [count] [chars]` | Prints each job's key fields per model side by side, plus the post text where the models disagree, for grading by reading |
| `eval_results.json` | The 2026-10-11 results (flash-lite, luna, luna-low, luna-high, luna-v3) |

Costs on 2026-10-11 (30 jobs per arm): luna ~$0.024, luna-low ~$0.017, luna-high ~$0.035; Gemini free.
Findings are in HANDOFF.md, section "LLM: gpt-6-luna main".

Since the 3-day retention (v1.6.0) most of those 30 jobs are deleted, so `eval_high.py`, `eval_v3.py`
and `grade_dump.py` on `eval_results.json` only work against a copy of the 2026-10-11 database.
For a new comparison run `eval_models.py` first (it picks from the jobs that exist now; the
"known" cases that are gone are simply left out) and point the other scripts at its output.
