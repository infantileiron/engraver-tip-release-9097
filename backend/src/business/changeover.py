"""模型换型判断核心：对账、三类召回规则与整批评估。

本模块只包含纯业务计算，不导入数据库 / HTTP / 配置，便于单元测试与
在 worker、API、脚本中复用。

业务规则（2026-12 任务约定）：

1. 上月公布的准确率必须与整月复核的实算准确率对账，绝对偏差不超过
   ``RECONCILE_TOLERANCE_PP`` 个百分点；对不上时公布值不得参与换型判断，
   判断一律以整月复核 / 本班试刻的三类召回为准。
2. 上月整月复核组与本班试刻组都必须齐三类（regrind / fixture_retest /
   retire）。换型只在调用方指定的**一个判断组**上决策，另一组仅作对照；
   结论必须给出判断班次以及候选、现役的三类召回。
3. 候选模型任一类召回比现役低**超过** ``RECALL_MARGIN_PP`` 个百分点
   （严格大于 2pp；恰好低 2.00pp 允许）→ ``keep`` 保留现役；
   否则 ``switch`` 可以换型。
4. 整批历史（训练参考）加本班待查刀尖的一次完整判断必须在
   ``PERFORMANCE_LIMIT_MS``（20 秒）内完成，报告带回耗时。
"""

from collections import Counter
from time import perf_counter
from typing import Iterable

import numpy as np
from sklearn.ensemble import ExtraTreesClassifier
from sklearn.feature_extraction import DictVectorizer

from .measurement import LABELS, config, features, validate
from .model_versions import (
    ACTIVE_MODEL_ID,
    CANDIDATE_MODEL_ID,
)
from .support import MaterialSupport
from .bench import allocate, route

RULE_VERSION = "changeover-rules-v1"

#: 三类固定顺序，用于召回表与结论展示。
CLASS_ORDER = ("regrind", "fixture_retest", "retire")
CLASS_CN = {
    "regrind": "再研",
    "fixture_retest": "重夹持复测",
    "retire": "送报废复核",
}

#: 公布准确率与整月复核允许的最大偏差（百分点）。
RECONCILE_TOLERANCE_PP = 2.0
#: 候选相对现役的单类召回最大允许跌幅（百分点，严格超过才否决）。
RECALL_MARGIN_PP = 2.0
#: 整批历史 + 本班待查判断的耗时上限（毫秒）。
PERFORMANCE_LIMIT_MS = 20_000

#: 两个可选评估组；current_shift 为本班试刻（默认判断班次）。
JUDGE_GROUPS = ("current_shift", "last_month")
GROUP_META = {
    "current_shift": {
        "key": "current_shift",
        "shift_lot": "DEC-TRIAL",
        "title": "本班试刻",
        "role": "judge",
    },
    "last_month": {
        "key": "last_month",
        "shift_lot": "NOV-REVIEW",
        "title": "上月整月复核",
        "role": "control",
    },
}
DEFAULT_JUDGE_GROUP = "current_shift"


class ChangeoverError(ValueError):
    """换型判断输入不满足规则（缺类、数据非法、清单来源混用等）。"""


# ---------------------------------------------------------------------------
# 模型适配
# ---------------------------------------------------------------------------

class ActiveRuleModel:
    """现役工艺阈值规则模型。

    阈值取自车间雕刻刀尖分线工艺约定（与 demo 原型几何一致）：
    崩边 / 切槽力增幅 / 圆角达到报废线判 retire；
    否则端跳或力增幅达到夹持线判 fixture_retest；余者 regrind。
    """

    model_id = ACTIVE_MODEL_ID
    role = "active"
    kind = "craft_threshold_rule"

    @staticmethod
    def classify(row):
        radius = float(row["radius_um"])
        chip = float(row["chip_um"])
        force = float(row["force_rise_pct"])
        runout = float(row["runout_um"])
        if chip >= 28.0 or force >= 30.0 or radius >= 45.0:
            return "retire", 0.96
        if runout >= 16.0 or force >= 18.0:
            return "fixture_retest", 0.92
        return "regrind", 0.88

    def predict(self, rows) -> Iterable[tuple[str, float]]:
        for row in rows:
            yield self.classify(row)


class ForestModel:
    """拟合好的 ExtraTrees 候选模型，接口与 DispositionForest.predict 一致。"""

    role = "candidate"
    kind = "ExtraTreesClassifier"

    def __init__(self, model_id: str, encoder: DictVectorizer, forest: ExtraTreesClassifier):
        self.model_id = model_id
        self.encoder = encoder
        self.forest = forest

    def predict(self, rows) -> Iterable[tuple[str, float]]:
        vectors = self.encoder.transform([features(row) for row in rows])
        for probabilities in self.forest.predict_proba(vectors):
            winner = int(np.argmax(probabilities))
            yield str(self.forest.classes_[winner]), float(probabilities[winner])


def fit_candidate(history_rows, model_id: str = CANDIDATE_MODEL_ID) -> ForestModel:
    """用整批历班已确认试刻拟合候选 ExtraTrees（参数与线上分线器一致）。"""
    labeled = [row for row in history_rows if row.get("disposition") in LABELS]
    if len(labeled) < 8:
        raise ChangeoverError("整批历史参考样本不足，无法拟合候选模型")
    frequency = Counter(row["disposition"] for row in labeled)
    missing = [label for label in CLASS_ORDER if frequency[label] == 0]
    if missing:
        raise ChangeoverError("历史训练样本未齐三类：" + "、".join(CLASS_CN[l] for l in missing))
    encoder = DictVectorizer()
    vectors = encoder.fit_transform([features(row) for row in labeled])
    forest = ExtraTreesClassifier(
        n_estimators=96, min_samples_leaf=3, max_features="sqrt",
        random_state=553, class_weight="balanced", n_jobs=1,
    ).fit(vectors, [row["disposition"] for row in labeled])
    return ForestModel(model_id, encoder, forest)


def default_models(inputs: dict):
    """构造一次评估使用的两个模型：候选现拟合，现役为工艺规则。"""
    candidate = fit_candidate(inputs.get("training_rows") or [])
    active = ActiveRuleModel()
    return {"candidate": candidate, "active": active}


# ---------------------------------------------------------------------------
# 指标与规则
# ---------------------------------------------------------------------------

def validate_group(group_key: str, spec: dict) -> Counter:
    rows = spec.get("rows") or []
    if not rows:
        raise ChangeoverError(f"{GROUP_META[group_key]['title']}没有试刻样本")
    counts = Counter(row.get("disposition") for row in rows)
    missing = [label for label in CLASS_ORDER if counts.get(label, 0) == 0]
    if missing:
        raise ChangeoverError(
            f"{GROUP_META[group_key]['title']}未齐三类，缺少："
            + "、".join(f"{CLASS_CN[label]}({label})" for label in missing)
        )
    illegal = [row.get("case_id") for row in rows if row.get("disposition") not in LABELS]
    if illegal:
        raise ChangeoverError(f"{GROUP_META[group_key]['title']}存在无有效三类标签的样本：{illegal[:5]}")
    return counts


def class_metrics(rows, model) -> dict:
    """返回整体准确率与逐类召回（纯 Python 浮点）。"""
    predictions = list(model.predict(rows))
    totals = {label: 0 for label in CLASS_ORDER}
    correct = {label: 0 for label in CLASS_ORDER}
    total_correct = 0
    for row, (predicted, _confidence) in zip(rows, predictions):
        true_label = row["disposition"]
        totals[true_label] += 1
        if predicted == true_label:
            correct[true_label] += 1
            total_correct += 1
    recalls = {
        label: round(correct[label] / totals[label], 6) if totals[label] else None
        for label in CLASS_ORDER
    }
    return {
        "accuracy": round(total_correct / len(rows), 6),
        "recalls": recalls,
        "support": {label: totals[label] for label in CLASS_ORDER},
        "correct": {label: correct[label] for label in CLASS_ORDER},
    }


def reconcile_accuracy(published_accuracy: float, reviewed_accuracy: float,
                       tolerance_pp: float = RECONCILE_TOLERANCE_PP) -> dict:
    """公布准确率 vs 整月复核准确率对账，偏差单位为百分点。"""
    published = float(published_accuracy)
    reviewed = float(reviewed_accuracy)
    deviation_pp = abs(published - reviewed) * 100.0
    return {
        "published_accuracy": round(published, 6),
        "reviewed_accuracy": round(reviewed, 6),
        "deviation_pp": round(deviation_pp, 3),
        "tolerance_pp": tolerance_pp,
        "reconciled": bool(deviation_pp <= tolerance_pp + 1e-9),
    }


def apply_recall_rule(candidate_recalls: dict, active_recalls: dict,
                      margin_pp: float = RECALL_MARGIN_PP) -> dict:
    """按“任一类候选比现役低超过 2pp 即不换”给出结论与逐类差值。"""
    margins_pp = {}
    blockers = []
    for label in CLASS_ORDER:
        candidate_recall = float(candidate_recalls[label])
        active_recall = float(active_recalls[label])
        # 正值表示候选更好；负值表示候选落后。
        margin_pp_value = (candidate_recall - active_recall) * 100.0
        drop_pp = (active_recall - candidate_recall) * 100.0
        margins_pp[label] = round(margin_pp_value, 3)
        if drop_pp > margin_pp + 1e-9:  # 严格“超过”；恰好 2.00pp 放行
            blockers.append({
                "class": label,
                "class_cn": CLASS_CN[label],
                "candidate_recall": round(candidate_recall, 6),
                "active_recall": round(active_recall, 6),
                "drop_pp": round(drop_pp, 3),
                "limit_pp": margin_pp,
            })
    if blockers:
        detail = "、".join(f"{b['class_cn']}低 {b['drop_pp']:.1f}pp" for b in blockers)
        decision = "keep"
        reason = f"候选三类召回中有 {len(blockers)} 类比现役低超过 {margin_pp:g}pp（{detail}），按规则保留现役"
    else:
        decision = "switch"
        reason = f"候选三类召回均未比现役低超过 {margin_pp:g}pp，可以换型"
    return {
        "decision": decision,
        "decision_cn": "不换（保留现役）" if decision == "keep" else "可以换型",
        "reason": reason,
        "blockers": blockers,
        "margins_pp": margins_pp,
        "margin_pp": margin_pp,
    }


def ensure_uniform_model(items: list[dict]) -> str:
    """签发清单的来源一致性守卫：整张清单只能来自同一个模型版本。"""
    roles = {item.get("model_role") for item in items if item.get("model_role")}
    if len(roles) > 1:
        raise ChangeoverError("签发清单混用了候选与现役模型的分线结果，禁止一半候选一半现役")
    if not roles:
        raise ChangeoverError("签发清单缺少模型来源标记")
    return next(iter(roles))


# ---------------------------------------------------------------------------
# 整批评估
# ---------------------------------------------------------------------------

def _score_pending(pending_rows, models) -> dict:
    result = {"n": len(pending_rows), "candidate": [], "active": []}
    for role in ("candidate", "active"):
        model = models[role]
        for row, (label, confidence) in zip(pending_rows, model.predict(pending_rows)):
            result[role].append({
                "case_id": row["case_id"],
                "shift_lot": row.get("shift_lot"),
                "material": row["material"],
                "label": label,
                "confidence": round(confidence, 5),
                "model_id": model.model_id,
            })
    return result


def evaluate_with_models(inputs: dict, judge_group: str = DEFAULT_JUDGE_GROUP, *,
                          candidate_model=None, active_model=None):
    """执行完整换型判断，返回 (report, models)。models 可供签发清单复用。"""
    started = perf_counter()
    if judge_group not in JUDGE_GROUPS:
        raise ChangeoverError(f"未知判断组：{judge_group}")
    groups = inputs.get("groups") or {}
    for key in JUDGE_GROUPS:
        if key not in groups:
            raise ChangeoverError(f"评估缺少 {GROUP_META[key]['title']} 组")
        validate_group(key, groups[key])

    models = {
        "candidate": candidate_model or fit_candidate(inputs.get("training_rows") or []),
        "active": active_model or ActiveRuleModel(),
    }

    group_reports = {}
    for key in JUDGE_GROUPS:
        spec = groups[key]
        candidate_metrics = class_metrics(spec["rows"], models["candidate"])
        active_metrics = class_metrics(spec["rows"], models["active"])
        meta = GROUP_META[key]
        group_reports[key] = {
            "group": key,
            "shift_lot": spec.get("shift_lot") or meta["shift_lot"],
            "title": spec.get("title") or meta["title"],
            "role": meta["role"],
            "n": len(spec["rows"]),
            "class_counts": {
                label: sum(1 for row in spec["rows"] if row["disposition"] == label)
                for label in CLASS_ORDER
            },
            "candidate": {
                "model_id": models["candidate"].model_id,
                "model_role": "candidate",
                "kind": models["candidate"].kind,
                **candidate_metrics,
            },
            "active": {
                "model_id": models["active"].model_id,
                "model_role": "active",
                "kind": models["active"].kind,
                **active_metrics,
            },
        }

    judge_key = judge_group
    control_key = "last_month" if judge_group == "current_shift" else "current_shift"
    judge_group_report = group_reports[judge_key]
    rule = apply_recall_rule(
        judge_group_report["candidate"]["recalls"],
        judge_group_report["active"]["recalls"],
    )

    publication = inputs.get("published") or {}
    # 对账口径：上月公布值 vs 候选在上月整月复核组全量标注样本上的实算准确率。
    last_month_report = group_reports["last_month"]
    reconciliation = reconcile_accuracy(
        publication.get("accuracy", 0.0),
        last_month_report["candidate"]["accuracy"],
    )
    reconciliation.update({
        "period": publication.get("period", "2026-11"),
        "source": publication.get("source"),
        "review_basis": "候选模型在上月整月复核组全部已确认三类样本上的实算准确率",
        "published_used_for_decision": False,
        "gate": "reconciled" if reconciliation["reconciled"] else "mismatch_rejected",
        "note": ("公布值与整月复核偏差在 2pp 内，可对照参考；换型仍以判断组三类召回为准"
                 if reconciliation["reconciled"]
                 else "公布值与整月复核偏差超过 2pp，该公布准确率不得用于换型，改以复核实算召回判断"),
    })

    pending_rows = inputs.get("pending_rows") or []
    pending = _score_pending(pending_rows, models)
    elapsed_ms = round((perf_counter() - started) * 1000.0, 1)

    report = {
        "rule_version": RULE_VERSION,
        "judge_group": judge_key,
        "judge_shift": judge_group_report["shift_lot"],
        "judge_title": judge_group_report["title"],
        "control_group": control_key,
        "control_shift": group_reports[control_key]["shift_lot"],
        "control_title": group_reports[control_key]["title"],
        "tolerance_pp": RECONCILE_TOLERANCE_PP,
        "recall_margin_pp": RECALL_MARGIN_PP,
        "reconciliation": reconciliation,
        "groups": group_reports,
        "judge": {
            "judge_group": judge_key,
            "judge_shift": judge_group_report["shift_lot"],
            "judge_title": judge_group_report["title"],
            "candidate_model_id": models["candidate"].model_id,
            "active_model_id": models["active"].model_id,
            "candidate_recalls": judge_group_report["candidate"]["recalls"],
            "active_recalls": judge_group_report["active"]["recalls"],
            **rule,
        },
        "pending": pending,
        "history_batch": {
            "training_rows": len(inputs.get("training_rows") or []),
            "trial_rows": sum(group_reports[key]["n"] for key in JUDGE_GROUPS),
            "pending_rows": len(pending_rows),
        },
        "performance": {
            "elapsed_ms": elapsed_ms,
            "limit_ms": PERFORMANCE_LIMIT_MS,
            "within_limit": elapsed_ms <= PERFORMANCE_LIMIT_MS,
        },
    }
    return report, models


def evaluate_package(inputs: dict, judge_group: str = DEFAULT_JUDGE_GROUP, **kwargs) -> dict:
    report, _models = evaluate_with_models(inputs, judge_group, **kwargs)
    return report


def build_signed_items(*, pending_rows: list[dict], training_rows: list[dict],
                       options: dict, role: str, models: dict):
    """用指定模型对本班待查刀尖走同一条分线 + 排班管线，产出全同源清单。"""
    confidence, bench_minutes = config(options or {})
    validate(list(pending_rows) + list(training_rows))
    pending = sorted(pending_rows, key=lambda row: row["case_id"])
    if not pending:
        raise ChangeoverError("本班至少需要一支待分线刀尖")
    if role not in models:
        raise ChangeoverError(f"未知清单模型来源：{role}")
    model = models[role]
    support = MaterialSupport(training_rows)
    items = [
        route(row, label, probability, support.issue(row), confidence)
        for row, (label, probability) in zip(pending, model.predict(pending))
    ]
    allocate(items, bench_minutes)
    for item in items:
        item["model_role"] = role
        item["model_id"] = model.model_id
    ensure_uniform_model(items)
    return items
