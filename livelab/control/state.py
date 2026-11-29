"""Live Lab control state (Task F4): validated knob values, auto-revert, reset, safe mode.

Rules enforced here (not in the HTTP layer, so every caller gets them):
- values are validated against hard bounds, and against safe-mode ceilings while
  safe mode is on (default);
- every fault MUST auto-revert (default 120 s, max 3600 s); config/infra knobs may
  persist (duration_s = 0) or auto-revert;
- every change, revert, reset, safe-mode toggle and rejected attempt is an event;
- backends read an immutable snapshot (``config()``), swapped atomically, so a slow
  infra actuation never blocks their polls.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from livelab.control.actuators import Actuator, NotAvailable
from livelab.control.params import (
    PARAMS,
    Param,
    ValidationError,
    coerce_value,
    exceeds_safe,
    validate_target,
)
from livelab.control.store import EventStore

Key = tuple[str, str]


class ControlError(Exception):
    def __init__(self, status: int, message: str, event: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.event = event


class ControlState:
    def __init__(self, store: EventStore, actuator: Actuator, *, default_fault_duration_s: float = 120.0,
                 max_duration_s: float = 3600.0, baseline_overrides: dict[str, Any] | None = None,
                 timer_factory: Callable[[float, Callable[[], None]], Any] | None = None) -> None:
        self.store = store
        self.actuator = actuator
        self.default_fault_duration_s = default_fault_duration_s
        self.max_duration_s = max_duration_s
        self._baseline = dict(baseline_overrides or {})
        self._values: dict[Key, Any] = {}
        self._timers: dict[Key, tuple[Any, int, str]] = {}  # key -> (timer, token, expires_at iso)
        self._tokens = itertools.count(1)
        self._lock = threading.RLock()
        self._infra_lock = threading.Lock()
        self.safe_mode = True
        self.version = 0
        self._snapshot: dict[str, Any] = {"version": 0, "safe_mode": True, "params": {}}
        self._timer_factory = timer_factory or self._thread_timer

    # ── reads ─────────────────────────────────────────────────────────────────
    def baseline(self, p: Param) -> Any:
        return self._baseline.get(p.name, p.default)

    def current(self, name: str, target: str = "all") -> Any:
        p = PARAMS[name]
        return self._values.get((name, target), self.baseline(p))

    def config(self) -> dict[str, Any]:
        """Effective non-baseline values for backends/proxy: {param: {target: value}}."""
        return self._snapshot

    def params_view(self) -> dict[str, Any]:
        now = datetime.now(UTC)
        with self._lock:
            out = []
            for p in PARAMS.values():
                d = p.to_dict()
                d["baseline"] = self.baseline(p)
                d["overrides"] = []
                for (name, target), v in sorted(self._values.items()):
                    if name != p.name:
                        continue
                    t = self._timers.get((name, target))
                    remaining = None
                    if t:
                        remaining = max(0.0, (datetime.fromisoformat(t[2]) - now).total_seconds())
                    d["overrides"].append({"target": target, "value": v,
                                           "expires_at": t[2] if t else None,
                                           "revert_in_s": round(remaining, 1) if remaining is not None else None})
                d["current"] = self._values.get((p.name, "all" if p.scope != "dependency" else p.targets[0]),
                                                self.baseline(p))
                out.append(d)
            return {"version": self.version, "safe_mode": self.safe_mode,
                    "default_fault_duration_s": self.default_fault_duration_s,
                    "max_duration_s": self.max_duration_s, "params": out}

    # ── writes ────────────────────────────────────────────────────────────────
    def set(self, name: str, value: Any, target: str | None = None, duration_s: float | None = None,
            actor: str = "api", reason: str = "") -> dict[str, Any]:
        p = PARAMS.get(name)
        if p is None:
            raise self._reject(name, target, value, actor, reason, 404, f"unknown parameter {name!r}")
        try:
            tgt = validate_target(p, target or "")
            new = coerce_value(p, value, self.safe_mode)
            dur = self._duration(p, duration_s, is_baseline=(new == self.baseline(p)))
        except ValidationError as exc:
            raise self._reject(name, target, value, actor, reason, 422, str(exc)) from exc

        if p.kind == "infra":
            return self._set_infra(p, tgt, new, dur, actor, reason)

        with self._lock:
            old = self.current(name, tgt)
            ev = self._commit(p, tgt, old, new, dur, actor, reason, kind="set")
        return ev

    def reset(self, actor: str = "api", reason: str = "") -> dict[str, Any]:
        """Return every knob to baseline. Infra knobs are actuated after the soft knobs."""
        with self._lock:
            changed = []
            infra = []
            for (name, target), old in sorted(self._values.items()):
                p = PARAMS[name]
                if p.kind == "infra":
                    infra.append((p, target, old))
                    continue
                self._cancel_timer((name, target))
                del self._values[(name, target)]
                changed.append({"param": name, "target": target, "old": old, "new": self.baseline(p)})
            self._publish()
            summary = self.store.append("reset", actor=actor, reason=reason,
                                        details={"changed": changed, "version": self.version})
            for c in changed:
                self.store.append("revert", actor=actor, param=c["param"], target=c["target"], old=c["old"],
                                  new=c["new"], reason=f"reset #{summary['id']}" + (f": {reason}" if reason else ""))
        errors = []
        for p, target, _old in infra:
            try:
                self._set_infra(p, target, self.baseline(p), 0, actor, f"reset #{summary['id']}", kind="revert")
            except ControlError as exc:
                errors.append(exc.message)
        return {"reset_event": summary, "changed": changed, "infra_errors": errors, "version": self.version}

    def set_safe_mode(self, enabled: bool, actor: str = "api", reason: str = "") -> dict[str, Any]:
        with self._lock:
            old = self.safe_mode
            self.safe_mode = bool(enabled)
            clamped = []
            if self.safe_mode:
                for (name, target), v in list(self._values.items()):
                    p = PARAMS[name]
                    if exceeds_safe(p, v) and p.kind != "infra":
                        self._cancel_timer((name, target))
                        del self._values[(name, target)]
                        clamped.append({"param": name, "target": target, "old": v, "new": self.baseline(p)})
            self._publish()
            ev = self.store.append("safe_mode", actor=actor, param="safe_mode", old=old, new=self.safe_mode,
                                   reason=reason, details={"reverted_above_ceiling": clamped})
            for c in clamped:
                self.store.append("revert", actor="safe_mode", param=c["param"], target=c["target"],
                                  old=c["old"], new=c["new"], reason=f"above safe ceiling (event #{ev['id']})")
            return ev

    def shutdown(self) -> None:
        with self._lock:
            for key in list(self._timers):
                self._cancel_timer(key)

    # ── internals ─────────────────────────────────────────────────────────────
    def _duration(self, p: Param, duration_s: float | None, is_baseline: bool) -> float:
        if is_baseline:
            return 0.0
        if duration_s is None:
            return self.default_fault_duration_s if p.kind == "fault" else 0.0
        try:
            d = float(duration_s)
        except (TypeError, ValueError) as exc:
            raise ValidationError("duration_s must be a number of seconds") from exc
        if d < 0 or d > self.max_duration_s:
            raise ValidationError(f"duration_s must be between 0 and {self.max_duration_s:g}")
        if p.kind == "fault" and d == 0:
            raise ValidationError("faults must auto-revert: duration_s must be > 0")
        return d

    def _commit(self, p: Param, tgt: str, old: Any, new: Any, dur: float, actor: str, reason: str,
                kind: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        key = (p.name, tgt)
        self._cancel_timer(key)
        if new == self.baseline(p):
            self._values.pop(key, None)
        else:
            self._values[key] = new
        expires_at = None
        if dur > 0:
            token = next(self._tokens)
            expires_at = (datetime.now(UTC) + timedelta(seconds=dur)).isoformat()
            timer = self._timer_factory(dur, lambda k=key, t=token: self._expire(k, t))
            self._timers[key] = (timer, token, expires_at)
        self._publish()
        details = {"version": self.version, "duration_s": dur, "expires_at": expires_at,
                   "apply": p.apply, "layer": p.layer, **(extra or {})}
        return self.store.append(kind, actor=actor, param=p.name, target=tgt, old=old, new=new,
                                 reason=reason, details=details)

    def _set_infra(self, p: Param, tgt: str, new: Any, dur: float, actor: str, reason: str,
                   kind: str = "set") -> dict[str, Any]:
        with self._infra_lock:
            old = self.current(p.name, tgt)
            if old == new and kind == "set":
                with self._lock:
                    return self._commit(p, tgt, old, new, dur, actor, reason, kind, {"actuator": "no-op"})
            infra_state = {n: self.current(n) for n, q in PARAMS.items() if q.kind == "infra"}
            infra_state[p.name] = new
            t0 = time.monotonic()
            try:
                out = self.actuator.apply(p.name, new, infra_state)
            except NotAvailable as exc:
                raise self._reject(p.name, tgt, new, actor, reason, 501, str(exc), outcome="not_available") from exc
            except Exception as exc:  # actuator failure: state unchanged
                raise self._reject(p.name, tgt, new, actor, reason, 502, f"actuation failed: {exc}",
                                   outcome="failed") from exc
            with self._lock:
                return self._commit(p, tgt, old, new, dur, actor, reason, kind,
                                    {"actuator": out, "actuation_s": round(time.monotonic() - t0, 2)})

    def _reject(self, name: str, target: str | None, value: Any, actor: str, reason: str, status: int,
                message: str, outcome: str = "rejected") -> ControlError:
        ev = self.store.append("set", actor=actor, param=name, target=target, new=value, reason=reason,
                               outcome=outcome, details={"error": message, "status": status})
        return ControlError(status, message, ev)

    def _expire(self, key: Key, token: int) -> None:
        p = PARAMS[key[0]]
        if p.kind == "infra":
            with self._lock:
                t = self._timers.get(key)
                if not t or t[1] != token:
                    return
            try:
                self._set_infra(p, key[1], self.baseline(p), 0, "auto-revert", "duration elapsed", kind="revert")
            except ControlError:
                pass
            return
        with self._lock:
            t = self._timers.get(key)
            if not t or t[1] != token:
                return  # superseded by a newer set
            old = self._values.get(key, self.baseline(p))
            self._commit(p, key[1], old, self.baseline(p), 0, "auto-revert", "duration elapsed", kind="revert")

    def _cancel_timer(self, key: Key) -> None:
        t = self._timers.pop(key, None)
        if t and hasattr(t[0], "cancel"):
            t[0].cancel()

    def _publish(self) -> None:
        self.version += 1
        params: dict[str, dict[str, Any]] = {}
        for (name, target), v in self._values.items():
            params.setdefault(name, {})[target] = v
        self._snapshot = {"version": self.version, "safe_mode": self.safe_mode, "params": params}

    @staticmethod
    def _thread_timer(delay: float, fn: Callable[[], None]) -> threading.Timer:
        t = threading.Timer(delay, fn)
        t.daemon = True
        t.start()
        return t
