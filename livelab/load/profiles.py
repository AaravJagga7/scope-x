"""Load profiles for the Flutterzon load generator (Task F5).

A profile turns the live settings into a schedule: at elapsed time ``t`` it gives
the offered request rate and checkout share, plus one-shot bursts. Everything is a
pure function of (settings, t) so it is unit-testable and changes made while a run
is active (rps, mix, burst size) take effect at the next arrival.

Rate unit: HTTP requests per second offered to Flutterzon. A checkout journey is two
requests (add-to-cart + place order); a browse journey is one.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

PROFILES: dict[str, dict[str, Any]] = {
    "browsing_heavy": {"label": "Browsing-heavy", "checkout_share": 0.1,
                       "about": "Constant rate, 90% browse/search/view, 10% checkout."},
    "checkout_heavy": {"label": "Checkout-heavy", "checkout_share": 0.6,
                       "about": "Constant rate, 60% of journeys add to cart and place an order."},
    "mixed": {"label": "Mixed", "checkout_share": 0.3, "about": "Constant rate, 70/30 browse/checkout."},
    "flash_sale": {"label": "Flash sale", "checkout_share": 0.3,
                   "about": "Baseline, then a spike of peak_multiplier x rps for spike_s where checkouts target "
                            "the limited-stock flash item (checkout share 0.8), then back to baseline."},
    "ramp": {"label": "Ramp", "checkout_share": 0.3,
             "about": "Linear ramp from 10% to 100% of rps over ramp_s, then hold."},
    "steps": {"label": "Steps", "checkout_share": 0.3,
              "about": "Hold each level in `levels` (req/s) for step_s; rps scales all levels proportionally."},
    "burst": {"label": "Burst", "checkout_share": 0.3,
              "about": "Constant rate plus one burst of burst_size journeys fired at once at burst_at_s."},
    "repeated_bursts": {"label": "Repeated bursts", "checkout_share": 0.3,
                        "about": "Constant rate plus a burst of burst_size journeys every burst_every_s."},
    "retry_heavy": {"label": "Retry-heavy", "checkout_share": 0.3,
                    "about": "Mixed traffic where clients retry every failed request immediately up to "
                             "retry_count times (no backoff) — amplifies load under failure."},
}


@dataclass
class LoadSettings:
    profile: str = "mixed"
    mode: str = "open"               # open = constant arrival rate; closed = N users with pacing
    rps: float = 10.0                # base offered rate (req/s); profiles scale it
    users: int = 20                  # closed mode: virtual users; open mode: size of the test-user token pool used
    checkout_share: float | None = None  # None = profile default
    arrival: str = "uniform"         # open mode: uniform | poisson
    duration_s: float = 300.0        # auto-stop
    peak_multiplier: float = 5.0     # flash_sale
    pre_s: float = 20.0              # flash_sale: baseline before the spike
    spike_s: float = 30.0            # flash_sale
    ramp_s: float = 60.0             # ramp
    levels: list[float] = field(default_factory=lambda: [5.0, 10.0, 20.0, 40.0])  # steps (req/s)
    step_s: float = 15.0             # steps
    burst_size: int = 50             # burst / repeated_bursts (journeys)
    burst_at_s: float = 10.0         # burst
    burst_every_s: float = 15.0      # repeated_bursts
    retry_count: int = 3             # retry_heavy (0 elsewhere unless set)
    target_url: str = "http://127.0.0.1:8000"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def share(self) -> float:
        return float(self.checkout_share if self.checkout_share is not None
                     else PROFILES.get(self.profile, PROFILES["mixed"])["checkout_share"])

    def total_s(self) -> float:
        """Natural length of the profile (bounded by duration_s)."""
        if self.profile == "steps":
            return min(self.duration_s, self.step_s * len(self.levels))
        return self.duration_s


def multiplier(s: LoadSettings, t: float) -> float:
    """Offered rate at time t = s.rps * multiplier(s, t)."""
    if s.profile == "flash_sale":
        return s.peak_multiplier if s.pre_s <= t < s.pre_s + s.spike_s else 1.0
    if s.profile == "ramp":
        return 0.1 + 0.9 * min(1.0, max(0.0, t / s.ramp_s)) if s.ramp_s > 0 else 1.0
    if s.profile == "steps":
        if not s.levels or s.levels[0] <= 0:
            return 1.0
        i = min(len(s.levels) - 1, int(t // s.step_s)) if s.step_s > 0 else 0
        return s.levels[i] / s.levels[0]
    return 1.0


def phase(s: LoadSettings, t: float) -> str:
    if s.profile == "flash_sale":
        return "before" if t < s.pre_s else "spike" if t < s.pre_s + s.spike_s else "after"
    if s.profile == "ramp":
        return "ramping" if t < s.ramp_s else "hold"
    if s.profile == "steps":
        i = min(len(s.levels) - 1, int(t // s.step_s)) if s.step_s > 0 else 0
        return f"step {i + 1}/{len(s.levels)} @ {s.rps * multiplier(s, t):g} req/s"
    return "steady"


def rate(s: LoadSettings, t: float) -> float:
    return s.rps * multiplier(s, t)


def checkout_share(s: LoadSettings, t: float) -> float:
    if s.profile == "flash_sale" and phase(s, t) == "spike":
        return max(s.share(), 0.8)
    return s.share()


def uses_flash_item(s: LoadSettings, t: float) -> bool:
    return s.profile == "flash_sale" and phase(s, t) == "spike"


def bursts_due(s: LoadSettings, t_prev: float, t_now: float) -> int:
    """Number of journeys to fire as a burst in (t_prev, t_now]."""
    if s.burst_size <= 0:
        return 0
    if s.profile == "burst":
        return s.burst_size if t_prev < s.burst_at_s <= t_now else 0
    if s.profile == "repeated_bursts" and s.burst_every_s > 0:
        n = int(t_now // s.burst_every_s) - int(t_prev // s.burst_every_s)
        return s.burst_size * max(0, n) if t_now >= s.burst_every_s else 0
    return 0


def retries(s: LoadSettings) -> int:
    return s.retry_count if s.profile == "retry_heavy" else 0


def peak_rate(s: LoadSettings) -> float:
    """Highest steady offered rate the profile will reach (bursts excluded)."""
    if s.profile == "flash_sale":
        return s.rps * max(1.0, s.peak_multiplier)
    if s.profile == "steps" and s.levels and s.levels[0] > 0:
        return s.rps * max(s.levels) / s.levels[0]
    return s.rps


class SettingsError(ValueError):
    pass


LIMITS = {
    "rps": (0.1, None), "users": (1, 500), "checkout_share": (0.0, 1.0), "duration_s": (5.0, 3600.0),
    "peak_multiplier": (1.0, 20.0), "pre_s": (0.0, 600.0), "spike_s": (1.0, 600.0), "ramp_s": (1.0, 1800.0),
    "step_s": (2.0, 600.0), "burst_size": (0, 2000), "burst_at_s": (0.0, 3600.0), "burst_every_s": (1.0, 600.0),
    "retry_count": (0, 5),
}


def apply_changes(base: LoadSettings, changes: dict[str, Any], max_rps: float) -> LoadSettings:
    """Return a validated copy of *base* with *changes*; raises SettingsError."""
    d = base.to_dict()
    unknown = set(changes) - set(d)
    if unknown:
        raise SettingsError(f"unknown setting(s): {sorted(unknown)}")
    d.update(changes)
    s = LoadSettings(**d)
    if s.profile not in PROFILES:
        raise SettingsError(f"profile must be one of {sorted(PROFILES)}")
    if s.mode not in ("open", "closed"):
        raise SettingsError("mode must be 'open' or 'closed'")
    if s.arrival not in ("uniform", "poisson"):
        raise SettingsError("arrival must be 'uniform' or 'poisson'")
    for k, (lo, hi) in LIMITS.items():
        v = getattr(s, k)
        if v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError) as exc:
            raise SettingsError(f"{k} must be a number") from exc
        if v != v or (lo is not None and v < lo) or (hi is not None and v > hi):
            raise SettingsError(f"{k}={v} outside [{lo}, {hi if hi is not None else 'max'}]")
    s.rps, s.users, s.burst_size, s.retry_count = float(s.rps), int(s.users), int(s.burst_size), int(s.retry_count)
    s.levels = [float(x) for x in (s.levels or [])]
    if s.profile == "steps" and (not s.levels or min(s.levels) <= 0 or len(s.levels) > 20):
        raise SettingsError("steps needs 1-20 positive levels")
    if s.profile == "steps" and changes.get("levels") is not None and "rps" not in changes:
        s.rps = s.levels[0]  # levels are absolute req/s; rps then scales them
    if peak_rate(s) > max_rps:
        raise SettingsError(f"peak offered rate {peak_rate(s):.1f} req/s exceeds this machine's ceiling of "
                            f"{max_rps:g} req/s (LIVELAB_LOAD_MAX_RPS)")
    host = s.target_url.split("//", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0]
    if host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        raise SettingsError("target_url must be a local address: the load generator never targets external hosts")
    return s
