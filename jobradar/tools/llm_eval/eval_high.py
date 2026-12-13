"""Add a gpt-6-luna reasoning_effort=high arm to the existing 30-job comparison (same jobs, prompt,
rules and scoring). Read-only on the JobRadar databases. Never prints API keys."""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from openai import OpenAI

from jobradar.config import load_config, load_dotenv, load_profile
from jobradar.db import connect
from jobradar.netcheck import country_ok
from jobradar.pipeline.llm import RETRY_NOTE, SYSTEM_PROMPT, build_user_prompt, parse_analysis
from jobradar.pipeline.run import _company_signal, _job_rules, foreigner_companies
from jobradar.pipeline.scoring import score_job

PATH = Path(sys.argv[1])
ARM, EFFORT = "luna-high", "high"
load_dotenv()
config = load_config()
profile = load_profile()
allowed, country = country_ok(config.run.required_country)
if not allowed:
    raise SystemExit(f"IP country {country}: not calling any API")
results = json.loads(PATH.read_text(encoding="utf-8"))
conn = connect(config.data_dir / "jobradar.db", wal=True)
cols = "id, title, company, location_raw, description, posting_lang, work_mode_raw, contract_raw, tags_json"
jobs = [dict(conn.execute(f"SELECT {cols} FROM jobs WHERE id = ?", (job_id,)).fetchone()) for job_id in results]
companies = foreigner_companies(conn, config)
conn.close()
profile_yaml = yaml.safe_dump(profile.model_dump(), allow_unicode=True, sort_keys=False)
client = OpenAI(api_key=os.environ["OPENAI_API_KEY"], max_retries=0, timeout=240)


def work(job):
    rules, tags = _job_rules(job, profile)
    prompt = build_user_prompt(profile_yaml, job["title"] or "", job.get("company"), job.get("location_raw"), tags,
                               (job.get("description") or "")[: config.llm.max_description_chars])
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
    error = ""
    for attempt in (1, 2, 3):
        started = time.monotonic()
        try:
            msgs = messages if attempt == 1 else messages + [{"role": "user", "content": RETRY_NOTE}]
            response = client.chat.completions.create(model="gpt-6-luna", messages=msgs, response_format={"type": "json_object"},
                                                      reasoning_effort=EFFORT)
            parsed = parse_analysis(response.choices[0].message.content or "")
            usage = response.usage
            details = getattr(usage, "completion_tokens_details", None)
            score, _ = score_job(rules, parsed, job.get("posting_lang"), config.scoring, company_signal=_company_signal(job, companies))
            return job["id"], {"ok": True, "llm": parsed, "score": score, "seconds": round(time.monotonic() - started, 1),
                               "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
                               "reasoning_tokens": getattr(details, "reasoning_tokens", None) if details else None,
                               "cost": usage.prompt_tokens * 0.10 / 1e6 + usage.completion_tokens * 0.50 / 1e6}
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:160]}"
            if "reasoning_effort" in str(exc):
                break
            time.sleep(3)
    return job["id"], {"ok": False, "error": error}


with ThreadPoolExecutor(max_workers=4) as pool:
    for job_id, result in pool.map(work, jobs):
        results[job_id]["arms"][ARM] = result
PATH.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
ok = [r["arms"][ARM] for r in results.values() if r["arms"][ARM]["ok"]]
if not ok:
    raise SystemExit("all failed: " + next(iter(results.values()))["arms"][ARM]["error"])
for arm in ("luna-low", "luna", ARM):
    rows = [r["arms"][arm] for r in results.values() if r["arms"][arm]["ok"]]
    print(f"{arm:<10} ok {len(rows)}/30 per call ${sum(r['cost'] for r in rows) / len(rows):.5f} "
          f"avg {sum(r['seconds'] for r in rows) / len(rows):.1f}s reasoning {sum((r['reasoning_tokens'] or 0) for r in rows) / len(rows):.0f} tok "
          f"completion {sum(r['completion_tokens'] for r in rows) / len(rows):.0f} tok")
print()
print(f"{'job':<58}{'lite':>6}{'low':>6}{'luna':>6}{'high':>6}")
for r in results.values():
    scores = [r["arms"][a].get("score", "ERR") for a in ("flash-lite", "luna-low", "luna", ARM)]
    print(f"{(r['title'] or '')[:36] + ' | ' + (r['company'] or '')[:18]:<58}" + "".join(f"{s:>6}" for s in scores))
