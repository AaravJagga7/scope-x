"""Email alerter tests. No mail is ever sent."""

from __future__ import annotations

from datetime import UTC, datetime

from scopex.logintel import alerter


def _slow(label="slow_response", severity="problem"):
    return {"service": "flutterzon-backend", "label": label, "severity": severity, "ts": "t", "port": 8105,
            "text": "GET /x → 200 in 900 ms"}


def test_needs_repeats_then_respects_cooldown() -> None:
    w = alerter.Watcher()
    assert not w.feed([_slow(), _slow()], [], 0)
    assert [r["problem"] for r in w.feed([_slow()], [], 1)] == ["slow_response"]
    assert not w.feed([_slow()] * 5, [], 2)
    assert w.feed([_slow()] * 3, [], 2 + alerter.COOLDOWN_S)


def test_old_hits_expire_and_healthy_lines_do_not_count() -> None:
    w = alerter.Watcher()
    w.feed([_slow(), _slow()], [], 0)
    assert not w.feed([_slow()], [], alerter.WINDOW_S + 1)
    assert not w.feed([_slow("normal", "ok")] * 10, [], 100)


def test_hourly_limit() -> None:
    w = alerter.Watcher()
    sent = sum(len(w.feed([_slow(f"kind{i}")] * 3, [], i)) for i in range(20))
    assert sent == alerter.MAX_PER_HOUR


def test_backend_down_needs_consecutive_failures() -> None:
    w = alerter.Watcher()
    down = [{"service": "myntra-backend", "port": 8205, "up": False}]
    up = [{**down[0], "up": True}]
    assert not w.feed([], down, 0) and not w.feed([], down, 1) and not w.feed([], up, 2)
    results = [w.feed([], down, 3 + i) for i in range(5)]
    assert [len(r) for r in results] == [0, 0, 1, 0, 0]


def test_email_has_cause_fix_logs_and_no_personal_data(tmp_path) -> None:
    w = alerter.Watcher()
    change = _slow("setting_changed", "change") | {"text": "settings applied: latency_ms all=900"}
    w.feed([change], [], 0)
    secret = _slow() | {"text": "user a@b.com token eyJa.eyJb.c phone 9876543210 mongodb://u:p@host/db"}
    report = w.feed([_slow(), _slow(), secret], [], 5)[0]
    message = alerter.compose(report, {"to": ["one@example.com", "two@example.com"]})
    body = message.get_body().get_content()
    logs = next(message.iter_attachments()).get_content()
    assert "latency_ms all=900" in body and "SUGGESTED SOLUTION" in body
    for leak in ("a@b.com", "eyJa", "9876543210", "u:p@host"):
        assert leak not in body + logs
    outcome = alerter.deliver(message, {"password": ""}, tmp_path)
    assert "no mail password" in outcome and len(list(tmp_path.glob("*.eml"))) == 1


def test_mail_app_gets_log_text_as_arguments_only(tmp_path, monkeypatch) -> None:
    calls = {}

    def fake_run(command, **kwargs):
        calls.update(command=command, script=kwargs["input"])
        return type("R", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(alerter.subprocess, "run", fake_run)
    hostile = _slow() | {"text": '" & do shell script "echo pwned'}
    report = alerter.Watcher().feed([hostile] * 3, [], 0)[0]
    config = {"method": "mail_app", "to": ["one@example.com"]}
    outcome = alerter.deliver(alerter.compose(report, config), config, tmp_path)
    assert "handed to the Mail app" in outcome
    assert "pwned" not in calls["script"] and calls["command"][-1] == "one@example.com"


def test_manual_snapshot_picks_recent_problem_and_site() -> None:
    now = 1_800_000_000.0
    stamp = datetime.fromtimestamp(now - 10, tz=UTC).isoformat()
    old = datetime.fromtimestamp(now - 3600, tz=UTC).isoformat()
    entries = [_slow() | {"ts": stamp}, _slow("server_error") | {"ts": old},
               _slow("normal", "ok") | {"ts": stamp, "service": "myntra-backend"}]
    data = {"entries": entries, "backends": []}
    report = alerter.snapshot("flutterzon", data, now)
    assert report["problem"] == "slow_response" and len(report["lines"]) == 2
    quiet = alerter.snapshot("myntra", data, now)
    assert quiet["problem"] == "status_report"
    body = alerter.compose(quiet, {"to": ["one@example.com"]}).get_body().get_content()
    assert "requested by hand" in body and "No problem found" in body
