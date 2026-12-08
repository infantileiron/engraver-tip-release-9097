from collections import defaultdict

from .measurement import MEASURES


class MaterialSupport:
    def __init__(self, observations):
        by_material = defaultdict(list)
        for row in observations:
            by_material[row["material"]].append(row)
        self.ranges = {
            material: self._ranges(group) for material, group in by_material.items() if len(group) >= 8
        }

    @staticmethod
    def _ranges(rows):
        limits = {}
        for field in MEASURES:
            values = [row[field] for row in rows]
            lower, upper = min(values), max(values)
            extension = (upper - lower) * 0.10
            limits[field] = lower - extension, upper + extension
        return limits

    def issue(self, row):
        limits = self.ranges.get(row["material"])
        if limits is None:
            return "材料未收录或参考样本不足"
        outlying = [field for field, (lower, upper) in limits.items() if not lower <= row[field] <= upper]
        return "测量项超出参考跨度：" + "、".join(outlying) if outlying else None
