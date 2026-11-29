#!/usr/bin/env python3
"""Open a wall of automated-shopper browser windows at the live Flutterzon website, so you can
WATCH a crowd of customers hit the shop during a flash sale while the Lab graph climbs.

Each window is a real Chrome at http://127.0.0.1:5173/?shopper=N: it signs in as its own
load-test account and browses / adds to cart / checks out on a loop (visible cursor). These are
real API calls through the SCOPE-X proxy, against your own localhost server — load testing, not an
attack on anyone else. Test accounts and their orders are cleaned up with `down`.

    python scripts/visible_shoppers.py up [--count 6] [--api-load] [--rps 120]
    python scripts/visible_shoppers.py down            # close windows + remove test users/orders

Needs the stack running (make livelab-up) and a GUI (macOS Chrome).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PROFILE = BASE / ".livelab" / "shopper_chrome"      # dedicated profile, never your real browser
TESTDATA = BASE / "livelab" / "load" / "testdata.js"
WEB_URL = os.getenv("FLUTTERZON_WEB_URL", "http://127.0.0.1:5173")
LOAD_URL = os.getenv("SCOPEX_LOAD_URL", "http://127.0.0.1:8092")
TOKEN_FILE = BASE / ".livelab" / "admin_token"
MAX_WINDOWS = 16


def seed(count: int) -> None:
    print(f"  seeding {count} test shopper accounts (lt-000N@loadtest.scopex.invalid)…")
    subprocess.run(["node", str(TESTDATA), "seed", "--users", str(count), "--flash-stock", "1000000"],
                   cwd=str(BASE), check=True, capture_output=True)


def web_up() -> bool:
    try:
        urllib.request.urlopen(WEB_URL, timeout=3)
        return True
    except OSError:
        return False


def start_api_load(rps: int) -> None:
    tok = os.getenv("SCOPEX_ADMIN_TOKEN") or (TOKEN_FILE.read_text().strip() if TOKEN_FILE.exists() else "")
    body = json.dumps({"profile": "flash_sale", "rps": max(1, rps // 4), "peak_multiplier": 4, "pre_s": 10,
                       "spike_s": 60, "duration_s": 150, "checkout_share": 0.4, "users": 40,
                       "reason": "visible-shoppers background load"}).encode()
    req = urllib.request.Request(LOAD_URL + "/load/start", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-Scopex-Admin-Token": tok})
    try:
        urllib.request.urlopen(req, timeout=10)
        print(f"  background API load started (flash-sale spiking to ~{(rps // 4) * 4} req/s)")
    except OSError as e:
        print(f"  (could not start background API load: {e})")


def tiles(n: int) -> list[tuple[int, int, int, int]]:
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    sw, sh = screen_size()
    w, h = sw // cols, (sh - 25) // rows
    return [((i % cols) * w, 25 + (i // cols) * h, w, h) for i in range(n)]


def screen_size() -> tuple[int, int]:
    try:
        out = subprocess.run(["system_profiler", "SPDisplaysDataType"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            if "Resolution" in line:
                nums = [int(x) for x in line.replace("x", " ").split() if x.isdigit()]
                if len(nums) >= 2:
                    return nums[0], nums[1]
    except Exception:
        pass
    return 1512, 982


def up(args: argparse.Namespace) -> int:
    if not shutil.which("node"):
        print("node is required")
        return 1
    if not Path(CHROME).exists():
        print(f"Google Chrome not found at {CHROME}")
        return 1
    if not web_up():
        print(f"The website is not up at {WEB_URL}. Start everything with: make livelab-up")
        return 1
    count = max(1, min(MAX_WINDOWS, args.count))
    seed(count)
    if args.api_load:
        start_api_load(args.rps)
    PROFILE.mkdir(parents=True, exist_ok=True)
    print(f"  opening {count} shopper windows… (close them with: python scripts/visible_shoppers.py down)")
    for i, (x, y, w, h) in enumerate(tiles(count)):
        subprocess.Popen([CHROME, f"--user-data-dir={PROFILE}", "--no-first-run", "--no-default-browser-check",
                          "--new-window", f"--window-position={x},{y}", f"--window-size={w},{h}",
                          f"{WEB_URL}/?shopper={i}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.2 if i == 0 else 0.4)   # let the first window start the Chrome instance
    print(f"  {count} automated shoppers are now hammering {WEB_URL}. Watch the Lab: "
          "http://127.0.0.1:8010/#/inject")
    return 0


def down(_args: argparse.Namespace) -> int:
    killed = 0
    out = subprocess.run(["pgrep", "-f", f"user-data-dir={PROFILE}"], capture_output=True, text=True).stdout
    for pid in out.split():
        try:
            os.kill(int(pid), signal.SIGTERM)
            killed += 1
        except (ProcessLookupError, ValueError):
            pass
    print(f"  closed {killed} shopper Chrome process(es)")
    try:
        res = subprocess.run(["node", str(TESTDATA), "cleanup"], cwd=str(BASE), capture_output=True, text=True, timeout=60)
        d = json.loads(res.stdout.strip().splitlines()[-1])
        print(f"  removed test data: {d.get('deleted_orders')} orders, {d.get('deleted_users')} users, "
              f"{d.get('deleted_products')} products")
    except Exception as e:
        print(f"  (test-data cleanup skipped: {e})")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["up", "down"])
    ap.add_argument("--count", type=int, default=6, help=f"number of shopper windows (1-{MAX_WINDOWS})")
    ap.add_argument("--api-load", action="store_true", help="also drive hundreds of req/s from the load generator")
    ap.add_argument("--rps", type=int, default=120, help="peak req/s for --api-load")
    a = ap.parse_args()
    sys.exit(up(a) if a.command == "up" else down(a))


if __name__ == "__main__":
    main()
