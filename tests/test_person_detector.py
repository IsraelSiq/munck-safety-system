from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from munck_safety.detector import PersonDetector


def test_detect_selects_bytetrack(monkeypatch: pytest.MonkeyPatch) -> None:
    model = Mock()
    model.track.return_value = []
    monkeypatch.setattr(PersonDetector, "_load_model", lambda self, path: model)
    detector = PersonDetector()

    detector.detect(np.zeros((32, 32, 3), dtype=np.uint8), camera_id="cam1")

    model.track.assert_called_once()
    assert model.track.call_args.kwargs.get("tracker") == "bytetrack.yaml"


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
    assert detector.detect(failed_frame, "failed") == []
    assert detector.detect(failed_frame, "failed") == []
    assert not detector.available
    assert [d.camera_id for d in detector.detect(healthy_frame, "healthy")] == ["healthy"]
    assert [d.camera_id for d in detector.detect(healthy_frame, "other")] == ["other"]

    assert healthy_model.track.call_count == 2
    assert all(call.args[0] is healthy_frame for call in healthy_model.track.call_args_list)
    other_model.track.assert_called_once()
    assert load_model.call_count == 3
