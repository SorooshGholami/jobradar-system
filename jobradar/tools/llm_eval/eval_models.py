"""Compare gemini-3.1-flash-lite, gpt-6-luna and gpt-6-luna (reasoning low) on the same 30 jobs,
with the app's own prompt, rules and scoring. Read-only on the JobRadar databases; results go to
a JSON file next to this script. Never prints API keys."""
import json
import os
import random
import sys
import threading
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

OUT = Path(sys.argv[1])
load_dotenv()
config = load_config()
profile = load_profile()
allowed, country = country_ok(config.run.required_country)
if not allowed:
    raise SystemExit(f"IP country {country}: not calling any API")

KNOWN = [
    ("BNY", "Physical Security%"), ("AVENGA%", "Technical Support Engineer"), ("F5 Networks", "Managed Security Services Engineer"),
    ("SQUAD", "Technical Support Engineer"), ("emagine Polska", "Production/Application Support Engineer"),
    ("LumApps", "Customer Support Engineer%"), ("SOFTSWISS", "IT Support Engineer L1%"), ("Infolet", "Administrator systemów%"),
    ("Moon Active", "Junior Site Reliability Engineer"), ("VISA", "Associate Systems Application Analyst%"),
]
COLS = "j.id, j.title, j.company, j.location_raw, j.description, j.posting_lang, j.work_mode_raw, j.contract_raw, j.tags_json, a.score"
conn = connect(config.data_dir / "jobradar.db", wal=True)
jobs, seen = [], set()
for company, title in KNOWN:
    row = conn.execute(
        f"SELECT {COLS} FROM jobs j JOIN analysis a ON a.job_id = j.id WHERE j.canonical_id IS NULL "
        "AND j.company LIKE ? AND j.title LIKE ? AND a.llm_json IS NOT NULL ORDER BY a.score DESC LIMIT 1",
        (company, title),
    ).fetchone()
    if row and row["id"] not in seen:
        jobs.append(dict(row) | {"group": "known"})
        seen.add(row["id"])
pool = [dict(r) for r in conn.execute(
    f"SELECT {COLS} FROM jobs j JOIN analysis a ON a.job_id = j.id WHERE j.canonical_id IS NULL AND a.llm_json IS NOT NULL"
)]
rng = random.Random(11)
for low, high, count in ((70, 101, 7), (40, 70, 7), (0, 40, 6)):
    band = [r for r in pool if low <= r["score"] < high and r["id"] not in seen]
    for row in rng.sample(band, count):
        jobs.append(row | {"group": f"random {low}-{high - 1}"})
        seen.add(row["id"])
companies = foreigner_companies(conn, config)
conn.close()

profile_yaml = yaml.safe_dump(profile.model_dump(), allow_unicode=True, sort_keys=False)
gemini = OpenAI(api_key=os.environ["GEMINI_API_KEY"], base_url="https://generativelanguage.googleapis.com/v1beta/openai/", max_retries=0, timeout=120)
openai_client = OpenAI(api_key=os.environ["OPENAI_API_KEY"], max_retries=0, timeout=180)
ARMS = {
    "flash-lite": (gemini, "gemini-3.1-flash-lite", {"temperature": 0}),
    "luna": (openai_client, "gpt-6-luna", {}),
    "luna-low": (openai_client, "gpt-6-luna", {"reasoning_effort": "low"}),
}
PRICES = {"flash-lite": (0.25, 1.50), "luna": (0.10, 0.50), "luna-low": (0.10, 0.50)}
gemini_gate = threading.Lock()
last_gemini = [0.0]


def call(arm: str, prompt: str) -> dict:
    client, model, extra = ARMS[arm]
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
    for attempt in (1, 2, 3):
        if arm == "flash-lite":
            with gemini_gate:  # free tier: stay under 15 requests per minute
                wait = 4.5 - (time.monotonic() - last_gemini[0])
                if wait > 0:
                    time.sleep(wait)
                last_gemini[0] = time.monotonic()
        started = time.monotonic()
        try:
            msgs = messages if attempt == 1 else messages + [{"role": "user", "content": RETRY_NOTE}]
            response = client.chat.completions.create(model=model, messages=msgs, response_format={"type": "json_object"}, **extra)
            content = response.choices[0].message.content or ""
            parsed = parse_analysis(content)
            usage = response.usage
            details = getattr(usage, "completion_tokens_details", None)
            price_in, price_out = PRICES[arm]
            return {
                "ok": True, "llm": parsed, "seconds": round(time.monotonic() - started, 1),
                "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
                "reasoning_tokens": getattr(details, "reasoning_tokens", None) if details else None,
                "cost": usage.prompt_tokens * price_in / 1e6 + usage.completion_tokens * price_out / 1e6,
            }
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:160]}"
            if "reasoning_effort" in str(exc):
                return {"ok": False, "error": error}
            time.sleep(20 if "503" in str(exc) or "overloaded" in str(exc).lower() else 3)
    return {"ok": False, "error": error}


def work(job: dict, arm: str):
    rules, tags = _job_rules(job, profile)
    description = (job.get("description") or "")[: config.llm.max_description_chars]
    prompt = build_user_prompt(profile_yaml, job["title"] or "", job.get("company"), job.get("location_raw"), tags, description)
    result = call(arm, prompt)
    if result["ok"]:
        score, _ = score_job(rules, result["llm"], job.get("posting_lang"), config.scoring, company_signal=_company_signal(job, companies))
        result["score"] = score
    return job["id"], arm, result


results = {job["id"]: {"title": job["title"], "company": job["company"], "group": job["group"], "stored_score": job["score"],
                       "rules_score": score_job(_job_rules(job, profile)[0], None, job.get("posting_lang"), config.scoring,
                                                company_signal=_company_signal(job, companies))[0], "arms": {}}
           for job in jobs}
tasks = [(job, arm) for job in jobs for arm in ARMS]
with ThreadPoolExecutor(max_workers=4) as pool_exec:
    for job_id, arm, result in pool_exec.map(lambda t: work(*t), tasks):
        results[job_id]["arms"][arm] = result
OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")

print(f"jobs: {len(results)}")
for arm in ARMS:
    rows = [r["arms"][arm] for r in results.values()]
    ok = [r for r in rows if r["ok"]]
    if not ok:
        print(f"{arm}: all failed, e.g. {rows[0].get('error')}")
        continue
    print(f"{arm}: ok {len(ok)}/{len(rows)}, cost ${sum(r['cost'] for r in ok):.4f} "
          f"(per call ${sum(r['cost'] for r in ok) / len(ok):.5f}), avg {sum(r['seconds'] for r in ok) / len(ok):.1f}s, "
          f"avg completion {sum(r['completion_tokens'] for r in ok) / len(ok):.0f} tok, "
          f"reasoning {sum((r['reasoning_tokens'] or 0) for r in ok) / len(ok):.0f} tok")
print()
print(f"{'group':<14}{'job':<58}{'rules':>6}{'lite':>6}{'luna':>6}{'low':>6}")
for r in results.values():
    s = [r["arms"][a].get("score", "ERR") for a in ARMS]
    print(f"{r['group']:<14}{(r['title'] or '')[:36] + ' | ' + (r['company'] or '')[:18]:<58}{r['rules_score']:>6}" + "".join(f"{v:>6}" for v in s))
