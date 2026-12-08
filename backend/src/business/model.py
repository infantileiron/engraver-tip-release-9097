from .bench import allocate, route
from .forestry import DispositionForest
from .measurement import config, validate
from .model_versions import CANDIDATE_MODEL_ID
from .support import MaterialSupport


def calculate(rows, options):
    confidence, bench_minutes = config(options)
    validate(rows)
    history = sorted((row for row in rows if row["cohort"] == "history"), key=lambda row: row["case_id"])
    candidates = sorted((row for row in rows if row["cohort"] == "candidate"), key=lambda row: row["case_id"])
    if not candidates:
        raise ValueError("本班至少需要一支待分线刀尖")
    forest = DispositionForest(history)
    support = MaterialSupport(forest.training)
    items = [route(row, label, probability, support.issue(row), confidence)
             for row, (label, probability) in zip(candidates, forest.predict(candidates))]
    used_minutes = allocate(items, bench_minutes)
    for item in items:
        # 现有分线 run 由候选 ExtraTrees 产出，显式标记来源，供换型签发一致性核对。
        item["model_role"] = "candidate"
        item["model_id"] = CANDIDATE_MODEL_ID
    return {
        "metrics": {**forest.metrics, "bench_budget": bench_minutes,
                    "bench_used": used_minutes, "bench_remaining": bench_minutes - used_minutes,
                    "planned_regrind": sum(item["action"] == "本班再研" for item in items)},
        "items": items,
    }
