PROFILE = {
    "title": "溪纹标牌坊·雕刻刀尖再研分线",
    "direction": "极端随机树多类判别",
    "summary": "溪纹标牌坊为两条室内导向牌雕刻线回收刀尖。刀具班用木质余料试刻和刀尖显微测量判定哪些刀尖值得再研，哪些复测夹持，哪些退库报废。",
    "method": "以来源班次整组留出训练 ExtraTrees 多类分类器。输入含材料类别、圆角、崩边、切槽力增幅、跳动和已再研次数。给未知材料、参考跨度外样本及置信度不足者单独派复验，模型候选在可分配再研分钟内排班。",
    "fields": {
        "shift_lot": "category", "material": "category", "radius_um": "number",
        "chip_um": "number", "force_rise_pct": "number", "runout_um": "number",
        "cycles": "number", "disposition": "optional_category",
    },
    "options": {
        "confidence_min": "允许自动分线的最小票率，默认 0.58，范围 0.34–0.95",
        "bench_minutes": "本班可用于再研的分钟数，整数 0–180，默认 11",
    },
    "workflow": [
        "08:00 刀具班从 tip_offcut_nov.csv 导入历班试刻和当班 7 支待查刀尖。",
        "08:15 显微工位登记圆角、最大崩边及端跳，台架回传切槽力增幅。",
        "08:25 参考样本按班次整组留出，查看三类准确率和误判工位。",
        "08:30 检查 RG-P01 与 RG-P02 的 11 分钟再研名额，并接受超额刀尖顺延。",
        "08:40 RG-P03 回夹持台复测，RG-P04 进入磨耗超限报废复核，RG-P05 的材料需要补标样。",
        "09:00 班长复核分线清单，下游工位执行再研并把复刻样留档。",
    ],
}
