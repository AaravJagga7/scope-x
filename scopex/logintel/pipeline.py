"""Regex -> BERT embeddings + DBSCAN -> few-shot LLM, evaluated against synthetic ground truth."""

from __future__ import annotations

import json
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.cluster import DBSCAN

from scopex.logintel import generate, llm, rules

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "data" / "logintel_summary.json"
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"  # a small BERT-family encoder
EPS_GRID = (0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45)
MIN_SAMPLES = 2
PURITY = 0.6


@lru_cache(maxsize=1)
def _encoder() -> Any:
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(EMBED_MODEL)


def embed(texts: list[str]) -> np.ndarray:
    return _encoder().encode(texts, normalize_embeddings=True, show_progress_bar=False)


def _unique(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per masked message: the unit that is embedded, clustered and sent to the LLM."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for line in lines:
        key = (line["level"], rules.mask(line["msg"]))
        row = rows.setdefault(key, {"level": key[0], "text": key[1], "msg": line["msg"], "count": 0,
                                    "truth": Counter(), "group": line["group"], "rule": rules.match(line["msg"])})
        row["count"] += 1
        row["truth"][line["label"]] += 1
    return list(rows.values())


def cluster(rows: list[dict[str, Any]], vectors: np.ndarray, eps: float) -> list[str | None]:
    """DBSCAN, then each cluster takes the majority regex label of its members (if pure enough).

    Returns a label per row for rows the regex missed; None means 'still unclassified'.
    """
    ids = DBSCAN(eps=eps, min_samples=MIN_SAMPLES, metric="cosine").fit_predict(vectors)
    names: dict[int, str] = {}
    for c in set(ids) - {-1}:
        votes: Counter = Counter()
        for row, cid in zip(rows, ids, strict=True):
            if cid == c and row["rule"]:
                votes[row["rule"]] += row["count"]
        if votes:
            label, n = votes.most_common(1)[0]
            if n / sum(votes.values()) >= PURITY:
                names[c] = label
    for row, cid in zip(rows, ids, strict=True):
        row["cluster"] = int(cid)
    return [None if row["rule"] else names.get(int(cid)) for row, cid in zip(rows, ids, strict=True)]


def tune_eps(seed: int = 11) -> tuple[float, list[dict[str, Any]]]:
    """Chooses eps on development logs only (known + dev wordings; test wordings never seen)."""
    rows = _unique(generate.dataset(seed, ("known", "dev")))
    vectors = embed([r["text"] for r in rows])
    table = []
    for eps in EPS_GRID:
        labels = cluster(rows, vectors, eps)
        unmatched = [(r, lab) for r, lab in zip(rows, labels, strict=True) if not r["rule"]]
        right = sum(r["truth"][lab] for r, lab in unmatched if lab)
        wrong = sum(r["count"] - r["truth"][lab] for r, lab in unmatched if lab)
        table.append({"eps": eps, "right": right, "wrong": wrong, "score": right - 2 * wrong})
    best = max(table, key=lambda t: (t["score"], -t["eps"]))
    return best["eps"], table


def _stage_metrics(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    total = sum(r["count"] for r in rows)
    labelled = [r for r in rows if r.get(key)]
    n = sum(r["count"] for r in labelled)
    right = sum(r["truth"][r[key]] for r in labelled)
    unseen = [r for r in rows if r["group"] == "unseen"]
    unseen_total = sum(r["count"] for r in unseen)
    return {
        "coverage": round(n / total, 4), "precision": round(right / n, 4) if n else None,
        "accuracy": round(right / total, 4),
        "unseen_accuracy": round(sum(r["truth"][r[key]] for r in unseen if r.get(key)) / unseen_total, 4) if unseen_total else None,
    }


def run(seed: int = 2024, use_llm: bool = True) -> dict[str, Any]:
    started = time.time()
    eps, eps_table = tune_eps()
    lines = generate.dataset(seed, ("known", "unseen"))
    rows = _unique(lines)
    vectors = embed([r["text"] for r in rows])
    from_cluster = cluster(rows, vectors, eps)
    for row, label in zip(rows, from_cluster, strict=True):
        row["s1"] = row["rule"]
        row["s2"] = row["rule"] or label
    leftover = [r for r in rows if not r["s2"]]
    usage: dict[str, Any] = {"asked": 0, "requests": 0, "tokens": 0, "error": "LLM stage skipped"}
    answers = ["unknown"] * len(leftover)
    if use_llm and leftover:
        answers, usage = llm.classify([(r["level"], r["msg"]) for r in leftover])
    for row, answer in zip(leftover, answers, strict=True):
        row["llm"] = answer
    for row in rows:
        guess = row["s2"] or row.get("llm")
        row["s3"] = None if guess == "unknown" else guess
        row["by"] = "regex" if row["rule"] else "cluster" if row["s2"] else "llm" if row["s3"] else "unclassified"
    # What the LLM would score alone on every unseen wording is not measured: it only sees leftovers.
    asked_lines = sum(r["count"] for r in leftover)
    llm_right = sum(r["truth"][r["llm"]] for r in leftover if r.get("llm") in generate.CLASSES)

    timeline, events = generate.timeline(seed + 1)
    alerts = rules.predict_failures(timeline)
    clusters = []
    for c in sorted({r["cluster"] for r in rows} - {-1}):
        members = [r for r in rows if r["cluster"] == c]
        label = Counter(r["s2"] for r in members if r["s2"]).most_common(1)
        clusters.append({"id": c, "label": label[0][0] if label else None, "messages": len(members),
                         "lines": sum(r["count"] for r in members), "examples": [r["text"] for r in members[:3]]})
    return {
        "label": "SYNTHETIC logs with generated ground truth; results are not evidence about real production logs",
        "created_at": time.time(), "seed": seed, "seconds": round(time.time() - started, 1),
        "embedding_model": EMBED_MODEL, "eps": eps, "min_samples": MIN_SAMPLES, "eps_tuning": eps_table,
        "lines": len(lines), "unique_messages": len(rows),
        "no_rule_classes": list(generate.NO_RULE),
        "stages": [
            {"name": "1. Regex", **_stage_metrics(rows, "s1")},
            {"name": "2. + BERT and DBSCAN", **_stage_metrics(rows, "s2")},
            {"name": "3. + Groq few-shot", **_stage_metrics(rows, "s3")},
        ],
        "handled_by": dict(Counter({k: sum(r["count"] for r in rows if r["by"] == k) for k in ("regex", "cluster", "llm", "unclassified")})),
        "llm": {**usage, "unique_messages": len(leftover), "lines": asked_lines,
                "precision_on_leftovers": round(llm_right / asked_lines, 4) if asked_lines else None},
        "clusters": clusters,
        "samples": [{"by": r["by"], "level": r["level"], "text": r["text"], "lines": r["count"], "predicted": r["s3"],
                     "truth": r["truth"].most_common(1)[0][0]} for r in sorted(rows, key=lambda r: (r["by"], -r["count"]))],
        "prediction": {**rules.score_alerts(alerts, events), "rule": "3 matching warnings within 90 s",
                       "recent": alerts[-8:]},
    }


def classify_one(message: str, level: str = "error", use_llm: bool = True) -> dict[str, Any]:
    """The cascade for a single new line: regex, then nearest known example, then the LLM."""
    hit = rules.match(message)
    if hit:
        return {"label": hit, "by": "regex"}
    examples = [(label, rules.mask(t.format(route="/api/x", ms=900, n=20, id="abc123abc123", ip="10.0.0.5")))
                for label in generate.CLASSES for _, t in generate.T[label]["known"]]
    vectors = embed([rules.mask(message)] + [text for _, text in examples])
    distance = 1 - vectors[1:] @ vectors[0]
    best = int(np.argmin(distance))
    eps = json.loads(OUT.read_text())["eps"] if OUT.exists() else 0.25
    if distance[best] <= eps:
        return {"label": examples[best][0], "by": "similarity", "distance": round(float(distance[best]), 3),
                "nearest": examples[best][1]}
    if not use_llm:
        return {"label": "unknown", "by": "unclassified"}
    labels, usage = llm.classify([(level, message)])
    return {"label": labels[0], "by": "llm" if not usage["error"] else "unclassified", "error": usage["error"],
            "nearest_distance": round(float(distance[best]), 3)}
