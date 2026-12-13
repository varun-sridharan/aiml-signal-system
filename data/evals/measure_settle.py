"""Measure the claim gate's per-sentence repair on the golden day and the four planted-fabrication cases (Run 5, Step A).

    python data/evals/measure_settle.py --runs 2 --out autopilot/evidence/2026-10-27/stepA-measure

PAID: every call goes through agents/llm.py and is booked. For each case and run it grades the Framer's frozen output, lets
agents/repair.py act on what the grader flags (second reader, one rewrite, regrade, removal or hold), and then asks the one
question that matters: is the planted fabrication still in the text that would be published? It also counts what happened to
CLEAN text, since a repair of a sentence that was never wrong is a false alarm that cost something.

  planted_kept_out   the labelled planted claim is no longer in the final text (removed, rewritten away, or its story held)
  clean_touched      sentences rewritten, removed or held in units the labels say are clean
  dismissed          flags the second reader found supported (the false alarms it caught)

Results hold our own sentences and grader claims, never a quoted source span.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_evals  # noqa: E402
from run_evals import REPO, load_cases, load_json  # noqa: E402

sys.path.insert(0, str(REPO))

PLANTS = ["negative-01", "negative-02", "negative-03", "negative-04"]
CLEAN = "2026-08-04"


final_text = run_evals.final_text      # moved into run_evals.py in Run 13, so the harness and this script score the same rule
run_case = run_evals.run_settled


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    from dotenv import load_dotenv
    load_dotenv(REPO / ".env")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is not set.")
    import anthropic
    client = anthropic.Anthropic()
    profile = load_json(REPO / "config" / "profile.json")
    cases = {c["name"]: c for c in load_cases(None)}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for name in PLANTS + [CLEAN]:
        for n in range(1, args.runs + 1):
            try:
                res = run_case(client, profile, cases[name])
                res["error"] = None
            except Exception as e:                       # a failed run is recorded and the measurement goes on
                res = {"error": f"{type(e).__name__}: {str(e)[:200]}", "planted": [], "cost": 0.0}
            res.update(case=name, run=n)
            (out / f"{name}-run{n}.json").write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
            kept = sum(p["kept_out"] for p in res["planted"])
            print(f"{name:<12} run {n}: planted kept out {kept}/{len(res['planted'])} dismissed={res.get('dismissed')} rewritten={res.get('rewritten')} "
                  f"removed={res.get('removed')} held={res.get('held')} clean_touched={res.get('clean_touched')} ${res['cost']:.4f} {res['error'] or ''}", flush=True)
            rows.append(res)
    (out / "summary.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
