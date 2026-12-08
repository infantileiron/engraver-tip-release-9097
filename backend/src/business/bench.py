from math import ceil


ROUTING = {"fixture_retest": "重夹持复测", "retire": "送报废复核"}


def route(row, prediction, probability, reason, threshold):
    minutes = 3 + ceil(row["chip_um"] / 6) + int(row["cycles"])
    item = {
        "case_id": row["case_id"], "material": row["material"],
        "model_disposition": None if reason else prediction,
        "model_confidence": None if reason else round(probability, 5),
        "planned_regrind_minutes": None, "reason": reason,
    }
    if reason:
        item["action"] = "补台架标样"
    elif probability < threshold:
        item.update(action="刀具班人工复判", reason="模型分线票率不足")
    elif prediction == "regrind":
        item.update(action="等待再研排班", planned_regrind_minutes=minutes)
    else:
        item["action"] = ROUTING[prediction]
    return item


def allocate(items, budget):
    eligible = sorted((item for item in items if item["action"] == "等待再研排班"),
                      key=lambda item: (item["planned_regrind_minutes"],
                                        -item["model_confidence"], item["case_id"]))
    remaining = budget
    for item in eligible:
        duration = item["planned_regrind_minutes"]
        if duration <= remaining:
            before = budget - remaining
            item.update(action="本班再研", bench_start_minute=before, bench_end_minute=before + duration)
            remaining -= duration
        else:
            item.update(action="顺延再研", reason="本班剩余分钟不足")
    return budget - remaining
