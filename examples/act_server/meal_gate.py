"""Stage gating for the keyboard-switchable ACT server.

Several independent layers share one verdict (:class:`TransitionGuard`):

1. **Task admission** — ``MealGate`` asks the vision service (``GET /state``)
   whether the plate is present and still has food.  Only ``pick_*`` labels are
   gated; ``feed_to_mouth`` is deliberately not, because after a successful pick
   the plate may be empty while the food is already in the gripper.
2. **Stage completion** — ``GripperGate`` turns ``request_chunk.qpos[6]``
   (gripper width in metres) into stable closed/open flags.  A forward switch
   is refused until the current stage reaches its terminal state
   (``pick_*`` closed, ``feed_to_mouth`` open).
3. **Entry precondition** — a target stage may require the gripper to be open
   or closed when entering (``feed_to_mouth`` requires closed/holding).  Pick
   stages deliberately have no entry check: returns leave the gripper closed
   and the pick policy opens it itself.
4. **Forbidden transitions** — explicit ``source->target`` pairs such as
   ``pick_from_home->pick_from_feeding`` are refused even if the gripper state
   would otherwise allow them.
5. **Escape / reset** — ``return_from_random`` may be entered at any time; it
   bypasses all layers and resets the gripper gate and stage timer.

Why HTTP for meal state and qpos for the gripper: this server runs in the GPU
container, which has no ROS2/rclpy.  The detection service exposes its stable
state over HTTP (``GET /state``), and the ACT request already carries the same
qpos used for training.  The gate is side-effect free: it only returns a
decision; executing the switch (including the automatic return) is the
caller's job, so the behaviour is easy to test.
"""

from __future__ import annotations

import json
import math
import time
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

DEFAULT_URL = "http://127.0.0.1:8010/state"

# label=token+token;...   tokens: require_food / require_plate / return:<label>
DEFAULT_POLICY = (
    "pick_from_home=require_food;"
    "pick_from_feeding=require_food+return:return_from_feeding"
)

# 阶段完成条件：当前阶段达到该夹爪状态后，才允许切到下一阶段。
# label=closed|open;...   没有列出的阶段（如 return_*）视为已完成。
DEFAULT_GRIPPER_POLICY = (
    "pick_from_home=closed;"
    "pick_from_feeding=closed;"
    "feed_to_mouth=open"
)

# 入口条件：进入该阶段前夹爪应处于什么状态。
# pick_from_home 从 return 后的闭合状态进入；pick_from_feeding 要求先张开
# （通常来自 feed_to_mouth 完成，或操作员先张开夹爪“继续喂”）；feed 要求持物闭合。
DEFAULT_ENTRY_POLICY = (
    "pick_from_home=closed;"
    "pick_from_feeding=open;"
    "feed_to_mouth=closed"
)

# 非法转移：source->target。逃生阶段不受限制。
# 暂时默认关闭，用于单独验证入口规则；需要时用 --forbid_transitions 启用，
# 例如 "pick_from_home->pick_from_feeding"。
DEFAULT_FORBIDDEN_TRANSITIONS = ""

# 逃生阶段：不受任务准入/阶段完成/入口条件限制，随时可切并复位。
DEFAULT_ESCAPE_LABELS = "return_from_random"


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


# ────────────────────────── 第二层：阶段完成（夹爪） ──────────────────────────


@dataclass(frozen=True)
class GripperSnapshot:
    """One sampled gripper state plus its derived completion flags."""

    width: float
    state: str                 # closed / open / moving / unknown
    stable: bool
    closed_stable: bool
    open_stable: bool
    armed: bool
    seq: int
    served_at: float
    age_s: float


@dataclass(frozen=True)
class TransitionDecision:
    """The single verdict returned by :class:`TransitionGuard`."""

    allowed: bool
    reason: str = ""
    reset: bool = False
    auto_return: str = ""
    meal: MealSnapshot | None = None
    gripper: GripperSnapshot | None = None


def parse_completion(spec: str) -> dict[str, str]:
    """Parse ``pick_from_home=closed;feed_to_mouth=open``."""
    completion: dict[str, str] = {}
    for chunk in spec.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise ValueError(f"completion entry must be label=closed|open, got {chunk!r}")
        label, term = chunk.split("=", 1)
        term = term.strip().lower()
        if term not in ("closed", "open", ""):
            raise ValueError(f"unknown completion terminal {term!r} for {label!r}")
        completion[label.strip()] = term
    return completion


def parse_escape(spec: str) -> frozenset[str]:
    """Parse a comma-separated list of labels that may be entered at any time."""
    return frozenset(item.strip() for item in spec.split(",") if item.strip())


def parse_entry(spec: str) -> dict[str, str]:
    """Parse ``feed_to_mouth=closed`` entry requirements."""
    return parse_completion(spec)


def parse_forbidden(spec: str) -> frozenset[tuple[str, str]]:
    """Parse ``source->target[,source->target...]`` forbidden transitions."""
    forbidden: set[tuple[str, str]] = set()
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        if "->" not in item:
            raise ValueError(f"forbidden transition must be source->target, got {item!r}")
        source, target = item.split("->", 1)
        source, target = source.strip(), target.strip()
        if not source or not target:
            raise ValueError(f"forbidden transition must be source->target, got {item!r}")
        forbidden.add((source, target))
    return frozenset(forbidden)


def describe_gripper(snapshot: GripperSnapshot | None) -> str:
    if snapshot is None:
        return "gripper=?"
    return (
        f"width={snapshot.width:.4f}m state={snapshot.state} "
        f"closed_stable={snapshot.closed_stable} open_stable={snapshot.open_stable} "
        f"armed={snapshot.armed} age={snapshot.age_s:.2f}s"
    )


@dataclass
class GripperGate:
    """Turn a stream of gripper widths into stable open/closed completion flags.

    Thresholds are in metres (``joint_6`` of the Piper/AGX gripper):
    closed ≈ 0.0178–0.0223, open ≈ 0.0274–0.0461.  The 0.024/0.0265 pair leaves
    a 2.5 mm dead band so measurement noise cannot flip the state.

    Windows are time-based, not frame-based, because ``/feedback/joint_states``
    may run at 100–200 Hz while the recorded dataset was 30 fps.
    """

    closed_max: float = 0.024
    open_min: float = 0.0265
    # 武装阈值故意比 open_min 更宽：某些 pick episode 只开到 0.0263，
    # 但足以证明“先张开过、再闭合”的顺序；完成仍要求真正的 open/closed。
    arm_open_min: float = 0.025
    arm_closed_max: float = 0.024
    hold_s: float = 0.15
    arm_s: float = 0.05
    stable_window_s: float = 0.10
    stable_delta: float = 0.0006
    stale_s: float = 0.5
    enabled: bool = True

    _state: str = field(default="unknown", init=False)
    _terminal: str = field(default="", init=False)
    _width: float = field(default=float("nan"), init=False)
    _last_update: float | None = field(default=None, init=False)
    _dir_since: dict[str, float | None] = field(
        default_factory=lambda: {"closed": None, "open": None}, init=False
    )
    _history: deque[tuple[float, float]] = field(default_factory=deque, init=False)
    _armed: bool = field(default=False, init=False)
    _opposite_since: float | None = field(default=None, init=False)
    _seq: int = field(default=0, init=False)

    def reset(self) -> None:
        self._state = "unknown"
        self._terminal = ""
        self._width = float("nan")
        self._last_update = None
        self._dir_since = {"closed": None, "open": None}
        self._history.clear()
        self._armed = False
        self._opposite_since = None

    def set_stage(self, label: str, terminal: str) -> None:
        """Arm a new stage; completion flags are invalid until new samples arrive."""
        self._terminal = terminal if self.enabled else ""
        self._state = "unknown"
        self._width = float("nan")
        self._last_update = None
        self._dir_since = {"closed": None, "open": None}
        self._history.clear()
        self._armed = False
        self._opposite_since = None

    def update(self, width: float, now: float) -> None:
        if not self.enabled:
            return
        value = float(width)
        if not math.isfinite(value):
            return

        self._width = value
        self._last_update = float(now)
        self._seq += 1
        self._history.append((self._last_update, value))
        cutoff = self._last_update - self.stable_window_s
        while self._history and self._history[0][0] < cutoff:
            self._history.popleft()

        # 双阈值迟滞：进入 closed/open 要用各自阈值，落在死区保持上一次方向。
        if value <= self.closed_max:
            new_state = "closed"
        elif value >= self.open_min:
            new_state = "open"
        else:
            new_state = self._state if self._state in ("closed", "open") else "moving"

        if new_state != self._state:
            self._state = new_state
            if new_state in self._dir_since:
                self._dir_since[new_state] = self._last_update
        elif new_state in self._dir_since and self._dir_since[new_state] is None:
            self._dir_since[new_state] = self._last_update

        # 武装：pick_* 必须先见过“离开闭合区”，feed 必须先见过“进入闭合区”，
        # 否则 pick_from_home 第 0 帧就闭合会被误判为“已完成”。
        # 注意这里用 arm_open_min / arm_closed_max，而不是 open_min / closed_max：
        # 只要求顺序成立，不要求夹爪完全张开。
        if self._terminal == "closed" and not self._armed:
            opposite_seen = value >= self.arm_open_min
        elif self._terminal == "open" and not self._armed:
            opposite_seen = value <= self.arm_closed_max
        else:
            opposite_seen = False
        if opposite_seen:
            if self._opposite_since is None:
                self._opposite_since = self._last_update
            if self._last_update - self._opposite_since >= self.arm_s:
                self._armed = True
        elif not self._armed:
            self._opposite_since = None

    def _direction_stable(self, direction: str, now: float) -> bool:
        since = self._dir_since.get(direction)
        if since is None or now - since < self.hold_s:
            return False
        if not self._history:
            return False
        values = [value for _, value in self._history]
        return (max(values) - min(values)) <= self.stable_delta

    def snapshot(self, now: float) -> GripperSnapshot:
        age = float("inf") if self._last_update is None else max(0.0, now - self._last_update)
        fresh = self.enabled and age <= self.stale_s
        state = self._state if fresh else "unknown"
        closed_stable = (
            fresh and state == "closed" and self._direction_stable("closed", now)
        )
        open_stable = fresh and state == "open" and self._direction_stable("open", now)
        return GripperSnapshot(
            width=self._width,
            state=state,
            stable=closed_stable or open_stable,
            closed_stable=closed_stable,
            open_stable=open_stable,
            armed=self._armed if fresh else False,
            seq=self._seq,
            served_at=self._last_update or 0.0,
            age_s=age,
        )

    def completed(self, terminal: str, now: float) -> bool:
        """Whether the current stage's terminal gripper state has been reached."""
        if not terminal or not self.enabled:
            return True
        snapshot = self.snapshot(now)
        if snapshot.age_s > self.stale_s:
            return False
        if terminal == "closed":
            return snapshot.armed and snapshot.closed_stable
        if terminal == "open":
            return snapshot.armed and snapshot.open_stable
        return True


# ────────────────────────── 第三层：逃生/复位 + 统一裁决 ──────────────────────────


@dataclass
class TransitionGuard:
    """Single decision point for task admission, stage completion and escape.

    Order matters:

    1. ``target`` in ``escapes``  → always allowed, reset=True;
    2. ``current -> target`` forbidden → refuse (illegal transition);
    3. current stage not complete → refuse (forward switching is invalid);
    4. target entry precondition  → refuse when the gripper is in the wrong state;
    5. target admission (meal)    → refuse (or auto-return) when empty/missing;
    6. otherwise                  → allow.

    ``feed_to_mouth`` deliberately has no meal admission: after a successful
    pick the plate may legitimately be empty while the food is in the gripper.
    """

    meal_gate: MealGate
    gripper_gate: GripperGate
    completion: dict[str, str] = field(
        default_factory=lambda: parse_completion(DEFAULT_GRIPPER_POLICY)
    )
    entry: dict[str, str] = field(
        default_factory=lambda: parse_entry(DEFAULT_ENTRY_POLICY)
    )
    forbidden: frozenset[tuple[str, str]] = field(
        default_factory=lambda: parse_forbidden(DEFAULT_FORBIDDEN_TRANSITIONS)
    )
    escapes: frozenset[str] = field(
        default_factory=lambda: parse_escape(DEFAULT_ESCAPE_LABELS)
    )
    timeout_s: float = 8.0
    current: str | None = None
    since: float = 0.0

    def note_stage(self, label: str, now: float) -> None:
        self.current = label
        self.since = float(now)
        self.gripper_gate.set_stage(label, self.completion.get(label, ""))

    def reset(self) -> None:
        self.current = None
        self.since = 0.0
        self.gripper_gate.reset()

    def can_switch(self, target: str, now: float) -> TransitionDecision:
        gripper = self.gripper_gate.snapshot(now)

        # 1. 逃生/复位：不看准入、不看完成。
        if target in self.escapes:
            return TransitionDecision(
                True, f"{target} 是逃生阶段：随时允许并复位", True, "", None, gripper
            )

        # 2. 非法转移：例如从 pick_from_home 的闭合完成态直接进 pick_from_feeding。
        if self.current is not None and (self.current, target) in self.forbidden:
            return TransitionDecision(
                False,
                f"禁止从 {self.current} 直接切换到 {target}（非法转移）",
                False,
                "",
                None,
                gripper,
            )

        # 3. 当前阶段是否完成。
        if self.current is not None:
            terminal = self.completion.get(self.current, "")
            if terminal and not self.gripper_gate.completed(terminal, now):
                timed_out = (now - self.since) > self.timeout_s
                reason = (
                    f"当前阶段 {self.current} 未完成（需要夹爪 {terminal} 稳定；"
                    f"{describe_gripper(gripper)}）"
                )
                if timed_out:
                    reason += f"；已超过 {self.timeout_s:.1f}s（超时），可切逃生阶段"
                return TransitionDecision(False, reason, False, "", None, gripper)

        # 4. 入口前置条件：目标阶段要求夹爪处于 open/closed 时才允许进入。
        # 没有新鲜 qpos 时无法验证，放行并由阶段完成层继续保护（启动阶段也走这里）。
        required = self.entry.get(target, "")
        if required and self.gripper_gate.enabled and gripper.age_s <= self.gripper_gate.stale_s:
            stable = gripper.open_stable if required == "open" else gripper.closed_stable
            if not stable:
                return TransitionDecision(
                    False,
                    f"{target} 入口要求夹爪 {required} 稳定（{describe_gripper(gripper)}）",
                    False,
                    "",
                    None,
                    gripper,
                )

        # 1. 目标准入（只有 pick_* 配了 require_food；feed 不配）。
        meal = self.meal_gate.check(target)
        if not meal.allowed:
            return TransitionDecision(
                False, meal.reason, False, meal.auto_return, meal.snapshot, gripper
            )
        return TransitionDecision(True, meal.reason, False, "", meal.snapshot, gripper)
