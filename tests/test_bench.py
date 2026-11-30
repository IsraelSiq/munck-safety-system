import json

import cv2
import numpy as np
import pytest

from munck_safety import bench
from munck_safety.config import Config
from tests.conftest import make_detection


def write_clip(path, count):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 2, (64, 32))
    assert writer.isOpened()
    try:
        for idx in range(count):
            writer.write(np.full((32, 64, 3), idx * 20, dtype=np.uint8))
    finally:
        writer.release()


@pytest.fixture
def replay_inputs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = Config.from_dict({
        "cameras": [
            {"camera_id": camera, "source": f"{camera}.avi", "fps": 2, "width": 64, "height": 32}
            for camera in ("a", "b")
        ],
        "zones": [
            {"zone_id": f"zona_{camera}", "camera_id": camera, "points": [
                {"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}, {"x": 0, "y": 1},
            ]}
            for camera in ("a", "b")
        ],
        "rules": {"confirmation_frames": 1, "hysteresis_frames": 1, "cooldown_s": 2},
    })
    for camera in config.cameras:
        write_clip(tmp_path / camera.source, 6)
    weights = tmp_path / "weight.pt"
    weights.touch()
    return config, weights


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_replay_synchronizes_frames_and_cooldown(replay_inputs, tmp_path, monkeypatch):
    config, weights = replay_inputs
    ordered = []

    class Detector:
        available = True

        def __init__(self, path, *, imgsz, device, torch_threads, **_):
            assert (path, imgsz, device, torch_threads) == (str(weights), 640, "cpu", 3)

        def detect(self, image, camera_id):
            idx = round(int(image[0, 0, 0]) / 20)
            ordered.append((idx, camera_id))
            if idx == 1:
                return []
            return [make_detection(camera_id=camera_id)]

    monkeypatch.setattr(bench, "PersonDetector", Detector)
    config_path = tmp_path / "config" / "bench.json"
    config_path.parent.mkdir()
    config_path.write_text(config.model_dump_json())
    output = tmp_path / "output"
    assert bench.main([
        "--config", str(config_path), "--weights", str(weights), "--output", str(output),
        "--threads", "3",
    ]) == 0
    assert ordered == [(idx, camera) for idx in range(6) for camera in ("a", "b")]
    events = read_rows(output / "events.jsonl")
    assert events[0]["kind"] == "OPERATION_START"
    assert [
        (row["frame_idx"], row["pts_s"], row["camera_id"], row["kind"]) for row in events[1:]
    ] == [
        (idx, idx / 2, camera, kind)
        for idx, kind in [(0, "INTRUSION_START"), (1, "INTRUSION_END"), (4, "INTRUSION_START")]
        for camera in ("a", "b")
    ]
    rows = read_rows(output / "detections.jsonl")
    assert len(rows) == 12
    assert [row["detections"] for row in rows if row["frame_idx"] == 1] == [[], []]
    assert len(rows[0]["detections"][0]["bbox"]) == 4


def test_replay_rejects_unsynchronized_videos(replay_inputs, tmp_path):
    config, weights = replay_inputs
    write_clip(tmp_path / "b.avi", 3)
    with pytest.raises(ValueError, match="mesma contagem"):
        bench.run_replay(config, weights, tmp_path / "output")


def test_replay_does_not_publish_partial_trace_on_inference_failure(
    replay_inputs, tmp_path, monkeypatch,
):
    config, weights = replay_inputs

    class Detector:
        available = True

        def __init__(self, *args, **kwargs):
            pass

        def detect(self, image, camera_id):
            return [] if camera_id == "a" else None

    monkeypatch.setattr(bench, "PersonDetector", Detector)
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="Falha na inferência: b/0"):
        bench.run_replay(config, weights, output)
    assert list(output.iterdir()) == []


def test_replay_restores_threads_after_predictor_setup(replay_inputs, tmp_path, monkeypatch):
    config, weights = replay_inputs
    thread_count = 0
    selected_threads = []
    thread_changes = []

    def set_threads(threads):
        nonlocal thread_count
        thread_count = threads
        thread_changes.append(threads)

    class Model:
        def __init__(self, _path):
            self.initialized = False

        def add_callback(self, event, callback):
            assert event == "on_predict_start"
            self.callback = callback

        def track(self, *_args, **_kwargs):
            if not self.initialized:
                set_threads(2)
                self.initialized = True
            self.callback(self)
            selected_threads.append(thread_count)
            return []

    monkeypatch.setattr("ultralytics.YOLO", Model)
    monkeypatch.setattr(bench.torch, "set_num_threads", set_threads)
    monkeypatch.setattr(bench.torch, "get_num_threads", lambda: thread_count)
    bench.run_replay(config, weights, tmp_path / "output", threads=4)
    assert selected_threads == [4] * 12
    assert thread_changes == [4, 2, 4, 2, 4]
