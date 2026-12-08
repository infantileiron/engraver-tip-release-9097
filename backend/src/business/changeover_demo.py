"""换型评审的确定性演示场景。

数据构成（与 README 的刻刀业务一致）：

- ``training_rows``：``demo.rows()`` 中 14 个 NOV 班次的 378 支已确认试刻，
  作为候选 ExtraTrees 的整批历史训练集。
- ``last_month`` 组（shift_lot=NOV-REVIEW，上月整月复核台账）：
  三类齐全的常规复核样本 + 整月复核中补登的边界样本。候选森林在这批
  “崩边主导报废”等越界组合上明显掉召回，实算整体准确率约 0.8 出头，
  而模型组上月报送的公布值为 0.942（见 model_versions.PUBLISHED_ACCURACY），
  偏差超过 10 个百分点 —— 正是“公布准确率比整月复核高十几个点”的陷阱。
- ``current_shift`` 组（shift_lot=DEC-TRIAL，本班试刻）：
  三类齐全，作为换型的**判断组**。候选在 retire 类召回上比现役工艺规则
  低约 25–30 个百分点，触发“任一类低超过 2pp 即不换”，结论为保留现役。
- ``pending_rows``：``demo.rows()`` 中 RG-P01..RG-P07 七支本班待查刀尖，
  计入“整批历史加本班待查”的 20 秒判断批次。

所有随机数都使用固定种子，场景可重复。
"""

from random import Random

from .demo import MATERIALS, MEASURES, PROTOTYPES, rows as demo_rows
from .model_versions import PUBLISHED_ACCURACY, PUBLISHED_PERIOD, PUBLISHED_SOURCE

NOV_REVIEW_LOT = "NOV-REVIEW"
DEC_TRIAL_LOT = "DEC-TRIAL"


def _row(case_id, lot, label, values, material):
    return {
        "case_id": case_id,
        "cohort": "trial",
        "shift_lot": lot,
        "material": material,
        "disposition": label,
        **dict(zip(MEASURES, values)),
    }


def _clean_variant(rng, case_id, lot, label, index):
    prototype = PROTOTYPES[label]
    material_index = index % len(MATERIALS)
    trial = [
        round(max(0.0, value + rng.gauss(0, 2.6) + (material_index - 1) * 1.6), 2)
        for value in prototype[:4]
    ]
    trial.append(min(4, max(0, prototype[4] + rng.choice((-1, 0, 0, 1)))))
    return _row(case_id, lot, label, trial, MATERIALS[material_index])


def _hard_retire(rng, case_id, lot, index):
    # 崩边主导型报废：崩边越过工艺报废线（>=28），但力增幅 / 圆角像再研，
    # 候选森林被训练集中“报废=四项全高”的簇形带偏，常误判为 regrind。
    values = [
        round(rng.uniform(28, 42), 2),    # radius_um
        round(rng.uniform(29, 38), 2),    # chip_um（规则判报废）
        round(rng.uniform(10, 18), 2),    # force_rise_pct（偏低）
        round(rng.uniform(5, 12), 2),     # runout_um
        rng.choice((2, 3)),               # cycles
    ]
    return _row(case_id, lot, "retire", values, MATERIALS[index % 3])


def _hard_fixture(rng, case_id, lot, index):
    # 端跳主导型复测：端跳越过夹持线（>=16），但力增幅偏低。
    values = [
        round(rng.uniform(16, 30), 2),
        round(rng.uniform(3, 9), 2),
        round(rng.uniform(9, 16), 2),
        round(rng.uniform(20, 32), 2),
        1,
    ]
    return _row(case_id, lot, "fixture_retest", values, MATERIALS[index % 3])


def _hard_regrind(rng, case_id, lot, index):
    # 临界再研：崩边 / 力增幅贴近夹持阈值的再研样本。
    values = [
        round(rng.uniform(28, 40), 2),
        round(rng.uniform(11, 20), 2),
        round(rng.uniform(13, 20), 2),
        round(rng.uniform(6, 14), 2),
        rng.choice((0, 1, 1)),
    ]
    return _row(case_id, lot, "regrind", values, MATERIALS[index % 3])


def _build_group(lot, seed, clean_per_class, hard_retire, hard_fixture, hard_regrind,
                 prefix):
    rng = Random(seed)
    result = []
    sequence = 0
    for label in ("regrind", "fixture_retest", "retire"):
        for index in range(clean_per_class):
            result.append(_clean_variant(rng, f"{prefix}-C-{label[:3].upper()}-{index:02d}",
                                         lot, label, sequence))
            sequence += 1
    for index in range(hard_retire):
        result.append(_hard_retire(rng, f"{prefix}-HR-RET-{index:02d}", lot, index))
    for index in range(hard_fixture):
        result.append(_hard_fixture(rng, f"{prefix}-HR-FIX-{index:02d}", lot, index))
    for index in range(hard_regrind):
        result.append(_hard_regrind(rng, f"{prefix}-HR-REG-{index:02d}", lot, index))
    rng.shuffle(result)
    return result


def november_review_rows():
    """上月整月复核组（对照 / 对账组）。"""
    return _build_group(
        NOV_REVIEW_LOT, seed=20261130,
        clean_per_class=26, hard_retire=24, hard_fixture=8, hard_regrind=8,
        prefix="NOV-RV",
    )


def december_trial_rows():
    """本班试刻组（默认判断组）。"""
    return _build_group(
        DEC_TRIAL_LOT, seed=20261208,
        clean_per_class=24, hard_retire=14, hard_fixture=6, hard_regrind=6,
        prefix="DEC-TR",
    )


def trial_rows():
    """加入导入数据集的全部换型评估标注样本（cohort=trial）。"""
    return november_review_rows() + december_trial_rows()


def seed_inputs():
    """构造 ``evaluate_package`` 所需的完整输入（纯数据 + 公布记录）。"""
    demo = demo_rows()
    training_rows = [row for row in demo if row["cohort"] == "history"]
    pending_rows = [row for row in demo if row["cohort"] == "candidate"]
    return {
        "published": {
            "period": PUBLISHED_PERIOD,
            "accuracy": PUBLISHED_ACCURACY,
            "source": PUBLISHED_SOURCE,
        },
        "training_rows": training_rows,
        "groups": {
            "last_month": {
                "shift_lot": NOV_REVIEW_LOT,
                "title": "上月整月复核",
                "rows": november_review_rows(),
            },
            "current_shift": {
                "shift_lot": DEC_TRIAL_LOT,
                "title": "本班试刻",
                "rows": december_trial_rows(),
            },
        },
        "pending_rows": pending_rows,
    }


def publication_record():
    return {
        "period": PUBLISHED_PERIOD,
        "model_id": "RG-ETREE-CAND-202612",
        "accuracy": PUBLISHED_ACCURACY,
        "source": PUBLISHED_SOURCE,
    }


def inputs_from_dataset_rows(rows, publication=None):
    """从导入的 CSV 行还原换型评估输入（按 shift_lot 区分两个评估组）。"""
    trial = [row for row in rows if row.get("cohort") == "trial"]
    last_month = [row for row in trial if str(row.get("shift_lot", "")).startswith("NOV")]
    current_shift = [row for row in trial if str(row.get("shift_lot", "")).startswith("DEC")]
    training_rows = [row for row in rows if row.get("cohort") == "history"]
    pending_rows = [row for row in rows if row.get("cohort") == "candidate"]
    return {
        "published": publication or publication_record(),
        "training_rows": training_rows,
        "groups": {
            "last_month": {"shift_lot": NOV_REVIEW_LOT, "title": "上月整月复核", "rows": last_month},
            "current_shift": {"shift_lot": DEC_TRIAL_LOT, "title": "本班试刻", "rows": current_shift},
        },
        "pending_rows": pending_rows,
    }
