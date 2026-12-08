from collections import Counter

import numpy as np
from sklearn.ensemble import ExtraTreesClassifier
from sklearn.feature_extraction import DictVectorizer
from sklearn.metrics import balanced_accuracy_score, confusion_matrix

from .measurement import LABELS, features


class DispositionForest:
    def __init__(self, history):
        lots = sorted({row["shift_lot"] for row in history})
        if len(lots) < 8:
            raise ValueError("至少需要八个独立的历史班次")
        holdout_lots = set(lots[::4])
        training = [row for row in history if row["shift_lot"] not in holdout_lots]
        holdout = [row for row in history if row["shift_lot"] in holdout_lots]
        self.training = training
        for group, cutoff in ((training, 10), (holdout, 3)):
            frequency = Counter(row["disposition"] for row in group)
            if min(frequency[label] for label in LABELS) < cutoff:
                raise ValueError("训练及留出班次须覆盖三类足量确认刀尖")
        self.encoder = DictVectorizer()
        vectors = self.encoder.fit_transform([features(row) for row in training])
        self.forest = ExtraTreesClassifier(
            n_estimators=96, min_samples_leaf=3, max_features="sqrt",
            random_state=553, class_weight="balanced", n_jobs=1,
        ).fit(vectors, [row["disposition"] for row in training])
        expected = [row["disposition"] for row in holdout]
        predicted = self.forest.predict(self.encoder.transform([features(row) for row in holdout]))
        self.metrics = {
            "training_tips": len(training), "holdout_tips": len(holdout),
            "holdout_lots": sorted(holdout_lots), "class_order": self.forest.classes_.tolist(),
            "holdout_balanced_accuracy": round(float(balanced_accuracy_score(expected, predicted)), 5),
            "holdout_confusion": confusion_matrix(expected, predicted, labels=self.forest.classes_).tolist(),
        }

    def predict(self, rows):
        vectors = self.encoder.transform([features(row) for row in rows])
        for probabilities in self.forest.predict_proba(vectors):
            winner = int(np.argmax(probabilities))
            yield str(self.forest.classes_[winner]), float(probabilities[winner])
