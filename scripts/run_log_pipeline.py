#!/usr/bin/env python
"""Run the log pipeline on synthetic logs, or classify one line.

python scripts/run_log_pipeline.py [--no-llm]
python scripts/run_log_pipeline.py --line "write failed, no room on volume"
python scripts/run_log_pipeline.py --real      # regex + clustering on this laptop's app logs
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scopex.logintel import pipeline, rules  # noqa: E402


def real_logs(limit: int = 20000) -> dict:
    """The apps' own log files. No ground truth, and nothing here is sent anywhere."""
    lines = []
    for path in [*ROOT.glob(".backend_81*.log"), *ROOT.glob(".myntra_82*.log")]:
        for raw in path.read_text(errors="replace").splitlines()[-limit:]:
            try:
                d = json.loads(raw)
                msg = f"{d.get('msg', '')} {d.get('route', '')} status={d.get('status', '')} {d.get('error', '')}"
                level = d.get("level", "info")
                if d.get("msg") == "request":
                    msg = f"request completed {d.get('route')} status={d.get('status')}"
            except (ValueError, AttributeError):
                msg, level = raw, "info"
            lines.append({"level": level, "msg": msg.strip()})
    found = Counter(rules.match(line["msg"]) or "unmatched" for line in lines)
    return {"lines": len(lines), "unique_messages": len({rules.mask(x["msg"]) for x in lines}), "regex": dict(found)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--line")
    ap.add_argument("--real", action="store_true")
    args = ap.parse_args()
    if args.line:
        print("RESULT " + json.dumps(pipeline.classify_one(args.line, use_llm=not args.no_llm)))
        return 0
    if args.real:
        print(json.dumps(real_logs(), indent=1))
        return 0
    result = pipeline.run(use_llm=not args.no_llm)
    result["real_logs"] = real_logs()
    pipeline.OUT.write_text(json.dumps(result, indent=1))
    print(f"eps={result['eps']}  lines={result['lines']}  unique={result['unique_messages']}")
    for s in result["stages"]:
        print(f"  {s['name']:24} coverage={s['coverage']}  precision={s['precision']}  accuracy={s['accuracy']}  unseen={s['unseen_accuracy']}")
    print("handled by", result["handled_by"])
    print("llm", result["llm"])
    print("prediction", {k: v for k, v in result["prediction"].items() if k != "recent"})
    print("real", result["real_logs"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
