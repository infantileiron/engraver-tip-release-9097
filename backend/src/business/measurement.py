from math import isfinite


MEASURES = ("radius_um", "chip_um", "force_rise_pct", "runout_um", "cycles")
LABELS = {"regrind", "fixture_retest", "retire"}
MAXIMA = {"radius_um": 200, "chip_um": 150, "force_rise_pct": 300, "runout_um": 100, "cycles": 10}


def validate(rows):
    for row in rows:
        for field in MEASURES:
            number = row[field]
            if not isfinite(number) or not 0 <= number <= MAXIMA[field]:
                raise ValueError(f"{row['case_id']} 的{field}超出台架登记上限")
        if row["cycles"] != int(row["cycles"]):
            raise ValueError(f"{row['case_id']} 的再研次数须为整数")
        if row["cohort"] in ("history", "trial") and row.get("disposition") not in LABELS:
            raise ValueError(f"{row['case_id']} 缺少有效的已确认历史分线")


def features(row):
    return {"material": row["material"], **{name: float(row[name]) for name in MEASURES}}


def config(options):
    if options.keys() - {"confidence_min", "bench_minutes"}:
        raise ValueError("未知再研分线参数")
    confidence = options.get("confidence_min", 0.58)
    minutes = options.get("bench_minutes", 11)
    if type(confidence) not in (float, int) or not 0.34 <= confidence <= 0.95:
        raise ValueError("最小票率必须在 0.34–0.95")
    if type(minutes) is not int or not 0 <= minutes <= 180:
        raise ValueError("工位再研分钟须为 0–180 的整数")
    return confidence, minutes
