"""Calibração por câmera, da API do dashboard ao motor de regras."""
from __future__ import annotations

import http.client
import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from munck_safety.config import Config
from munck_safety.dashboard import DashboardServer, EventStore
from munck_safety.dashboard import server as dashboard_module
from munck_safety.models import EventKind
from munck_safety.rules import RulesEngine
from munck_safety.rules.zone_editor import MAX_ZONE_POINTS, ZoneEditor
from tests.conftest import make_detection

PROFILE = Path(__file__).resolve().parents[1] / "config" / "blender_4cameras.json"
CAM = "cam_frente_esq"
OTHER_CAM = "cam_frente_dir"
ZONE = f"{CAM}_critica"
SQUARE = [{"x": x, "y": y} for x, y in [(0.1, 0.1), (0.5, 0.1), (0.5, 0.5), (0.1, 0.5)]]
JPEG = b"camera JPEG"


@contextmanager
def _dashboard(tmp_path, cfg, editor, engine):
    store = EventStore(str(tmp_path / "events.db"), retention_days=7)
    server = DashboardServer(
        store, cfg.dashboard, str(tmp_path), zone_editor=editor,
        zone_frame=lambda camera_id: JPEG if camera_id == CAM else None,
        get_operation_active=lambda: engine.operation_active,
    )
    server.start()
    try:
        yield server
    finally:
        server.stop()
        store.close()


def _request(server, path, *, payload=None, headers=None):
    host, port = server._server.server_address
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        if payload is None:
            conn.request("GET", path)
        else:
            req_headers = {
                "Content-Type": "application/json",
                "Sec-Fetch-Site": "same-origin",
                "Origin": f"http://{host}:{port}",
                "X-Dashboard-Token": server._control_token,
                **(headers or {}),
            }
            conn.request("POST", path, json.dumps(payload), req_headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _zone_points(server):
    status, raw = _request(server, f"/api/zones/{CAM}")
    assert status == 200
    return next(zone["points"] for zone in json.loads(raw) if zone["zone_id"] == ZONE)


def _confirmed_payload(server, points):
    return {
        "zone_id": ZONE, "points": points, "confirm": True,
        "previous_points": _zone_points(server),
    }


@pytest.fixture
def demo(tmp_path):
    cfg = Config.from_file(PROFILE)
    cfg.dashboard.port = 0
    cfg.dashboard.zone_editor_enabled = True
    events = []
    engine = RulesEngine(cfg.rules, cfg.zones, on_event=events.append, clock=lambda: 0.0)
    editor = ZoneEditor(cfg, PROFILE, tmp_path, engine)
    with _dashboard(tmp_path, cfg, editor, engine) as server:
        yield cfg, engine, events, server


def test_default_dashboard_does_not_expose_calibration(tmp_path):
    cfg = Config.from_file(PROFILE)
    assert not cfg.dashboard.zone_editor_enabled
    cfg.dashboard.port = 0
    engine = RulesEngine(cfg.rules, cfg.zones)
    editor = ZoneEditor(cfg, PROFILE, tmp_path, engine)
    path = f"/api/zones/{CAM}"
    with _dashboard(tmp_path, cfg, editor, engine) as server:
        assert b'<dialog class="zone-dialog"' not in _request(server, "/")[1]
        assert "zone_editor" not in json.loads(_request(server, "/api/summary")[1])
        assert _request(server, f"/api/zone-frame/{CAM}")[0] == 404
        assert _request(server, path)[0] == 404
        assert _request(server, path, payload={"confirm": True})[0] == 404
    assert not list(tmp_path.glob("zone-overrides-*.json"))


def test_calibration_requires_pause_and_explicit_confirmation_and_audits_changes(tmp_path, demo):
    _, engine, _, server = demo
    path = f"/api/zones/{CAM}"
    audit_path = "/api/events?kind=ZONE_CALIBRATION"
    payload = {"zone_id": ZONE, "points": SQUARE, "previous_points": _zone_points(server)}
    original = next(z for z in json.loads(_request(server, path)[1]) if z["zone_id"] == ZONE)
    assert b'id="zone-confirm"' in _request(server, "/")[1]
    assert json.loads(_request(server, "/api/summary")[1])["zone_editor"] is True
    engine.operation_active = True
    assert _request(server, path, payload={**payload, "confirm": True})[0] == 409
    engine.operation_active = False
    for confirm in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
        assert _request(server, path, payload={**payload, **confirm})[0] == 400
    missing_baseline = {**payload, "confirm": True, "previous_points": None}
    assert _request(server, path, payload=missing_baseline)[0] == 400
    assert json.loads(_request(server, audit_path)[1])["total"] == 0
    assert not list(tmp_path.glob("zone-overrides-*.json"))

    confirmed = {**payload, "confirm": True}
    with capture_logs() as logs:
        assert _request(server, path, payload=confirmed)[0] == 200
        assert _request(server, path, payload={**confirmed, "previous_points": SQUARE})[0] == 200
    logged, = [row for row in logs if row["event"] == "zone_calibrated"]
    item, = json.loads(_request(server, audit_path)[1])["items"]
    assert (item["camera_id"], item["zone_id"]) == (CAM, ZONE)
    data = json.loads(item["message"])
    assert data["old_points"] == original["points"]
    assert data["new_points"] == SQUARE
    assert data["status"] == "applied"
    old_points = original["points"]
    expected_area = abs(sum(
        p["x"] * q["y"] - q["x"] * p["y"]
        for p, q in zip(old_points, old_points[1:] + old_points[:1], strict=True)
    )) / 2
    assert data["old_area"] == pytest.approx(expected_area)
    assert data["new_area"] == pytest.approx(0.16)
    assert logged["camera_id"] == CAM
    assert all(logged[key] == value for key, value in data.items())


def test_stale_confirmation_requires_review_of_the_current_zone(tmp_path, demo):
    _, engine, _, server = demo
    path = f"/api/zones/{CAM}"
    audit_path = "/api/events?kind=ZONE_CALIBRATION"
    stale = _confirmed_payload(server, SQUARE)
    other_tab = {**stale, "points": SQUARE[1:]}
    assert _request(server, path, payload=other_tab)[0] == 200
    file, = tmp_path.glob("zone-overrides-*.json")
    saved = file.read_bytes()
    live = engine.zones_for_camera(CAM)
    status, raw = _request(server, path, payload=stale)
    assert status == 409
    assert json.loads(raw)["current"]["points"] == other_tab["points"]
    assert file.read_bytes() == saved
    assert engine.zones_for_camera(CAM) == live
    assert json.loads(_request(server, audit_path)[1])["total"] == 1
    assert _request(server, path, payload=_confirmed_payload(server, SQUARE))[0] == 200


def test_success_logging_failure_does_not_interrupt_calibration(tmp_path, demo, monkeypatch):
    cfg, engine, _, server = demo
    path = f"/api/zones/{CAM}"
    observed = []
    expected_points = tuple((point["x"], point["y"]) for point in SQUARE)

    def broken_log(event_name, **details):
        if event_name == "zone_calibrated":
            live = next(zone for zone in engine.zones_for_camera(CAM) if zone.zone_id == ZONE)
            item, = server._store.query(kind="ZONE_CALIBRATION")["items"]
            observed.append((live.points, json.loads(item["message"])["status"]))
            raise OSError("falha de log simulada")

    with monkeypatch.context() as patch:
        patch.setattr(dashboard_module.log, "info", broken_log)
        assert _request(server, path, payload=_confirmed_payload(server, SQUARE))[0] == 200
    assert observed == [(expected_points, "applied")]
    assert _zone_points(server) == SQUARE
    restarted = RulesEngine(cfg.rules, cfg.zones)
    ZoneEditor(cfg, PROFILE, tmp_path, restarted)
    assert restarted.zones_for_camera(CAM) == engine.zones_for_camera(CAM)


@pytest.mark.parametrize("existing_override", [False, True])
def test_failed_audit_keeps_previous_calibration(tmp_path, demo, monkeypatch, existing_override):
    _, engine, _, server = demo
    path = f"/api/zones/{CAM}"
    if existing_override:
        assert _request(
            server, path, payload=_confirmed_payload(server, SQUARE[1:]),
        )[0] == 200
    previous = {f: f.read_bytes() for f in tmp_path.glob("zone-overrides-*.json")}
    zones_before = engine.zones_for_camera(CAM)

    def fail_save(*args, **kwargs):
        raise OSError("falha de auditoria simulada")

    def no_replace(*args):
        pytest.fail("Não substitua o override antes de gravar a auditoria.")

    monkeypatch.setattr(EventStore, "save", fail_save)
    monkeypatch.setattr(Path, "replace", no_replace)
    assert _request(
        server, path, payload=_confirmed_payload(server, SQUARE),
    )[0] == 500
    assert engine.zones_for_camera(CAM) == zones_before
    assert {f: f.read_bytes() for f in tmp_path.glob("zone-overrides-*.json")} == previous


def test_save_applies_live_and_survives_restart_for_only_the_selected_camera(tmp_path, demo):
    cfg, engine, events, server = demo
    engine.operation_active = True
    first = make_detection(CAM, foot_x=0.3, foot_y=0.3)
    second = make_detection(OTHER_CAM, foot_x=0.3, foot_y=0.8)
    original = cfg.model_dump()
    path = f"/api/zones/{CAM}"
    other_path = f"/api/zones/{OTHER_CAM}"

    assert _request(server, f"/api/zone-frame/{CAM}") == (200, JPEG)
    assert _request(server, f"/api/zone-frame/{OTHER_CAM}")[0] == 404
    status, raw = _request(server, path)
    assert status == 200
    assert json.loads(raw) == [z for z in original["zones"] if z["camera_id"] == CAM]
    _, other_before = _request(server, other_path)
    assert not list(tmp_path.glob("zone-overrides-*.json"))

    for _ in range(cfg.rules.confirmation_frames):
        assert engine.process([first], CAM)[ZONE] == set()
        engine.process([second], OTHER_CAM)
    assert not any(e.camera_id == CAM for e in events)
    other_alerts = [alert for alert in engine.active_alerts() if alert["camera_id"] == OTHER_CAM]
    assert other_alerts

    engine.operation_active = False
    status, raw = _request(
        server, path, payload=_confirmed_payload(server, SQUARE),
    )
    assert status == 200
    assert json.loads(raw)["points"] == SQUARE
    assert _request(server, other_path) == (200, other_before)
    assert engine.active_alerts() == []
    engine.operation_active = True
    for _ in range(cfg.rules.confirmation_frames):
        assert engine.process([first], CAM)[ZONE] == {first.track_id}
    starts = [(e.camera_id, e.zone_id) for e in events if e.kind == EventKind.INTRUSION_START]
    assert starts[-1] == (CAM, ZONE)
    assert cfg.model_dump() == original

    restarted = RulesEngine(cfg.rules, cfg.zones)
    restored = ZoneEditor(cfg, PROFILE, tmp_path, restarted)
    assert restored.get(CAM) == json.loads(_request(server, path)[1])
    restarted.operation_active = True
    assert restarted.process([first], CAM)[ZONE] == {first.track_id}
    assert restarted.zones_for_camera(OTHER_CAM) == engine.zones_for_camera(OTHER_CAM)
    another_profile = ZoneEditor(cfg, PROFILE.with_name("another.json"), tmp_path, restarted)
    assert another_profile.get(CAM) == [z for z in original["zones"] if z["camera_id"] == CAM]


@pytest.mark.parametrize(
    ("path", "payload", "headers", "expected"),
    [
        (CAM, {"zone_id": ZONE, "points": SQUARE}, {"X-Dashboard-Token": ""}, 403),
        (CAM, {"zone_id": ZONE, "points": SQUARE}, {"Origin": "http://example.com"}, 403),
        (CAM, {"zone_id": ZONE, "points": SQUARE}, {"Sec-Fetch-Site": "cross-site"}, 403),
        (CAM, {"zone_id": ZONE, "points": SQUARE}, {"Content-Type": "text/plain"}, 403),
        ("%2E%2E%2Fcamera", {"zone_id": ZONE, "points": SQUARE}, {}, 404),
        (OTHER_CAM, {"zone_id": ZONE, "points": SQUARE}, {}, 400),
        (CAM, {"zone_id": ZONE, "points": SQUARE, "level": "attention"}, {}, 400),
        (CAM, {"zone_id": ZONE, "points": SQUARE[:2]}, {}, 400),
        (CAM, {"zone_id": ZONE, "points": SQUARE[0:1] * (MAX_ZONE_POINTS + 1)}, {}, 400),
        (CAM, {"zone_id": ZONE, "points": [SQUARE[i] for i in (0, 2, 1, 3)]}, {}, 400),
        (CAM, {"zone_id": ZONE, "points": SQUARE + SQUARE[:1]}, {}, 400),
        *[
            (CAM, {"zone_id": ZONE, "points": SQUARE[:3] + [{"x": value, "y": 0.5}]}, {}, 400)
            for value in (True, "0.1", -0.1, 1.01, float("nan"), float("inf"))
        ],
    ],
)
def test_invalid_updates_do_not_change_rules_or_disk(
    tmp_path, demo, path, payload, headers, expected
):
    _, engine, _, server = demo
    before = engine.zones_for_camera(CAM)
    assert _request(
        server, f"/api/zones/{path}",
        payload={**payload, "confirm": True, "previous_points": []}, headers=headers,
    )[0] == expected
    assert engine.zones_for_camera(CAM) == before
    assert not list(tmp_path.glob("zone-overrides-*.json"))


def test_missing_level_can_be_drawn_without_changing_existing_zone(tmp_path):
    cfg = Config.from_file(PROFILE)
    cfg.zones = [
        zone for zone in cfg.zones if zone.camera_id != CAM or zone.level != "attention"
    ]
    engine = RulesEngine(cfg.rules, cfg.zones)
    editor = ZoneEditor(cfg, PROFILE, tmp_path, engine)
    n1, = [zone for zone in editor.get(CAM) if zone["level"] == "attention"]
    assert n1["points"] == []
    assert len(engine.zones_for_camera(CAM)) == 1
    editor.save(CAM, {"zone_id": n1["zone_id"], "points": SQUARE})
    engine.operation_active = True
    person = make_detection(CAM, foot_x=0.3, foot_y=0.3)
    assert engine.process([person], CAM) == {ZONE: set(), n1["zone_id"]: {person.track_id}}


def test_changed_source_discards_only_that_cameras_overrides(tmp_path):
    cfg = Config.from_file(PROFILE)
    engine = RulesEngine(cfg.rules, cfg.zones)
    editor = ZoneEditor(cfg, PROFILE, tmp_path, engine)
    other_zone = f"{OTHER_CAM}_critica"
    original = editor.get(CAM)
    editor.save(CAM, {"zone_id": ZONE, "points": SQUARE})
    editor.save(OTHER_CAM, {"zone_id": other_zone, "points": SQUARE})

    cfg.cameras[0].source = "outro-video.mp4"
    restarted = RulesEngine(cfg.rules, cfg.zones)
    reloaded = ZoneEditor(cfg, PROFILE, tmp_path, restarted)
    assert reloaded.get(CAM) == original
    assert restarted.zones_for_camera(CAM) != engine.zones_for_camera(CAM)
    assert reloaded.get(OTHER_CAM) == editor.get(OTHER_CAM)
    assert restarted.zones_for_camera(OTHER_CAM) == engine.zones_for_camera(OTHER_CAM)


def test_saving_another_camera_preserves_an_inactive_sources_record(tmp_path):
    cfg = Config.from_file(PROFILE)
    editor = ZoneEditor(cfg, PROFILE, tmp_path, RulesEngine(cfg.rules, cfg.zones))
    editor.save(CAM, {"zone_id": ZONE, "points": SQUARE})
    file, = tmp_path.glob("zone-overrides-*.json")
    original_record = json.loads(file.read_bytes())[CAM]
    original_source = cfg.cameras[0].source

    cfg.cameras[0].source = "outro-video.mp4"
    reloaded = ZoneEditor(cfg, PROFILE, tmp_path, RulesEngine(cfg.rules, cfg.zones))
    assert reloaded.get(CAM) != editor.get(CAM)
    reloaded.save(OTHER_CAM, {"zone_id": f"{OTHER_CAM}_critica", "points": SQUARE})
    assert json.loads(file.read_bytes())[CAM] == original_record

    cfg.cameras[0].source = original_source
    restored = ZoneEditor(cfg, PROFILE, tmp_path, RulesEngine(cfg.rules, cfg.zones))
    assert restored.get(CAM) == editor.get(CAM)
    assert restored.get(OTHER_CAM) == reloaded.get(OTHER_CAM)


def test_relative_absolute_and_symlinked_video_paths_share_calibration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    video = tmp_path / "video.mp4"
    video.touch()
    alias = tmp_path / "alias.mp4"
    alias.symlink_to(video)
    cfg = Config.from_file(PROFILE)
    cfg.cameras[0].source = "video.mp4"
    editor = ZoneEditor(cfg, PROFILE, tmp_path, RulesEngine(cfg.rules, cfg.zones))
    editor.save(CAM, {"zone_id": ZONE, "points": SQUARE})

    for source in (str(video), str(alias)):
        cfg.cameras[0].source = source
        reloaded = ZoneEditor(cfg, PROFILE, tmp_path, RulesEngine(cfg.rules, cfg.zones))
        assert reloaded.get(CAM) == editor.get(CAM)


def test_circular_video_symlink_uses_unresolved_absolute_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    video = tmp_path / "loop.mp4"
    video.symlink_to("loop.mp4")
    cfg = Config.from_file(PROFILE)
    cfg.cameras[0].source = video.name
    editor = ZoneEditor(cfg, PROFILE, tmp_path, RulesEngine(cfg.rules, cfg.zones))
    editor.save(CAM, {"zone_id": ZONE, "points": SQUARE})

    cfg.cameras[0].source = str(video)
    reloaded = ZoneEditor(cfg, PROFILE, tmp_path, RulesEngine(cfg.rules, cfg.zones))
    assert reloaded.get(CAM) == editor.get(CAM)
    assert any(zone["points"] == SQUARE for zone in reloaded.get(CAM))


def test_missing_zone_in_profile_is_skipped_with_warning(tmp_path):
    cfg = Config.from_file(PROFILE)
    engine = RulesEngine(cfg.rules, cfg.zones)
    editor = ZoneEditor(cfg, PROFILE, tmp_path, engine)
    attention = f"{CAM}_atencao"
    for zone_id in (ZONE, attention):
        editor.save(CAM, {"zone_id": zone_id, "points": SQUARE})

    cfg.zones = [zone for zone in cfg.zones if zone.zone_id != ZONE]
    restarted = RulesEngine(cfg.rules, cfg.zones)
    with capture_logs() as logs:
        reloaded = ZoneEditor(cfg, PROFILE, tmp_path, restarted)

    assert logs == [
        {"event": "zone_override_stale", "camera_id": CAM, "zone_id": ZONE, "log_level": "warning"}
    ]
    assert {zone["zone_id"]: zone["points"] for zone in reloaded.get(CAM)} == {
        attention: SQUARE,
        f"{CAM}_critical": [],
    }
    zone, = restarted.zones_for_camera(CAM)
    assert zone.zone_id == attention
    assert zone.points == tuple((point["x"], point["y"]) for point in SQUARE)


def test_failed_replace_keeps_previous_calibration(tmp_path, demo, monkeypatch):
    _, engine, _, server = demo
    path = f"/api/zones/{CAM}"
    assert _request(
        server, path, payload=_confirmed_payload(server, SQUARE),
    )[0] == 200
    file, = tmp_path.glob("zone-overrides-*.json")
    before = file.read_bytes()
    zones_before = engine.zones_for_camera(CAM)
    files_before = set(tmp_path.iterdir())

    observed = []

    def fail_replace(*args):
        audit = server._store.query(kind="ZONE_CALIBRATION")["items"]
        observed.extend(json.loads(item["message"]) for item in audit)
        raise OSError("falha de gravação simulada")

    monkeypatch.setattr(Path, "replace", fail_replace)
    assert _request(
        server, path, payload=_confirmed_payload(server, SQUARE[1:]),
    )[0] == 500
    assert file.read_bytes() == before
    assert engine.zones_for_camera(CAM) == zones_before
    assert set(tmp_path.iterdir()) == files_before
    pending, applied = observed
    assert pending["status"] == "pending"
    assert pending["new_points"] == SQUARE[1:]
    assert applied["status"] == "applied"
    pending["status"] = "not_applied"
    audit_path = "/api/events?kind=ZONE_CALIBRATION"
    items = json.loads(_request(server, audit_path)[1])["items"]
    assert [json.loads(item["message"]) for item in items] == [pending, applied]
