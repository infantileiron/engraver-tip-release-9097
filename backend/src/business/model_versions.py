"""换型评估涉及的两个模型版本标识。

- 现役（active）：车间现行工艺阈值判定规则，即刀柄班一直沿用的
  圆角 / 崩边 / 切槽力增幅 / 端跳分线阈值。
- 候选（candidate）：以整批历班试刻训练的 ExtraTrees 多类分类器，
  对应 README 中“极端随机树多类判别”的待换型模型。
"""

ACTIVE_MODEL_ID = "RG-RULE-ACTIVE-202603"
ACTIVE_MODEL_KIND = "craft_threshold_rule"
ACTIVE_MODEL_LABEL = "现役·工艺阈值规则（2026-03 定型）"

CANDIDATE_MODEL_ID = "RG-ETREE-CAND-202612"
CANDIDATE_MODEL_KIND = "ExtraTreesClassifier"
CANDIDATE_MODEL_LABEL = "候选·整月试刻 ExtraTrees（2026-12 送评）"

# 上月公布的候选模型整体准确率（业务登记值，刻意高于整月复核实算值）。
PUBLISHED_PERIOD = "2026-11"
PUBLISHED_ACCURACY = 0.942
PUBLISHED_SOURCE = "《十一月候选模型换型预告》公布值（模型组报送）"
