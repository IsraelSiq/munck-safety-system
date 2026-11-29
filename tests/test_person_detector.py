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
