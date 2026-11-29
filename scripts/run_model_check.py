#!/usr/bin/env python
"""Run TLC on the checkout models and save data/formal_summary.json.

Needs Java and .tools/tla2tools.jar (https://github.com/tlaplus/tlaplus/releases).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORMAL = ROOT / "formal"
JAR = Path(os.getenv("TLA2TOOLS_JAR", ROOT / ".tools" / "tla2tools.jar"))

NAIVE = {"Orders": "{o1, o2}", "Stock": 1, "MaxFaults": 1, "MaxRetries": 1, "AtomicReserve": "TRUE"}
SAGA = {"Orders": "{o1, o2, o3}", "Stock": 2, "MaxFaults": 3, "MaxLate": 2, "Idempotent": "TRUE"}
SAGA_INVARIANTS = ["NoDoubleCharge", "NoOversell", "StockConserved", "DoneIsComplete", "AbortedIsClean"]

#: (id, module, constants, invariants, temporal properties, expected to hold, question)
CHECKS = [
    # Two units: with one, a retry is stopped only because the first attempt still holds it.
    ("naive-charge", "CheckoutNaive", {**NAIVE, "Stock": 2}, ["NoDoubleCharge"], [], False,
     "Can a customer be charged twice?"),
    ("naive-order", "CheckoutNaive", NAIVE, ["ChargedMeansOrdered"], [], False, "Can a customer pay and get no order?"),
    ("naive-stock", "CheckoutNaive", NAIVE, ["NoStrandedStock"], [], False, "Can stock stay reserved forever?"),
    ("naive-oversell", "CheckoutNaive", {**NAIVE, "AtomicReserve": "FALSE", "MaxFaults": 0}, ["NoOversell"], [], False,
     "Can the last unit be sold twice (no row lock)?"),
    ("naive-oversell-locked", "CheckoutNaive", NAIVE, ["NoOversell"], [], True,
     "Same question when the database locks the row"),
    ("saga-safety", "CheckoutSaga", SAGA, SAGA_INVARIANTS, [], True, "Repaired protocol: all safety properties"),
    ("saga-liveness", "CheckoutSaga", {**SAGA, "Orders": "{o1, o2}", "Stock": 1}, [], ["EveryCheckoutSettles"], True,
     "Repaired protocol: does every checkout finish?"),
    ("saga-reaches-done", "CheckoutSaga", SAGA, ["NeverDone"], [], False,
     "Not vacuous: can a checkout succeed?"),
    ("saga-reaches-aborted", "CheckoutSaga", SAGA, ["NeverAborted"], [], False,
     "Not vacuous: can a checkout be undone?"),
    ("mutant-no-idempotency", "CheckoutSaga", {**SAGA, "Orders": "{o1, o2}", "Idempotent": "FALSE"},
     ["NoDoubleCharge"], [], False, "Sanity check: remove idempotency, is the bug found?"),
]


def java() -> str:
    for candidate in (os.getenv("JAVA"), "/opt/homebrew/opt/openjdk/bin/java", shutil.which("java")):
        if candidate and Path(candidate).exists():
            return candidate
    raise SystemExit("Java not found: install it (brew install openjdk) or set $JAVA")


def parse_trace(output: str) -> list[dict[str, str]]:
    """TLC's counterexample as [{action, state}]."""
    trace = []
    for block in re.split(r"^State \d+: ", output, flags=re.M)[1:]:
        head, _, body = block.partition("\n")
        action = head.strip("<>").split(" line ")[0].strip()
        state = body.split("\n\n")[0].strip()
        trace.append({"action": action, "state": state})
    return trace


def check(spec: tuple) -> dict:
    check_id, module, constants, invariants, properties, expect_holds, question = spec
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(FORMAL / f"{module}.tla", tmp)
        cfg = ["SPECIFICATION Spec", "CHECK_DEADLOCK FALSE", "CONSTANTS"]
        cfg += [f"  {k} = {v}" for k, v in constants.items()]
        cfg += [f"  {n} = {n}" for n in re.findall(r"o\d+", str(constants["Orders"]))]
        cfg += [f"INVARIANT {i}" for i in invariants] + [f"PROPERTY {p}" for p in properties]
        Path(tmp, f"{module}.cfg").write_text("\n".join(cfg) + "\n")
        started = time.time()
        done = subprocess.run(
            [java(), "-XX:+UseParallelGC", "-cp", str(JAR), "tlc2.TLC", "-workers", "auto", "-nowarning", module],
            cwd=tmp, capture_output=True, text=True, timeout=1800,
        )
        out = done.stdout
    violated = re.search(r"Invariant (\w+) is violated|Temporal properties were violated", out)
    completed = "Model checking completed. No error has been found." in out
    if not violated and not completed:
        raise SystemExit(f"{check_id}: TLC failed\n{out[-3000:]}\n{done.stderr[-1000:]}")
    states = re.findall(r"(\d+) states generated.*?(\d+) distinct states found", out)
    version = re.search(r"TLC2 Version ([\w.]+)", out)
    return {
        "id": check_id,
        "module": module,
        "question": question,
        "constants": constants,
        "invariants": invariants,
        "properties": properties,
        "holds": completed,
        "expected_to_hold": expect_holds,
        "as_expected": completed == expect_holds,
        "states_generated": int(states[-1][0]) if states else None,
        "distinct_states": int(states[-1][1]) if states else None,
        "seconds": round(time.time() - started, 1),
        "trace": [] if completed else parse_trace(out),
        "tlc_version": version.group(1) if version else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(ROOT / "data" / "formal_summary.json"))
    args = ap.parse_args()
    if not JAR.exists():
        print(f"TLC not found at {JAR}")
        return 1
    results = []
    for spec in CHECKS:
        r = check(spec)
        results.append(r)
        verdict = "holds" if r["holds"] else f"VIOLATED ({len(r['trace'])} states)"
        print(f"{r['id']:24} {verdict:24} distinct={r['distinct_states']}  {r['seconds']}s  "
              f"{'as expected' if r['as_expected'] else 'UNEXPECTED'}")
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    Path(args.out).write_text(json.dumps({
        "label": "model checked with TLC: exhaustive for the listed small bounds, about the model, not the code",
        "created_at": time.time(), "git_commit": git, "checks": results,
    }, indent=1))
    return 0 if all(r["as_expected"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
