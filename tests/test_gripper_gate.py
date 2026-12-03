"""Unit tests for the gripper-stage completion gate and transition guard.

Pure logic: no torch, no ROS, no network.  The thresholds mirror the values
measured from ``/workspace/datasets/20261129/lerobot/part``:

    closed empty   0.01764–0.01834
    closed holding 0.01862–0.02233
    open steady    0.02744–0.04606

so the gate uses 0.024 / 0.0265 with a 2.5 mm dead band.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ACT_DIR = Path(__file__).resolve().parents[1] / "examples" / "act_server"
if str(ACT_DIR) not in sys.path:
    sys.path.insert(0, str(ACT_DIR))

from meal_gate import (  # noqa: E402
    DEFAULT_ENTRY_POLICY,
    DEFAULT_FORBIDDEN_TRANSITIONS,
    DEFAULT_GRIPPER_POLICY,
    DEFAULT_POLICY,
    GripperGate,
    MealGate,
    MealSnapshot,
    TransitionGuard,
    parse_completion,
    parse_entry,
    parse_escape,
    parse_forbidden,
)


def meal_gate(plate: bool = True, food: bool = True, now: float = 100.0) -> MealGate:
    state = "plate_with_food" if (plate and food) else ("plate_empty" if plate else "no_plate")
    snapshot = MealSnapshot(
        state=state,
        plate_present=plate,
        food_remaining=food,
        stamp=now,
        since=now - 10.0,
        served_at=now,
    )
    return MealGate(
        policy=DEFAULT_POLICY,
        fetcher=lambda url, timeout: snapshot,
        clock=lambda: now,
        max_age_s=3.0,
    )


def arm_then_close(gate: GripperGate, start: float = 0.0) -> float:
    """Open long enough to arm a pick stage, then close and hold."""
    now = start
    for _ in range(3):                 # 0.06 s open  → armed
        gate.update(0.035, now)
        now += 0.03
    for _ in range(8):                 # 0.24 s closed → completed
        gate.update(0.020, now)
        now += 0.03
    return now


def arm_then_open(gate: GripperGate, start: float = 0.0) -> float:
    """Closed long enough to arm a feed stage, then open and hold."""
    now = start
    for _ in range(3):                 # 0.06 s closed → armed
        gate.update(0.020, now)
        now += 0.03
    for _ in range(8):                 # 0.24 s open → completed
        gate.update(0.032, now)
        now += 0.03
    return now


# ────────────────────────── parsing ──────────────────────────


def test_parse_default_completion():
    completion = parse_completion(DEFAULT_GRIPPER_POLICY)
    assert completion["pick_from_home"] == "closed"
    assert completion["pick_from_feeding"] == "closed"
    assert completion["feed_to_mouth"] == "open"
    assert "return_from_random" not in completion


def test_parse_default_entry():
    entry = parse_entry(DEFAULT_ENTRY_POLICY)
    assert entry["pick_from_home"] == "closed"
    assert entry["pick_from_feeding"] == "open"
    assert entry["feed_to_mouth"] == "closed"


def test_parse_default_forbidden():
    assert parse_forbidden(DEFAULT_FORBIDDEN_TRANSITIONS) == frozenset()


def test_parse_completion_rejects_unknown_terminal():
    with pytest.raises(ValueError):
        parse_completion("pick_from_home=half")


def test_parse_escape():
    assert parse_escape("return_from_random, return_from_pick") == {
        "return_from_random",
        "return_from_pick",
    }


# ────────────────────────── completion ──────────────────────────


def test_pick_home_starting_closed_is_not_complete_without_open():
    # pick_from_home 的起始帧就是闭合；没有武装时不能算完成。
    gate = GripperGate()
    gate.set_stage("pick_from_home", "closed")
    for index in range(20):
        gate.update(0.0178, index * 0.03)
    snapshot = gate.snapshot(0.6)
    assert snapshot.closed_stable is True
    assert snapshot.armed is False
    assert gate.completed("closed", 0.6) is False


def test_pick_home_completes_after_open_then_closed():
    gate = GripperGate()
    gate.set_stage("pick_from_home", "closed")
    now = arm_then_close(gate)
    assert gate.completed("closed", now) is True


def test_pick_arms_with_partial_open_below_open_min():
    # 20261129 pick_from_home ep1 最高只到 0.0263，低于 open_min；
    # 仍应视为“张开过”，否则这一集会永远无法完成。
    gate = GripperGate()
    gate.set_stage("pick_from_home", "closed")
    for index in range(3):
        gate.update(0.0263, index * 0.03)
    for index in range(8):
        gate.update(0.0205, 1.0 + index * 0.03)
    assert gate.snapshot(1.33).armed is True
    assert gate.completed("closed", 1.33) is True


def test_pick_completion_needs_hold_not_instant():
    gate = GripperGate()
    gate.set_stage("pick_from_home", "closed")
    for index in range(3):
        gate.update(0.035, index * 0.03)
    # 刚闭合 60 ms，未达到 150 ms 保持窗口
    gate.update(0.020, 1.0)
    gate.update(0.020, 1.06)
    assert gate.completed("closed", 1.06) is False


def test_feed_completes_on_open():
    gate = GripperGate()
    gate.set_stage("feed_to_mouth", "open")
    now = arm_then_open(gate)
    assert gate.completed("open", now) is True


def test_feed_open_without_prior_closed_is_not_armed():
    gate = GripperGate()
    gate.set_stage("feed_to_mouth", "open")
    for index in range(20):
        gate.update(0.032, index * 0.03)
    assert gate.completed("open", 0.6) is False


def test_stale_gripper_samples_are_not_complete():
    gate = GripperGate(stale_s=0.5)
    gate.set_stage("pick_from_home", "closed")
    now = arm_then_close(gate)
    assert gate.completed("closed", now + 0.6) is False


def test_dead_band_keeps_previous_state():
    gate = GripperGate()
    gate.set_stage("feed_to_mouth", "open")
    gate.update(0.020, 0.0)            # closed
    gate.update(0.020, 0.06)           # arms feed
    gate.update(0.025, 0.10)           # dead band, keeps closed
    assert gate.snapshot(0.10).state == "closed"


# ────────────────────────── transition guard ──────────────────────────


def test_forward_switch_refused_until_pick_completes():
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(), gripper_gate=gripper)
    guard.note_stage("pick_from_home", 0.0)

    # 起始闭合、尚未见 open：拒绝切 feed
    for index in range(10):
        gripper.update(0.0178, index * 0.03)
    decision = guard.can_switch("feed_to_mouth", 0.3)
    assert decision.allowed is False
    assert "未完成" in decision.reason

    now = arm_then_close(gripper, start=1.0)
    decision = guard.can_switch("feed_to_mouth", now)
    assert decision.allowed is True


def test_feed_switch_to_return_requires_open():
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(), gripper_gate=gripper)
    guard.note_stage("feed_to_mouth", 0.0)

    for index in range(10):
        gripper.update(0.020, index * 0.03)
    assert guard.can_switch("return_from_feeding", 0.3).allowed is False

    now = arm_then_open(gripper, start=1.0)
    assert guard.can_switch("return_from_feeding", now).allowed is True


def test_empty_plate_does_not_block_pick_to_feed():
    # 关键语义：pick 完成后盘子可能是空的（最后一口在夹爪里），
    # feed 没有 meal 准入规则，不能被 food_remaining=false 拦下。
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(plate=True, food=False), gripper_gate=gripper)
    guard.note_stage("pick_from_home", 0.0)
    now = arm_then_close(gripper, start=1.0)
    decision = guard.can_switch("feed_to_mouth", now)
    assert decision.allowed is True


def test_pick_admission_refuses_empty_plate():
    guard = TransitionGuard(
        meal_gate=meal_gate(plate=True, food=False),
        gripper_gate=GripperGate(),
    )
    decision = guard.can_switch("pick_from_home", 100.0)
    assert decision.allowed is False
    assert "没有食物" in decision.reason


def test_escape_label_always_allowed_and_resets():
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(plate=False, food=False), gripper_gate=gripper)
    guard.note_stage("pick_from_home", 0.0)
    decision = guard.can_switch("return_from_random", 0.1)
    assert decision.allowed is True
    assert decision.reset is True


def test_return_stage_has_no_completion_requirement():
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(), gripper_gate=gripper)
    guard.note_stage("return_from_feeding", 0.0)
    # return_* 没有 terminal，随时可以再切（目标仍要过准入）
    assert guard.can_switch("pick_from_home", 0.1).allowed is True


def test_timeout_hint_is_reported():
    gripper = GripperGate()
    guard = TransitionGuard(
        meal_gate=meal_gate(), gripper_gate=gripper, timeout_s=1.0
    )
    guard.note_stage("pick_from_home", 0.0)
    for index in range(40):
        gripper.update(0.0178, index * 0.03)
    decision = guard.can_switch("feed_to_mouth", 2.0)
    assert decision.allowed is False
    assert "超时" in decision.reason


# ────────────────────────── entry precondition ──────────────────────────


def test_forbidden_transition_blocks_pick_home_to_pick_feeding():
    # 显式启用 forbidden 时，source->target 规则独立生效。
    gripper = GripperGate()
    guard = TransitionGuard(
        meal_gate=meal_gate(),
        gripper_gate=gripper,
        forbidden=parse_forbidden("pick_from_home->pick_from_feeding"),
    )
    guard.note_stage("pick_from_home", 0.0)
    now = arm_then_close(gripper, start=1.0)
    decision = guard.can_switch("pick_from_feeding", now)
    assert decision.allowed is False
    assert "非法转移" in decision.reason


def test_entry_alone_blocks_pick_home_to_pick_feeding():
    # 默认 forbidden 为空时，入口规则单独阻止这条路径。
    gripper = GripperGate()
    guard = TransitionGuard(
        meal_gate=meal_gate(),
        gripper_gate=gripper,
        forbidden=frozenset(),
    )
    guard.note_stage("pick_from_home", 0.0)
    now = arm_then_close(gripper, start=1.0)
    decision = guard.can_switch("pick_from_feeding", now)
    assert decision.allowed is False
    assert "入口" in decision.reason


def test_entry_blocks_pick_from_feeding_from_return_with_closed_gripper():
    # 入口要求 open；return 后闭合时“继续喂”会被拒绝，需要先张开。
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(), gripper_gate=gripper)
    guard.note_stage("return_from_feeding", 0.0)
    now = arm_then_close(gripper, start=1.0)
    decision = guard.can_switch("pick_from_feeding", now)
    assert decision.allowed is False
    assert "入口" in decision.reason


def test_entry_allows_pick_from_feeding_with_open_gripper():
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(), gripper_gate=gripper)
    guard.note_stage("return_from_feeding", 0.0)
    now = arm_then_open(gripper, start=1.0)
    decision = guard.can_switch("pick_from_feeding", now)
    assert decision.allowed is True


def test_entry_blocks_open_gripper_to_feed():
    gripper = GripperGate()
    guard = TransitionGuard(meal_gate=meal_gate(), gripper_gate=gripper)
    guard.note_stage("return_from_feeding", 0.0)
    now = arm_then_open(gripper, start=1.0)
    decision = guard.can_switch("feed_to_mouth", now)
    assert decision.allowed is False
    assert "入口" in decision.reason

