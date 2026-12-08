from random import Random


PROTOTYPES = {
    "regrind": (34, 8, 14, 7, 1),
    "fixture_retest": (22, 5, 24, 25, 1),
    "retire": (53, 37, 41, 10, 3),
}
MATERIALS = ("桦木夹板", "椴木余板", "软木纤维板")
MEASURES = ("radius_um", "chip_um", "force_rise_pct", "runout_um", "cycles")


def rows():
    random = Random(3039)
    result = []
    for shift in range(14):
        for material_index, material in enumerate(MATERIALS):
            for label, prototype in PROTOTYPES.items():
                for repeat in range(3):
                    trial = [round(max(0, v + random.gauss(0, 2.2) + (material_index - 1) * 1.6), 2)
                             for v in prototype[:4]]
                    trial.append(min(4, max(0, prototype[4] + random.choice((-1, 0, 0, 1)))))
                    result.append({
                        "case_id": f"RG-{shift:02}-{material_index}-{label}-{repeat}",
                        "cohort": "history", "shift_lot": f"NOV-{shift:02}",
                        "material": material, "disposition": label, **dict(zip(MEASURES, trial)),
                    })
    cases = [
        ("RG-P01", MATERIALS[0], (35, 8, 14, 7, 0)),
        ("RG-P02", MATERIALS[1], (36, 9, 16, 8, 2)),
        ("RG-P03", MATERIALS[0], (23, 5, 26, 27, 1)),
        ("RG-P04", MATERIALS[1], (53, 37, 41, 10, 3)),
        ("RG-P05", "胶木边角板", (34, 8, 14, 7, 1)),
        ("RG-P06", MATERIALS[2], (31, 7, 15, 6, 1)),
        ("RG-P07", MATERIALS[2], (120, 20, 14, 6, 1)),
    ]
    result.extend({"case_id": code, "cohort": "candidate", "shift_lot": "DEC-DAY",
                   "material": material, "disposition": None, **dict(zip(MEASURES, values))}
                  for code, material, values in cases)
    # 换型评审两组已确认三类样本：上月整月复核台账（NOV-REVIEW）与本班试刻（DEC-TRIAL）。
    from .changeover_demo import trial_rows
    result.extend(trial_rows())
    return result
