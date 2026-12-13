"""Re-run the 30 jobs with prompt v3 through the app's own OpenAICompatibleProvider (gpt-6-luna,
no temperature, reasoning_effort medium) and the new scoring. Read-only on the JobRadar databases."""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from jobradar.config import load_config, load_dotenv, load_profile
from jobradar.db import connect
from jobradar.netcheck import country_ok
from jobradar.pipeline.llm import RETRY_NOTE, SYSTEM_PROMPT, OpenAICompatibleProvider, build_user_prompt, parse_analysis
from jobradar.pipeline.run import _company_signal, _job_rules, foreigner_companies
from jobradar.pipeline.scoring import score_job

PATH = Path(sys.argv[1])
ARM = "luna-v3"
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
provider = OpenAICompatibleProvider("openai-luna", "gpt-6-luna", os.environ["OPENAI_API_KEY"], "https://api.openai.com/v1",
                                    config.llm.temperature, send_temperature=False, reasoning_effort="medium")


def work(job):
    rules, tags = _job_rules(job, profile)
    prompt = build_user_prompt(profile_yaml, job["title"] or "", job.get("company"), job.get("location_raw"), tags,
                               (job.get("description") or "")[: config.llm.max_description_chars])
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
    error = ""
    for attempt in (1, 2):
        started = time.monotonic()
        try:
            parsed = parse_analysis(provider.complete(messages if attempt == 1 else messages + [{"role": "user", "content": RETRY_NOTE}]))
            score, breakdown = score_job(rules, parsed, job.get("posting_lang"), config.scoring, company_signal=_company_signal(job, companies))
            cap = next((p["label"] for p in breakdown["parts"] if p["key"] == "cap"), "")
            return job["id"], {"ok": True, "llm": parsed, "score": score, "cap": cap, "seconds": round(time.monotonic() - started, 1)}
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:160]}"
            time.sleep(3)
    return job["id"], {"ok": False, "error": error}


with ThreadPoolExecutor(max_workers=4) as pool:
    for job_id, result in pool.map(work, jobs):
        results[job_id]["arms"][ARM] = result
PATH.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
ok = [r["arms"][ARM] for r in results.values() if r["arms"][ARM]["ok"]]
print(f"{ARM}: ok {len(ok)}/30, avg {sum(r['seconds'] for r in ok) / max(len(ok), 1):.1f}s")
print(f"{'job':<58}{'lite':>6}{'luna':>6}{'v3':>6}  seniority / degree / mode / cap")
for r in results.values():
    v3 = r["arms"][ARM]
    if not v3["ok"]:
        print(f"{(r['title'] or '')[:56]:<58} ERROR {v3['error']}")
        continue
    l = v3["llm"]
    print(f"{(r['title'] or '')[:36] + ' | ' + (r['company'] or '')[:18]:<58}{r['arms']['flash-lite']['score']:>6}{r['arms']['luna']['score']:>6}"
          f"{v3['score']:>6}  {l['seniority']} / {l['degree_required']} / {l['work_mode']} / {v3['cap']}")
