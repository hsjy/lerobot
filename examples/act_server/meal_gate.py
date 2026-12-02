"""Meal-state gate for the keyboard-switchable ACT server.

Before switching to a feeding-related checkpoint, ask the vision service for
the current meal state and refuse (or redirect to a return checkpoint) when the
plate is missing or empty.

Why HTTP instead of ROS: this server runs in the GPU container, which has no
ROS2/rclpy. The detection service already exposes the stable state over HTTP
(``GET /state``), and both containers share the host network.

The gate is deliberately side-effect free: it only decides what the keyboard
handler should do. Executing the switch (including the automatic return) is
still the caller's job, so the behaviour is easy to test.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field

DEFAULT_URL = "http://127.0.0.1:8010/state"

# label=token+token;...   tokens: require_food / require_plate / return:<label>
DEFAULT_POLICY = (
    "pick_from_home=require_food;"
    "pick_from_feeding=require_food+return:return_from_feeding"
)


@dataclass(frozen=True)
class MealSnapshot:
    """The stable meal state published by the vision service."""

    state: str
    plate_present: bool
    food_remaining: bool
    stamp: float
    since: float
    # Server-side timestamp taken when /state was served. Freshness must use this:
    # ``stamp`` comes from whoever called /infer and may use a different clock.
    served_at: float = 0.0


@dataclass(frozen=True)
class GateRule:
    require_food: bool = False
    require_plate: bool = False
    auto_return: str = ""


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str = ""
    auto_return: str = ""
    snapshot: MealSnapshot | None = None


def parse_policy(spec: str) -> dict[str, GateRule]:
    """Parse ``label=require_food+return:return_from_feeding;...``."""
    rules: dict[str, GateRule] = {}
    for chunk in spec.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise ValueError(f"policy entry must be label=tokens, got {chunk!r}")
        label, tokens = chunk.split("=", 1)
        require_food = require_plate = False
        auto_return = ""
        for token in tokens.split("+"):
            token = token.strip()
            if token == "require_food":
                require_food = True
            elif token == "require_plate":
                require_plate = True
            elif token.startswith("return:"):
                auto_return = token.split(":", 1)[1].strip()
            elif token:
                raise ValueError(f"unknown policy token {token!r} in {label!r}")
        rules[label.strip()] = GateRule(
            require_food=require_food,
            require_plate=require_plate,
            auto_return=auto_return,
        )
    return rules


def fetch_meal_state(url: str = DEFAULT_URL, timeout: float = 0.8) -> MealSnapshot:
    """Read ``/state`` from the vision service; raises on any failure."""
    request = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("state payload is not a JSON object")
    missing = [key for key in ("state", "plate_present", "food_remaining") if key not in payload]
    if missing:
        raise ValueError(f"state payload missing keys: {missing}")
    return MealSnapshot(
        state=str(payload["state"]),
        plate_present=bool(payload["plate_present"]),
        food_remaining=bool(payload["food_remaining"]),
        stamp=float(payload.get("stamp") or 0.0),
        since=float(payload.get("since") or 0.0),
        served_at=float(payload.get("served_at") or 0.0),
    )


@dataclass
class MealGate:
    """Decide whether switching to ``label`` is currently allowed."""

    url: str = DEFAULT_URL
    policy: str = DEFAULT_POLICY
    timeout: float = 0.8
    max_age_s: float = 3.0
    min_stable_s: float = 0.0
    fail_open: bool = False
    enabled: bool = True
    fetcher: Callable[[str, float], MealSnapshot] = fetch_meal_state
    clock: Callable[[], float] = time.time
    rules: dict[str, GateRule] = field(init=False)

    def __post_init__(self) -> None:
        self.rules = parse_policy(self.policy)

    def is_gated(self, label: str) -> bool:
        return self.enabled and label in self.rules

    def check(self, label: str) -> GateDecision:
        rule = self.rules.get(label)
        if not self.enabled or rule is None:
            return GateDecision(allowed=True, reason="not gated")

        try:
            snapshot = self.fetcher(self.url, self.timeout)
        except Exception as exc:  # noqa: BLE001 - any transport/parse error blocks the switch
            if self.fail_open:
                return GateDecision(True, f"检测服务不可用，按 fail-open 放行：{exc}")
            return GateDecision(
                False,
                f"检测服务不可用，拒绝切换到 {label}：{type(exc).__name__}: {exc}",
                rule.auto_return,
            )

        now = self.clock()
        reference = snapshot.served_at or snapshot.stamp
        if reference and self.max_age_s > 0 and now - reference > self.max_age_s:
            return GateDecision(
                False,
                f"餐盘状态已过期 {now - reference:.1f}s（阈值 {self.max_age_s:.1f}s），拒绝切换到 {label}",
                rule.auto_return,
                snapshot,
            )
        if (
            self.min_stable_s > 0
            and snapshot.since
            and now - snapshot.since < self.min_stable_s
        ):
            return GateDecision(
                False,
                f"餐盘状态刚变化 {now - snapshot.since:.1f}s，未稳定（阈值 {self.min_stable_s:.1f}s），"
                f"拒绝切换到 {label}",
                rule.auto_return,
                snapshot,
            )

        if rule.require_plate or rule.require_food:
            if not snapshot.plate_present:
                return GateDecision(
                    False, f"没有餐盘，拒绝切换到 {label}", rule.auto_return, snapshot
                )
            if rule.require_food and not snapshot.food_remaining:
                return GateDecision(
                    False, f"当前餐盘没有食物，拒绝切换到 {label}", rule.auto_return, snapshot
                )

        return GateDecision(
            True,
            f"餐盘状态允许切换（{snapshot.state}）",
            "",
            snapshot,
        )


def describe(snapshot: MealSnapshot | None) -> str:
    if snapshot is None:
        return "state=?"
    return (
        f"state={snapshot.state} plate={snapshot.plate_present} "
        f"food={snapshot.food_remaining}"
    )
