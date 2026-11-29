#!/usr/bin/env python
"""Run the relearn-after-change study (simulated) and save data/relearn_summary.json."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scopex.discovery.relearn import run_study  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seeds", type=int, default=25)
    ap.add_argument("--budget", type=int, default=30)
    ap.add_argument("--target", type=float, default=0.95)
    ap.add_argument("--out", default=str(ROOT / "data" / "relearn_summary.json"))
    args = ap.parse_args()

    t0 = time.time()
    summary = run_study(args.seeds, args.budget, args.target)
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    summary.update({"git_commit": git, "created_at": time.time()})
    Path(args.out).write_text(json.dumps(summary, indent=1))

    print(f"SIMULATED relearn study: {args.seeds} seeds, target {args.target:.0%} balanced accuracy")
    for c in summary["changes"]:
        print(f"\n{c['title']}  (boundary moved on {c['boundary_moved_pct']}% of held-out; stale model {c['stale_accuracy']:.1%})")
        for name, m in c["methods"].items():
            print(f"  {name:8} median={m['median_to_target']}  reached={m['reached']}/{args.seeds}  acc@10={m['mean'][9]:.3f}  final={m['mean'][-1]:.3f}")
        print(f"  paired: {c['paired']}")
    print(f"\n{time.time() - t0:.0f}s -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
