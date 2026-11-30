from types import SimpleNamespace

import numpy as np
import ultralytics

from munck_safety.models import BoundingBox, Detection, PPEItem
from munck_safety.ppe.detector import PPEDetector


class FakeYOLO:
    names = {0: "helmet", 1: "Person", 2: "vest", 6: "no_helmet", 11: "no_vest"}

    def __init__(self, boxes):
        self._boxes = [
            SimpleNamespace(
                cls=np.asarray([class_id]), conf=np.asarray([conf]), xyxy=np.asarray([xyxy]),
            )
            for class_id, conf, xyxy in boxes
        ]

    def __call__(self, *_args, **_kwargs):
        return [SimpleNamespace(boxes=self._boxes)]


def test_ppe_labels_and_small_box_association(monkeypatch):
    model = FakeYOLO([
        (0, 0.9, [22, 15, 30, 21]),
        (0, 0.6, [22, 15, 30, 21]),
        (2, 0.8, [20, 25, 35, 44]),
        (6, 0.83, [70, 15, 78, 21]),
        (11, 0.84, [70, 25, 78, 44]),
        (1, 0.95, [69, 25, 99, 95]),
        (2, 0.99, [95, 0, 100, 10]),
    ])
    monkeypatch.setattr(ultralytics, "YOLO", lambda _: model)
    detector = PPEDetector()
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    people = [
        Detection("cam_a", 7, BoundingBox(0.1, 0.1, 0.5, 0.9), 0.9),
        Detection("cam_a", 8, BoundingBox(0.2, 0.1, 0.9, 0.9), 0.9),
        Detection("cam_b", 9, BoundingBox(0.1, 0.1, 0.5, 0.9), 0.9),
    ]
    first, second = detector.detect(frame, people, "cam_a")
    assert first.track_id == 7
    assert first.detected == {PPEItem.HELMET, PPEItem.VEST}
    assert first.absent == frozenset()
    assert first.confidence == {"HELMET": 0.9, "VEST": 0.8}
    assert second.track_id == 8
    assert not second.detected
    assert second.absent == {PPEItem.HELMET, PPEItem.VEST}


def test_conflicting_labels_are_inconclusive(monkeypatch):
    model = FakeYOLO([
        (0, 0.9, [22, 15, 30, 21]),
        (6, 0.8, [22, 15, 30, 21]),
    ])
    monkeypatch.setattr(ultralytics, "YOLO", lambda _: model)
    detector = PPEDetector()
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    person = Detection("cam_a", 7, BoundingBox(0.1, 0.1, 0.5, 0.9), 0.9)

    detection, = detector.detect(frame, [person], "cam_a")

    assert not detection.detected
    assert detection.absent == frozenset()
    assert not detection.confidence


def test_person_only_weights_are_not_ppe_weights(monkeypatch):
    model = FakeYOLO([])
    model.names = {0: "person", 1: "bicycle"}
    monkeypatch.setattr(ultralytics, "YOLO", lambda _: model)

    assert not PPEDetector().available
