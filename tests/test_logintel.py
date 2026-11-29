"""Log pipeline tests (no model download or network needed)."""

from __future__ import annotations

import json

import numpy as np
import pytest

from scopex.logintel import generate, live, llm, pipeline, rules


def test_every_problem_has_separate_wording_groups() -> None:
    for label, groups in generate.T.items():
        texts = [t for g in ("known", "dev", "unseen") for _, t in groups[g]]
        assert len(texts) == len(set(texts)), label


def test_unseen_wordings_are_not_in_the_few_shot_prompt() -> None:
    shown = llm.prompt()
    for groups in generate.T.values():
        for _, template in groups["unseen"] + groups["dev"]:
            text = template.format(route="/api/x", ms=1200, n=40, id="abc123abc123", ip="10.0.0.5")
            assert rules.mask(text) not in shown


def test_regex_covers_known_wordings_but_not_the_no_rule_classes() -> None:
    for line in generate.dataset(1, ("known",), 600):
        hit = rules.match(line["msg"])
        if line["label"] in generate.NO_RULE:
            assert hit is None, line["msg"]
        elif line["label"] != "normal":
            assert hit == line["label"], line["msg"]


def test_masking_removes_identifiers() -> None:
    masked = rules.mask("user a@b.com from 10.0.0.9:27017 order 4f3a9c1d2e8b took 1532 ms token eyJh.eyJi.c2ln")
    assert "<email>" in masked and "<ip>" in masked and "<id>" in masked and "<num>" in masked and "<token>" in masked
    assert not any(secret in masked for secret in ("a@b.com", "10.0.0.9", "4f3a9c1d2e8b", "1532", "eyJh"))


def test_llm_reply_parsing_refuses_unknown_labels() -> None:
    assert llm.parse('ok {"1": "disk_full", "2": "drop tables"} done', 3) == ["disk_full", "unknown", "unknown"]
    assert llm.parse("not json", 1) == ["unknown"]


def test_llm_is_skipped_without_a_key(monkeypatch) -> None:
    monkeypatch.setattr(llm, "api_key", lambda: None)
    labels, usage = llm.classify([("error", "something new")], use_cache=False)
    assert labels == ["unknown"] and "key" in usage["error"]


def test_impure_cluster_gets_no_label() -> None:
    def row(rule):
        return {"rule": rule, "count": 1}

    rows = [row("db_connection"), row("auth_failure"), row(None)]
    same = np.tile([1.0, 0.0], (3, 1))
    assert pipeline.cluster(rows, same, 0.2) == [None, None, None]
    rows = [row("db_connection"), row("db_connection"), row(None)]
    assert pipeline.cluster(rows, same, 0.2) == [None, None, "db_connection"]


def _warn(ts: float, msg: str = "db pool waiting queue length=5") -> dict:
    return {"ts": ts, "service": "myntra-backend", "level": "warn", "msg": msg}


def test_prediction_needs_repeated_warnings_inside_the_window() -> None:
    assert not rules.predict_failures([_warn(0), _warn(100), _warn(200)])
    alerts = rules.predict_failures([_warn(0), _warn(10), _warn(20), _warn(30)])
    assert [a["at"] for a in alerts] == [20]
    event = {"service": "myntra-backend", "problem": "pool_exhausted", "start": 0, "failure_at": 60}
    score = rules.score_alerts(alerts, [event])
    assert score["predicted"] == 1 and score["false_alarms"] == 0 and score["median_lead_s"] == 40


def _log(tmp_path, *records, name=".backend_8105.log", tail=""):
    path = tmp_path / name
    with path.open("a") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in records) + tail)
    return path


def _req(status=200, ms=5.0, request_id="abc", path="/api/products"):
    return {"ts": "2026-01-01T00:00:00Z", "level": "info", "msg": "request", "method": "GET", "path": path,
            "status": status, "latencyMs": ms, "requestId": request_id}


@pytest.mark.parametrize("record,expected", [
    (_req(), "normal"), (_req(ms=900), "slow_response"), (_req(status=503), "server_error"),
    (_req(status=401), "auth_failure"), ({"msg": "control_config_applied", "params": {}}, "setting_changed"),
    ({"msg": "db_error", "level": "error", "error": "boom"}, "database_error"),
])
def test_live_labels(record, expected) -> None:
    assert live.label(json.dumps(record), "flutterzon-backend")["label"] == expected


def test_live_read_returns_only_new_complete_lines(tmp_path) -> None:
    path = _log(tmp_path, _req(request_id="scopex-probe-1"), tail='{"msg": "requ')
    first = live.read(root=tmp_path)
    assert [e["probe"] for e in first["entries"]] == [True]
    assert live.read(first["cursor"], root=tmp_path)["entries"] == []
    path.write_text(path.read_text() + 'est", "status": 500}\n')
    assert [e["label"] for e in live.read(first["cursor"], root=tmp_path)["entries"]] == ["server_error"]
    path.write_text(json.dumps(_req()) + "\n")  # restarted file
    assert len(live.read({path.name: 10_000}, root=tmp_path)["entries"]) == 1


def test_live_cursor_cannot_open_other_files(tmp_path) -> None:
    (tmp_path / "secret.log").write_text("MongoNetworkError secret\n")
    assert live.read({"secret.log": 0, "../secret.log": 0}, root=tmp_path)["entries"] == []
