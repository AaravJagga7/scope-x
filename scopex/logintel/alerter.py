"""Watches the two apps' live logs and emails the problem, likely cause, fix and log lines.

python -m scopex.logintel.alerter          # watch (Ctrl+C to stop)
python -m scopex.logintel.alerter --test   # send one test email
python -m scopex.logintel.alerter --now    # email the current logs once (the Lab's button)

Settings live in ``.livelab/mail.json`` (never committed). Two ways to send: set
``"method": "mail_app"`` to use the account already signed in to the macOS Mail app (no
password), or fill in SMTP details. Otherwise emails are saved to ``.livelab/outbox/``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import smtplib
import ssl
import subprocess
import time
from collections import Counter, deque
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from scopex.logintel import live

ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG = ROOT / ".livelab" / "mail.json"
OUTBOX = ROOT / ".livelab" / "outbox"
TEMPLATE = {"host": "smtp.zoho.in", "port": 465, "user": "", "password": "", "to": []}

WINDOW_S = 60.0
THRESHOLD = 3  # matching lines inside the window before it counts as a problem
DOWN_CHECKS = 3  # consecutive failed port checks before a backend counts as down
COOLDOWN_S = 900.0  # the same problem is mailed at most once per 15 minutes
MAX_PER_HOUR = 6
KEEP_LINES = 400

#: label -> (what it means, usual causes, what to do). Written by hand; a starting point, not a diagnosis.
PLAYBOOK: dict[str, tuple[str, str, str]] = {
    "slow_response": ("Requests are taking longer than 500 ms.",
                      "An injected delay, a slow database query, too much load, or a blocked event loop.",
                      "Check the Inject page for active faults and press Reset. Then check database timings, CPU and traffic."),
    "server_error": ("The server is answering with 5xx errors.",
                     "An injected error or outage, a crashed dependency, or a bug in the request handler.",
                     "Reset injected faults. Read the error text in the attached lines and restart the failing backend."),
    "backend_down": ("A backend process is not accepting connections.",
                     "The process crashed or was stopped, for example from the chaos panel.",
                     "Press Recover on the Inject page, or restart the stack with make livelab-up. Read the backend's log file."),
    "database_error": ("The application cannot complete database operations.",
                       "MongoDB is stopped or overloaded, or the connection pool is too small.",
                       "Check that MongoDB is running, then review the connection pool size."),
    "db_connection": ("The application lost its database connection.", "MongoDB stopped or the network path failed.",
                      "Start MongoDB and check the connection address."),
    "pool_exhausted": ("All database connections are busy.", "Pool too small for the traffic, or slow queries.",
                       "Increase the pool size, add indexes, or reduce traffic."),
    "rate_limited": ("Callers are being refused for sending too many requests.", "A traffic burst, a bot, or a low limit.",
                     "Check who is calling. Raise the limit only if the traffic is genuine."),
    "auth_failure": ("Requests are failing the login check.", "Expired or wrong tokens, or someone guessing credentials.",
                     "Sign in again. If it continues, look at the source of the requests."),
    "request_refused": ("Requests are being refused (403).", "The flash-sale shield or a permission rule rejected them.",
                        "Check the shield settings and the caller's permissions."),
    "stock_conflict": ("Purchases are failing because stock ran out.", "Demand is higher than available stock.",
                       "Restock, or check that reservations are released correctly."),
    "client_gave_up": ("Clients are disconnecting before the reply.", "Replies are too slow.",
                       "Investigate slow responses first."),
    "client_error": ("Requests are being rejected as invalid (4xx).", "A broken link, a front-end bug or bad input.",
                     "Look at the paths in the attached lines."),
}
_STATUS = ("No problem found in the last few minutes.", "None.", "Nothing to do.")
_DEFAULT = ("An error is repeating in the logs.", "Not recognised by the rules.", "Read the attached lines.")
_REDACT = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<email>"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "<token>"),
    (re.compile(r"(?<!\d)\d{10}(?!\d)"), "<phone>"),
    (re.compile(r"mongodb(\+srv)?://[^\s\"]+"), "<database address>"),
]


def redact(text: str) -> str:
    for rx, token in _REDACT:
        text = rx.sub(token, text)
    return text


def _site(service: str) -> str:
    return "Myntra" if service.startswith("myntra") else "Flutterzon"


class Watcher:
    """Turns a stream of labelled lines into at most a few problem reports."""

    def __init__(self) -> None:
        self.history: deque[dict[str, Any]] = deque(maxlen=KEEP_LINES)
        self.hits: dict[tuple[str, str], deque] = {}
        self.down: dict[int, int] = {}
        self.sent: dict[tuple[str, str], float] = {}
        self.times: deque[float] = deque()

    def _allow(self, key: tuple[str, str], now: float) -> bool:
        while self.times and now - self.times[0] > 3600:
            self.times.popleft()
        if now - self.sent.get(key, -1e18) < COOLDOWN_S or len(self.times) >= MAX_PER_HOUR:
            return False
        self.sent[key] = now
        self.times.append(now)
        return True

    def _report(self, site: str, problem: str, count: int, detail: str, now: float) -> dict[str, Any]:
        # A setting changed shortly before is the strongest clue about the cause.
        changes = sorted({line["text"] for at, line in ((h["seen"], h) for h in self.history)
                          if line["label"] == "setting_changed" and now - at <= 180 and _site(line["service"]) == site})
        return {"site": site, "problem": problem, "count": count, "detail": detail, "at": now,
                "changes": [c for c in changes if "all faults cleared" not in c],
                "lines": [h for h in self.history if _site(h["service"]) == site][-150:]}

    def feed(self, entries: list[dict[str, Any]], backends: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
        reports = []
        for entry in entries:
            self.history.append({**entry, "seen": now})
            if entry["severity"] not in ("problem", "warn"):
                continue
            key = (_site(entry["service"]), entry["label"])
            hits = self.hits.setdefault(key, deque())
            hits.append(now)
            while hits and now - hits[0] > WINDOW_S:
                hits.popleft()
            if len(hits) >= THRESHOLD and self._allow(key, now):
                reports.append(self._report(key[0], key[1], len(hits), entry["text"], now))
        for backend in backends:
            port = backend["port"]
            self.down[port] = 0 if backend["up"] else self.down.get(port, 0) + 1
            key = (_site(backend["service"]), f"backend_down:{port}")
            if self.down[port] == DOWN_CHECKS and self._allow(key, now):
                reports.append(self._report(key[0], "backend_down", 1, f"port {port} is not accepting connections", now))
        return reports


def compose(report: dict[str, Any], config: dict[str, Any]) -> EmailMessage:
    healthy = report["problem"] == "status_report"
    meaning, causes, fix = _STATUS if healthy else PLAYBOOK.get(report["problem"], _DEFAULT)
    name = report["problem"].replace("_", " ")
    when = datetime.fromtimestamp(report["at"]).strftime("%d %b %Y %H:%M:%S")
    evidence = ("A setting was changed shortly before this, which is the most likely trigger:\n  "
                + "\n  ".join(report["changes"][-5:])) if report["changes"] else \
        "No setting change was logged in the 3 minutes before, so the cause is not known from the logs."
    opening = "Log report requested by hand for" if report.get("manual") else "SCOPE-X detected a problem on"
    body = f"""{opening} {report['site']} at {when}.

PROBLEM
  {name}: {meaning}
  Seen {report['count']} time(s). Latest: {redact(report['detail'])}

EVIDENCE
  {evidence}

USUAL CAUSES (general guidance, not a confirmed diagnosis)
  {causes}

SUGGESTED SOLUTION
  {fix}

The last {len(report['lines'])} log lines from {report['site']} are attached.
This is an automatic message from a local student testbed.
"""
    message = EmailMessage()
    message["Subject"] = f"[SCOPE-X] {report['site']}: {name}"
    message["From"] = config.get("user") or "scope-x@localhost"
    message["To"] = ", ".join(config.get("to") or [])
    message.set_content(redact(body))
    attached = "\n".join(f"{x.get('ts') or '-'}  :{x.get('port', '-')}  {x['label']:16}  {redact(x['text'])}"
                         for x in report["lines"])
    message.add_attachment(attached or "(no log lines)", filename="logs.txt")
    return message


def snapshot(site: str, data: dict[str, Any], now: float, recent_s: float = 300.0) -> dict[str, Any]:
    """A report on request: the most frequent recent problem (or none) with the latest lines."""
    lines = [e for e in data["entries"] if not site or e["service"].startswith(site.lower())]

    def age(entry: dict[str, Any]) -> float:
        try:
            return now - datetime.fromisoformat(str(entry["ts"]).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return float("inf")

    recent = [e for e in lines if age(e) <= recent_s]
    problems = Counter(e["label"] for e in recent if e["severity"] in ("problem", "warn"))
    down = [b["port"] for b in data["backends"] if not b["up"] and (not site or b["service"].startswith(site.lower()))]
    if down:
        problem, count, detail = "backend_down", len(down), f"not accepting connections: ports {down}"
    elif problems:
        problem, count = problems.most_common(1)[0]
        detail = next(e["text"] for e in reversed(recent) if e["label"] == problem)
    else:
        problem, count, detail = "status_report", 0, f"{len(recent)} log lines in the last 5 minutes"
    changes = sorted({e["text"] for e in recent if e["label"] == "setting_changed" and "cleared" not in e["text"]})
    return {"site": {"flutterzon": "Flutterzon", "myntra": "Myntra"}.get(site, "both sites"), "problem": problem,
            "count": count, "detail": detail, "at": now, "changes": changes, "lines": lines[-150:], "manual": True}


def load_config(path: Path = CONFIG) -> dict[str, Any]:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(TEMPLATE, fh, indent=2)
    return {**TEMPLATE, **json.loads(path.read_text())}


# Values arrive as arguments, never pasted into the script, so log text cannot run anything.
_MAIL_APP = """
on run argv
    set {theSender, theSubject, theBody, theFile} to {item 1 of argv, item 2 of argv, item 3 of argv, item 4 of argv}
    tell application "Mail"
        set msg to make new outgoing message with properties {subject:theSubject, content:theBody & return, visible:false}
        if theSender is not "" then set sender of msg to theSender
        tell msg
            repeat with i from 5 to count of argv
                make new to recipient at end of to recipients with properties {address:(item i of argv)}
            end repeat
            tell content to make new attachment with properties {file name:(POSIX file theFile)} at after the last paragraph
        end tell
        delay 3
        send msg
    end tell
end run
"""


def _send_with_mail_app(message: EmailMessage, config: dict[str, Any], outbox: Path) -> str:
    folder = outbox / "attachments" / f"{datetime.now():%Y%m%d_%H%M%S_%f}"
    folder.mkdir(parents=True, exist_ok=True)
    logs = folder / "logs.txt"
    logs.write_text(next(message.iter_attachments()).get_content())
    args = [config.get("sender", ""), str(message["Subject"]), message.get_body().get_content(), str(logs.resolve())]
    done = subprocess.run(["osascript", "-", *args, *config["to"]], input=_MAIL_APP, capture_output=True,
                          text=True, timeout=90)
    if done.returncode != 0:
        raise OSError(done.stderr.strip()[-200:] or "Mail could not send")
    return f"handed to the Mail app for {len(config['to'])} recipient(s)"


def deliver(message: EmailMessage, config: dict[str, Any], outbox: Path = OUTBOX) -> str:
    """Sends the email, or saves it when no password is set or sending fails."""
    reason = "no mail password set"
    if config.get("method") == "mail_app" and config.get("to"):
        try:
            return _send_with_mail_app(message, config, outbox)
        except (OSError, subprocess.SubprocessError) as exc:
            reason = f"Mail app failed ({str(exc)[:200]})"
    elif config.get("user") and config.get("password") and config.get("to"):
        try:
            with smtplib.SMTP_SSL(config["host"], int(config["port"]), timeout=30,
                                  context=ssl.create_default_context()) as server:
                server.login(config["user"], config["password"])
                refused = server.send_message(message)
            return f"sent to {len(config['to']) - len(refused)} recipient(s)"
        except (OSError, smtplib.SMTPException) as exc:
            reason = f"sending failed ({type(exc).__name__}: {str(exc)[:160]})"
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{datetime.now():%Y%m%d_%H%M%S_%f}.eml"
    path.write_bytes(bytes(message))
    return f"{reason}; saved to {path}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--now", action="store_true")
    ap.add_argument("--site", choices=["", "flutterzon", "myntra"], default="")
    ap.add_argument("--interval", type=float, default=2.0)
    args = ap.parse_args()
    config = load_config()
    if args.test:
        report = {"site": "Flutterzon", "problem": "slow_response", "count": 3, "detail": "test message, nothing is wrong",
                  "at": time.time(), "changes": [], "lines": []}
        print(deliver(compose(report, config), config), flush=True)
        return
    if args.now:
        report = snapshot(args.site, live.read(), time.time())
        outcome = deliver(compose(report, config), config)
        print("RESULT " + json.dumps({"outcome": outcome, "sent": outcome.startswith(("sent", "handed")),
                                      "problem": report["problem"], "recipients": len(config["to"]),
                                      "lines": len(report["lines"])}), flush=True)
        return
    watcher = Watcher()
    cursor = live.read()["cursor"]  # start from now: old problems are not mailed
    print(f"watching; recipients: {len(config['to'])}", flush=True)
    while True:
        time.sleep(args.interval)
        try:
            data = live.read(cursor)
            cursor = data["cursor"]
            for report in watcher.feed(data["entries"], data["backends"], time.time()):
                config = load_config()  # picked up without a restart
                outcome = deliver(compose(report, config), config)
                print(f"{datetime.now():%H:%M:%S} {report['site']} {report['problem']}: {outcome}", flush=True)
        except (OSError, ValueError) as exc:
            print(f"watch error: {exc}", flush=True)


if __name__ == "__main__":
    main()
