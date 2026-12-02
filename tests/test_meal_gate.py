"""Unit tests for the meal-state gate (pure logic, no network, no torch)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ACT_DIR = Path(__file__).resolve().parents[1] / "examples" / "act_server"
if str(ACT_DIR) not in sys.path:
    sys.path.insert(0, str(ACT_DIR))

from meal_gate import (  # noqa: E402
    DEFAULT_POLICY,
    GateRule,
    MealGate,
    MealSnapshot,
    fetch_meal_state,
    parse_policy,
)


def snapshot(
    plate: bool,
    food: bool,
    *,
    stamp: float = 1000.0,
    since: float = 900.0,
    served_at: float = 1000.0,
) -> MealSnapshot:
    state = "plate_with_food" if (plate and food) else ("plate_empty" if plate else "no_plate")
    return MealSnapshot(state=state, plate_present=plate, food_remaining=food,
                        stamp=stamp, since=since, served_at=served_at)


def gate_for(rule_label: str, snap: MealSnapshot, **kwargs) -> MealGate:
    gate = MealGate(
        policy=f"{rule_label}=require_food+return:return_from_feeding",
        clock=lambda: 1000.0,
        fetcher=lambda url, timeout: snap,
        **kwargs,
    )
    return gate


def test_parse_default_policy():
    rules = parse_policy(DEFAULT_POLICY)
    assert rules["pick_from_home"].require_food is True
    assert rules["pick_from_home"].auto_return == ""
    assert rules["pick_from_feeding"].require_food is True
    assert rules["pick_from_feeding"].auto_return == "return_from_feeding"


def test_parse_policy_rejects_unknown_token():
    with pytest.raises(ValueError):
        parse_policy("pick_from_home=require_food+bogus")


def test_ungated_label_does_not_query_the_service():
    def fail(url, timeout):
        raise AssertionError("must not fetch for ungated labels")

    gate = MealGate(fetcher=fail)
    decision = gate.check("return_from_feeding")
    assert decision.allowed is True


def test_allows_when_plate_has_food():
    gate = gate_for("pick_from_home", snapshot(True, True))
    decision = gate.check("pick_from_home")
    assert decision.allowed is True
    assert decision.snapshot is not None


def test_refuses_empty_plate():
    gate = gate_for("pick_from_home", snapshot(True, False))
    decision = gate.check("pick_from_home")
    assert decision.allowed is False
    assert "没有食物" in decision.reason


def test_refuses_missing_plate():
    gate = gate_for("pick_from_home", snapshot(False, False))
    decision = gate.check("pick_from_home")
    assert decision.allowed is False
    assert "没有餐盘" in decision.reason


def test_refusal_carries_auto_return_label():
    gate = gate_for("pick_from_feeding", snapshot(True, False))
    decision = gate.check("pick_from_feeding")
    assert decision.allowed is False
    assert decision.auto_return == "return_from_feeding"


def test_refuses_when_service_unreachable():
    def boom(url, timeout):
        raise OSError("connection refused")

    gate = MealGate(policy="pick_from_home=require_food", fetcher=boom)
    decision = gate.check("pick_from_home")
    assert decision.allowed is False
    assert "检测服务不可用" in decision.reason


def test_fail_open_allows_when_service_unreachable():
    def boom(url, timeout):
        raise OSError("connection refused")

    gate = MealGate(policy="pick_from_home=require_food", fetcher=boom, fail_open=True)
    assert gate.check("pick_from_home").allowed is True


def test_refuses_stale_state():
    gate = gate_for("pick_from_home", snapshot(True, True, served_at=900.0), max_age_s=3.0)
    decision = gate.check("pick_from_home")
    assert decision.allowed is False
    assert "过期" in decision.reason


def test_served_at_wins_over_producer_clock():
    # stamp 来自调用 /infer 的一方，可能是旧值；只要 served_at 新鲜就不应误判过期
    gate = gate_for("pick_from_home", snapshot(True, True, stamp=1.0, served_at=1000.0))
    assert gate.check("pick_from_home").allowed is True


def test_refuses_unstable_state():
    gate = gate_for("pick_from_home", snapshot(True, True, since=999.5), min_stable_s=2.0)
    decision = gate.check("pick_from_home")
    assert decision.allowed is False
    assert "未稳定" in decision.reason


def test_disabled_gate_allows_everything():
    gate = MealGate(policy="pick_from_home=require_food", enabled=False)
    assert gate.check("pick_from_home").allowed is True


def test_require_plate_only():
    rules = parse_policy("return_from_feeding=require_plate")
    assert rules["return_from_feeding"] == GateRule(require_plate=True)


def test_fetch_meal_state_parses_payload(monkeypatch):
    class FakeResponse:
        def __init__(self, body: bytes):
            self._body = body

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout: FakeResponse(
            b'{"state":"plate_empty","plate_present":true,"food_remaining":false,'
            b'"stamp":12.5,"since":10.0}'
        ),
    )
    snap = fetch_meal_state("http://127.0.0.1:8010/state", 0.5)
    assert snap.state == "plate_empty"
    assert snap.plate_present is True
    assert snap.food_remaining is False
    assert snap.stamp == 12.5
