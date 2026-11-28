"""Testes do PersonDetector com um modelo YOLO falso."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from munck_safety.detector.person_detector import PersonDetector


class FakeModel:
    """Modelo que falha ou retorna cena vazia conforme `fail`."""

    def __init__(self) -> None:
        self.fail = False

    def track(self, frame, **kwargs):
        if self.fail:
            raise ValueError("Invalid CUDA 'device=99' requested.")
        return [SimpleNamespace(boxes=[])]


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> FakeModel:
    fake = FakeModel()
    monkeypatch.setattr(PersonDetector, "_load_model", lambda self, path: fake)
    return fake


FRAME = np.zeros((720, 1280, 3), dtype=np.uint8)


def test_successful_empty_frame_returns_empty_list(model: FakeModel) -> None:
    detector = PersonDetector()

    assert detector.detect(FRAME, "cam_a") == []
    assert detector.available


def test_inference_failure_is_not_an_empty_scene(model: FakeModel) -> None:
    detector = PersonDetector()
    model.fail = True

    assert detector.detect(FRAME, "cam_a") is None
    assert not detector.available


def test_availability_recovers_after_successful_inference(model: FakeModel) -> None:
    detector = PersonDetector()
    model.fail = True
    detector.detect(FRAME, "cam_a")
    model.fail = False

    assert detector.detect(FRAME, "cam_a") == []
    assert detector.available


def test_unloaded_model_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PersonDetector, "_load_model", lambda self, path: None)
    detector = PersonDetector()

    assert detector.detect(FRAME, "cam_a") is None
    assert not detector.available
