"""换型判断规则的纯业务测试：对账阈值、召回边界、种子场景与性能。"""

import json
import time

import pytest

from src.business.changeover import (
    CLASS_ORDER,
    PERFORMANCE_LIMIT_MS,
    ActiveRuleModel,
    ChangeoverError,
    apply_recall_rule,
    build_signed_items,
    ensure_uniform_model,
    evaluate_package,
    reconcile_accuracy,
)
from src.business.changeover_demo import seed_inputs


# ---------------------------------------------------------------------------
# 公布准确率对账：偏差 ≤ 2pp
# ---------------------------------------------------------------------------

def test_reconcile_accepts_exact_two_points():
    result = reconcile_accuracy(0.90, 0.92)
    assert result["deviation_pp"] == pytest.approx(2.0, abs=1e-9)
    assert result["reconciled"] is True


def test_reconcile_rejects_over_two_points():
    result = reconcile_accuracy(0.90, 0.9205)
    assert result["deviation_pp"] == pytest.approx(2.05, abs=1e-6)
    assert result["reconciled"] is False


def test_reconcile_is_symmetric_and_uses_absolute_gap():
    high = reconcile_accuracy(0.95, 0.93)
    low = reconcile_accuracy(0.93, 0.95)
    assert high["deviation_pp"] == low["deviation_pp"] == pytest.approx(2.0)
    assert high["reconciled"] is True


def test_seed_publication_gap_is_the_story_over_ten_points():
    report = evaluate_package(seed_inputs())
    recon = report["reconciliation"]
    assert recon["reconciled"] is False
    assert recon["deviation_pp"] > 10.0  # 公布值比整月复核高十几个点
    assert recon["gate"] == "mismatch_rejected"
    assert recon["published_used_for_decision"] is False


# ---------------------------------------------------------------------------
# 三类召回规则：任一类低超过 2pp 才否决；恰好 2pp 放行
# ---------------------------------------------------------------------------

def _recalls(**overrides):
    base = {label: 0.90 for label in CLASS_ORDER}
    base.update(overrides)
    return base


def test_rule_allows_when_gap_exactly_two_points():
    verdict = apply_recall_rule(
        _recalls(), _recalls(regrind=0.92, fixture_retest=0.92, retire=0.92)
    )
    assert verdict["decision"] == "switch"
    assert verdict["blockers"] == []


def test_rule_blocks_when_any_class_drops_over_two_points():
    verdict = apply_recall_rule(
        _recalls(retire=0.88),
        _recalls(),  # 现役三类均 0.90，retire 落后 2.0pp（边界，放行）
    )
    assert verdict["decision"] == "switch"

    verdict = apply_recall_rule(
        _recalls(retire=0.879),  # 落后 2.1pp
        _recalls(),
    )
    assert verdict["decision"] == "keep"
    assert len(verdict["blockers"]) == 1
    assert verdict["blockers"][0]["class"] == "retire"
    assert verdict["blockers"][0]["drop_pp"] > 2.0


def test_rule_blocks_multiple_classes_and_reports_each():
    verdict = apply_recall_rule(
        _recalls(regrind=0.80, fixture_retest=0.85, retire=0.70),
        _recalls(),
    )
    assert verdict["decision"] == "keep"
    assert {b["class"] for b in verdict["blockers"]} == {
        "regrind", "fixture_retest", "retire"
    }


def test_rule_switches_when_candidate_is_better_or_equal_everywhere():
    verdict = apply_recall_rule(
        _recalls(regrind=0.95, fixture_retest=0.91, retire=0.90),
        _recalls(),
    )
    assert verdict["decision"] == "switch"
    assert verdict["blockers"] == []


# ---------------------------------------------------------------------------
# 种子场景端到端：两组齐三类、只按一组判断、结论字段完整、20 秒上限
# ---------------------------------------------------------------------------

def test_seed_scenario_judges_current_shift_and_keeps_active():
    started = time.perf_counter()
    report = evaluate_package(seed_inputs(), "current_shift")
    wall_ms = (time.perf_counter() - started) * 1000

    assert wall_ms < PERFORMANCE_LIMIT_MS
    assert report["performance"]["elapsed_ms"] <= PERFORMANCE_LIMIT_MS
    assert report["performance"]["within_limit"] is True

    # 判断班次与对照组明确
    assert report["judge_group"] == "current_shift"
    assert report["judge_shift"] == "DEC-TRIAL"
    assert report["judge_title"] == "本班试刻"
    assert report["control_group"] == "last_month"
    assert report["control_shift"] == "NOV-REVIEW"

    # 两组都齐三类
    for key in ("current_shift", "last_month"):
        group = report["groups"][key]
        assert all(group["class_counts"][label] > 0 for label in CLASS_ORDER)
        assert set(group["candidate"]["recalls"]) == set(CLASS_ORDER)
        assert set(group["active"]["recalls"]) == set(CLASS_ORDER)

    judge = report["judge"]
    assert judge["decision"] == "keep"
    assert judge["candidate_recalls"] == report["groups"]["current_shift"]["candidate"]["recalls"]
    assert judge["active_recalls"] == report["groups"]["current_shift"]["active"]["recalls"]
    # 报废类候选显著落后于现役（场景主线）
    drop = judge["active_recalls"]["retire"] - judge["candidate_recalls"]["retire"]
    assert drop * 100 > 10.0
    assert any(b["class"] == "retire" for b in judge["blockers"])

    # 整批历史 + 本班待查都计入批次
    assert report["history_batch"]["training_rows"] == 378
    assert report["history_batch"]["pending_rows"] == 7
    assert len(report["pending"]["candidate"]) == 7
    assert len(report["pending"]["active"]) == 7

    # 报告可严格 JSON 序列化（无 NaN / numpy 标量泄漏）
    json.dumps(report, allow_nan=False)


def test_seed_scenario_can_judge_last_month_as_alternative_group():
    report = evaluate_package(seed_inputs(), "last_month")
    assert report["judge_group"] == "last_month"
    assert report["judge_shift"] == "NOV-REVIEW"
    assert report["control_shift"] == "DEC-TRIAL"
    assert report["judge"]["decision"] == "keep"


def test_missing_class_in_judge_group_fails_closed():
    inputs = seed_inputs()
    inputs["groups"]["current_shift"]["rows"] = [
        row for row in inputs["groups"]["current_shift"]["rows"]
        if row["disposition"] != "retire"
    ]
    with pytest.raises(ChangeoverError, match="未齐三类"):
        evaluate_package(inputs, "current_shift")


def test_empty_group_rejected():
    inputs = seed_inputs()
    inputs["groups"]["current_shift"]["rows"] = []
    with pytest.raises(ChangeoverError):
        evaluate_package(inputs)


# ---------------------------------------------------------------------------
# 清单来源一致性守卫
# ---------------------------------------------------------------------------

def test_uniform_model_guard_accepts_single_source():
    items = [{"case_id": "A", "model_role": "active"},
             {"case_id": "B", "model_role": "active"}]
    assert ensure_uniform_model(items) == "active"


def test_uniform_model_guard_rejects_half_candidate_half_active():
    items = [{"case_id": "A", "model_role": "candidate"},
             {"case_id": "B", "model_role": "active"}]
    with pytest.raises(ChangeoverError, match="混用"):
        ensure_uniform_model(items)


def test_uniform_model_guard_requires_provenance():
    with pytest.raises(ChangeoverError):
        ensure_uniform_model([{"case_id": "A"}])


# ---------------------------------------------------------------------------
# 现役规则模型与同源清单构建
# ---------------------------------------------------------------------------

def test_active_rule_classifies_benchmark_cases():
    cases = [
        ({"radius_um": 35, "chip_um": 8, "force_rise_pct": 14, "runout_um": 7, "cycles": 0},
         "regrind"),
        ({"radius_um": 23, "chip_um": 5, "force_rise_pct": 26, "runout_um": 27, "cycles": 1},
         "fixture_retest"),
        ({"radius_um": 53, "chip_um": 37, "force_rise_pct": 41, "runout_um": 10, "cycles": 3},
         "retire"),
    ]
    for row, expected in cases:
        label, _confidence = ActiveRuleModel.classify(row)
        assert label == expected


def test_build_signed_items_with_active_model_is_uniform_and_routed():
    inputs = seed_inputs()
    from src.business.changeover import evaluate_with_models
    _report, models = evaluate_with_models(inputs, "current_shift")
    items = build_signed_items(
        pending_rows=inputs["pending_rows"], training_rows=inputs["training_rows"],
        options={}, role="active", models=models,
    )
    assert len(items) == 7
    assert {item["case_id"] for item in items} == {f"RG-P0{i}" for i in range(1, 8)}
    assert all(item["model_role"] == "active" for item in items)
    assert all(item["model_id"] == ActiveRuleModel.model_id for item in items)
    actions = {item["case_id"]: item["action"] for item in items}
    assert actions["RG-P03"] == "重夹持复测"
    assert actions["RG-P04"] == "送报废复核"
    # 未知材料与参考跨度外样本仍走复验 / 标样，不由模型硬分
    assert actions["RG-P05"] == "补台架标样"
    assert actions["RG-P07"] == "补台架标样"
    # 11 分钟预算下 RG-P01(5 分钟) 本班再研，RG-P02(7 分钟) 顺延
    assert actions["RG-P01"] == "本班再研"
    assert actions["RG-P02"] == "顺延再研"
    json.dumps(items, allow_nan=False)


def test_build_signed_items_with_candidate_model_is_uniform():
    inputs = seed_inputs()
    from src.business.changeover import evaluate_with_models
    _report, models = evaluate_with_models(inputs, "current_shift")
    items = build_signed_items(
        pending_rows=inputs["pending_rows"], training_rows=inputs["training_rows"],
        options={"confidence_min": 0.58, "bench_minutes": 11},
        role="candidate", models=models,
    )
    assert len(items) == 7
    assert all(item["model_role"] == "candidate" for item in items)
    assert all(item["model_id"] == models["candidate"].model_id for item in items)
    ensure_uniform_model(items)
