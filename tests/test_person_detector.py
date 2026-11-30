"""Testes do PersonDetector com um modelo YOLO falso."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from munck_safety.detector import PersonDetector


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


def test_detect_selects_bytetrack(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_model = Mock()
    mock_model.track.return_value = []
    monkeypatch.setattr(PersonDetector, "_load_model", lambda self, path: mock_model)
    detector = PersonDetector()

    detector.detect(np.zeros((32, 32, 3), dtype=np.uint8), camera_id="cam1")

    mock_model.track.assert_called_once()
    assert mock_model.track.call_args.kwargs.get("tracker") == "bytetrack.yaml"


def test_secondary_model_load_failure_isolates_trackers(monkeypatch: pytest.MonkeyPatch) -> None:
    box = SimpleNamespace(id=np.array(7), conf=np.array(0.9), xyxy=np.array([[0, 0, 1, 1]]))
    healthy_model = Mock()
    healthy_model.track.return_value = [SimpleNamespace(boxes=[box])]
    other_model = Mock()
    other_model.track.return_value = healthy_model.track.return_value
    load_model = Mock(side_effect=[healthy_model, None, other_model])
    monkeypatch.setattr(PersonDetector, "_load_model", load_model)

    detector = PersonDetector()
    assert detector.available
    healthy_frame = np.zeros((2, 2, 3), dtype=np.uint8)
    failed_frame = np.ones_like(healthy_frame)

    assert [d.camera_id for d in detector.detect(healthy_frame, "healthy")] == ["healthy"]
    assert detector.detect(failed_frame, "failed") is None
    assert detector.detect(failed_frame, "failed") is None
    assert not detector.available
    assert [d.camera_id for d in detector.detect(healthy_frame, "healthy")] == ["healthy"]
    assert [d.camera_id for d in detector.detect(healthy_frame, "other")] == ["other"]

    assert healthy_model.track.call_count == 2
    assert all(call.args[0] is healthy_frame for call in healthy_model.track.call_args_list)
    other_model.track.assert_called_once()
    assert load_model.call_count == 3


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
