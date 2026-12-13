"""Read-only: per job, the key fields of each model side by side, plus the post text when they disagree."""
import json
import sys
from pathlib import Path

from jobradar.config import load_config
from jobradar.db import connect

results = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
start = int(sys.argv[2]) if len(sys.argv) > 2 else 0
count = int(sys.argv[3]) if len(sys.argv) > 3 else 10
chars = int(sys.argv[4]) if len(sys.argv) > 4 else 2600
ARMS = ("flash-lite", "luna", "luna-low")
config = load_config()
conn = connect(config.data_dir / "jobradar.db", wal=True)


def key_fields(llm: dict) -> dict:
    return {
        "stage": llm["stage"], "match": llm["skill_match_pct"], "years": llm["years_required"], "degree": llm["degree_required"],
        "polish": llm["polish"], "langs": sorted(o["language"] for o in llm["other_languages"] if o.get("required")
                                                and o["language"].lower() not in ("english", "polish")),
        "foreign": llm["foreigners_signal"], "mode": llm["work_mode"],
    }


for number, (job_id, r) in enumerate(list(results.items())[start:start + count], start):
    arms = {a: r["arms"][a] for a in ARMS if r["arms"].get(a, {}).get("ok")}
    fields = {a: key_fields(v["llm"]) for a, v in arms.items()}
    scores = {a: v["score"] for a, v in arms.items()}
    differ = len({json.dumps(f, sort_keys=True) for f in fields.values()}) > 1 or (max(scores.values()) - min(scores.values()) >= 15)
    print("=" * 110)
    print(f"#{number} [{r['group']}] {r['title']} | {r['company']} | rules {r['rules_score']} | " +
          " ".join(f"{a}={s}" for a, s in scores.items()))
    for a, f in fields.items():
        flags = "; ".join(arms[a]["llm"]["red_flags"])[:230]
        evidence = arms[a]["llm"]["foreigners_evidence"][:90]
        print(f"  {a:<10} {json.dumps(f, ensure_ascii=False)}")
        print(f"  {'':<10} flags: {flags}" + (f" | evidence: {evidence}" if f["foreign"] else ""))
    if differ:
        text = conn.execute("SELECT description FROM jobs WHERE id = ?", (job_id,)).fetchone()["description"] or ""
        print("  --- post (first chars) ---")
        print("  " + " ".join(text.split())[:chars])
conn.close()
