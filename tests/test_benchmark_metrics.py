import json
from xml.etree import ElementTree

import numpy as np
import pytest

from scripts import evaluate_benchmark as metrics
from sim.geometry import amodal_pixels, bbox_mask, project_zone, signed_zone_distances


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_benchmark_reports_events_without_double_counting_cameras(tmp_path):
    cameras = ("a", "b")
    box = [0.4, 0.3, 0.6, 0.5]
    truth, tracks = [], []
    identified = {(2, "a"): 7, (3, "a"): 8, (1, "b"): 7}
    for idx in range(6):
        for camera in cameras:
            shared = {"frame_idx": idx, "pts_s": idx / 2, "camera_id": camera}
            truth.append({
                **shared, "person_id": "p", "bbox_visible": box, "visibility": 0.8,
                "foot_image": [0.5, 0.5], "distance_m": 6.0, "posture": "em_pe",
                "dist_to_boundary_m": {"attention": 1.0, "critical": 1.0 if 1 <= idx < 5 else -1.0},
            })
            identity = identified.get((idx, camera))
            tracks.append({
                **shared, "detections": [{"track_id": identity, "bbox": box}] if identity else [],
            })
    events = [
        {"kind": f"INTRUSION_{kind}", "frame_idx": frame, "camera_id": cam, "track_id": track}
        for kind, frame, cam, track in [
            ("START", 2, "a", 7), ("START", 1, "b", 7), ("END", 3, "a", 7),
            ("START", 3, "a", 8), ("START", 5, "b", 9),
        ]
    ]
    episodes = [
        {"person_id": "p", "level": "critical", "entry_frame_idx": 1,
         "end_frame_idx_exclusive": 5, "duration_s": 2.0, "left_censored": False},
        {"person_id": "p", "level": "attention", "entry_frame_idx": 0,
         "end_frame_idx_exclusive": 6, "duration_s": 3.0, "left_censored": True},
    ]
    (tmp_path / "cameras.json").write_text(json.dumps(dict.fromkeys(cameras)))
    (tmp_path / "gt_events.json").write_text(json.dumps(episodes))
    write_rows(tmp_path / "gt_frames.jsonl", truth)
    write_rows(tmp_path / "detections.jsonl", tracks)
    write_rows(tmp_path / "events.jsonl", events)
    manifest = {"fps": 2, "frame_count": 6, "scenario": "fixture"}
    report = metrics.evaluate(tmp_path, tmp_path, manifest)
    critical = report["events"]["combined"]["critical"]
    assert (critical["crossings"], critical["missed"]) == (1, 0)
    assert critical["duplicates"] == 1
    assert critical["premature_ends"] == 1
    assert critical["false_alarms_per_hour"] == 1200
    assert critical["alarm_latency_s"]["p95"] == 0
    assert report["events"]["a"]["critical"]["alarm_latency_s"]["p50"] == 0.5
    assert report["events"]["b"]["critical"]["duplicates"] == 0
    assert report["events"]["combined"]["attention"]["missed_pct"] is None
    assert report["frame_recall"]["pessoa_por_quadro"] == {
        "expected": 6, "matched": 3, "recall_pct": 50,
    }
    assert report["frame_recall"]["caixa_por_quadro_camera"] == {
        "expected": 12, "matched": 3, "recall_pct": 25,
    }
    assert report["frame_recall"]["dist_m:5–<10"]["recall_pct"] == 25
    assert "resultado informativo" in metrics.markdown(report)
    assert "Pessoa por quadro (câmeras combinadas) | 6 | 3" in metrics.markdown(report)
    assert "Caixa por quadro e câmera (todas as câmeras) | 12 | 3" in metrics.markdown(report)
    ElementTree.fromstring(metrics.chart(report))

    write_rows(tmp_path / "detections.jsonl", tracks[1:])
    with pytest.raises(ValueError, match="Replay não cobre"):
        metrics.evaluate(tmp_path, tmp_path, manifest)


@pytest.mark.parametrize(
    ("start_distance", "end_frame", "identity_switch", "delays"),
    [
        (-0.1, None, False, [0]), (-0.1, 1, False, []), (-0.1, 2, False, []),
        (-0.3, None, False, []), (-0.1, None, True, [0.5]),
    ],
)
def test_early_start_requires_an_active_matching_track(
    start_distance, end_frame, identity_switch, delays,
):
    episode = {
        "person_id": "p", "level": "critical", "entry_frame_idx": 2,
        "end_frame_idx_exclusive": 4, "covered": {"a"},
    }
    truth = {
        (frame, "a"): {"p": {"dist_to_boundary_m": {"critical": distance}}}
        for frame, distance in enumerate((start_distance, -0.05, 0.1, 0.5))
    }
    association = {(frame, "a"): {7: "p"} for frame in range(4)}
    track = {"camera_id": "a", "track_id": 7}
    events = [{**track, "kind": "INTRUSION_START", "frame_idx": 0}]
    if end_frame is not None:
        events.append({**track, "kind": "INTRUSION_END", "frame_idx": end_frame})
    if identity_switch:
        truth[2, "a"]["q"] = {"dist_to_boundary_m": {"critical": 0.2}}
        association[2, "a"] = {7: "q"}
        association[3, "a"] = {8: "p"}
        events.append({**track, "kind": "INTRUSION_START", "frame_idx": 3, "track_id": 8})
    report = metrics.event_metrics(events, association, truth, {0: episode}, ["a"], 2, 4)
    for view in ("combined", "a"):
        critical = report[view]["critical"]
        assert critical["missed"] == (0 if delays else 1)
        assert critical["alarm_latency_s"]["samples"] == delays


def test_geometry_measures_from_chassis_and_clips_projected_polygon():
    dist = signed_zone_distances(-5.06, 6.26, 10.12, 2.52, 16, 5)
    assert dist == {"attention": pytest.approx(9.74), "critical": pytest.approx(0)}
    assert signed_zone_distances(-5.06, 16, 10.12, 2.52, 16, 5)["attention"] == 0
    vertices = np.array([(-1, -1, 1), (3, -1, 1), (3, 3, 1), (-1, 3, 1)])
    zone = project_zone(vertices, np.eye(4), np.eye(3), 0.1, 2, 2)
    assert {(v["x"], v["y"]) for v in zone} == {(0, 0), (1, 0), (0, 1), (1, 1)}
    assert amodal_pixels(vertices[:, :2], np.array([[0, 1, 2], [0, 2, 3]]), 2, 2) == 4
    assert bbox_mask(np.array([[True, True], [False, False]])) == [0, 0, 1, 0.5]
