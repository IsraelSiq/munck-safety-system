from __future__ import annotations

import time
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import munck_safety.app as app
from munck_safety.app import _EVENT_DB_FILENAME, _configure_evidence_dir, _parse_args
from munck_safety.camera import CameraCapture
from munck_safety.camera.capture import Frame
from munck_safety.config import CameraConfig, Config
from munck_safety.detector import PersonDetector
from munck_safety.models import CameraHealth, EventKind, HealthStatus, SafetyEvent
from munck_safety.utils import HealthMonitor


@pytest.fixture(autouse=True)
def _no_evidence_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "prepare_evidence_dir",
                        lambda d: (Path(d), Path(d) / "snapshots"))


@pytest.fixture
def poc_config() -> Config:
    path = Path(__file__).resolve().parents[1] / "config" / "poc-single-camera.json"
    return Config.from_file(path)


def test_evidence_dir_sets_artifacts_and_database(poc_config: Config) -> None:
    _configure_evidence_dir(poc_config, " ./artifacts/run-001/ ")
    normalized_dir = str(Path("artifacts") / "run-001")

    assert poc_config.alarm.artifacts_dir == normalized_dir
    assert poc_config.dashboard.db_path == str(
        Path(normalized_dir) / _EVENT_DB_FILENAME
    )


def test_evidence_dir_none_preserves_configured_paths(poc_config: Config) -> None:
    original_artifacts = poc_config.alarm.artifacts_dir
    original_database = poc_config.dashboard.db_path

    _configure_evidence_dir(poc_config, None)

    assert poc_config.alarm.artifacts_dir == original_artifacts
    assert poc_config.dashboard.db_path == original_database


def test_empty_evidence_dir_is_rejected(poc_config: Config) -> None:
    with pytest.raises(ValueError, match="--evidence-dir"):
        _configure_evidence_dir(poc_config, " ")


def test_cli_parses_evidence_dir() -> None:
    args = _parse_args(["--evidence-dir", "artifacts/run-001"])

    assert args.evidence_dir == "artifacts/run-001"


def test_cli_rejects_empty_evidence_dir(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _parse_args(["--evidence-dir", "  "])
    assert "--evidence-dir" in capsys.readouterr().err


def test_main_wires_evidence_dir_to_components(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence_dir = "artifacts/integration-run/"
    normalized_dir = str(Path("artifacts") / "integration-run")
    observed: dict[str, str] = {}
    store = Mock()
    dashboard = Mock()
    alarm = Mock()
    alarm.handle.return_value = 42

    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: poc_config), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)

    def make_store(path: str, retention_days: int) -> Mock:
        observed["store_path"] = path
        return store

    def make_dashboard(
        _,
        cfg,
        artifacts_dir: str,
        *,
        camera_healths,
        health_cfg,
        get_operation_active=None,
        set_operation_active=None,
        get_active_alerts=None,
        get_model_available=None,
        zone_editor=None,
        zone_frame=None,
    ) -> Mock:
        assert list(camera_healths) == [camera.camera_id for camera in poc_config.cameras]
        assert health_cfg is poc_config.health
        assert callable(get_operation_active)
        assert set_operation_active is None
        assert callable(get_active_alerts)
        assert callable(get_model_available)
        assert zone_editor.has_camera(poc_config.cameras[0].camera_id)
        assert callable(zone_frame)
        observed["dashboard_artifacts"] = artifacts_dir
        return dashboard

    def make_alarm(cfg, store) -> Mock:
        observed["alarm_artifacts"] = cfg.artifacts_dir
        return alarm

    monkeypatch.setattr(app, "EventStore", make_store)
    monkeypatch.setattr(app, "DashboardServer", make_dashboard)
    monkeypatch.setattr(app, "AlarmManager", make_alarm)
    monkeypatch.setattr(app, "HealthMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "RulesEngine", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "PersonDetector", lambda **kwargs: Mock(available=True))
    monkeypatch.setattr(app, "PPEMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "CameraCapture", lambda *args, **kwargs: Mock())

    def stop_before_loop(sig, handler) -> None:
        if sig == app.signal.SIGINT:
            handler(sig, None)

    monkeypatch.setattr(app.signal, "signal", stop_before_loop)

    assert app.main(["--config", "unused.json", "--evidence-dir", evidence_dir]) == 0
    assert observed == {
        "store_path": str(Path(normalized_dir) / _EVENT_DB_FILENAME),
        "dashboard_artifacts": normalized_dir,
        "alarm_artifacts": normalized_dir,
    }
    assert dashboard.push_event.call_args.args[0]["id"] == 42


@pytest.mark.parametrize(
    ("ready_cameras", "expected_order"),
    [
        pytest.param(("cam_3",), ["cam_3", "cam_3"], id="healthy-after-three-stalled"),
        pytest.param((), [], id="all-idle"),
        pytest.param(("cam_0", "cam_3"), ["cam_0", "cam_3"] * 2, id="fairness"),
    ],
)
def test_main_camera_scheduling(
    monkeypatch: pytest.MonkeyPatch,
    ready_cameras: tuple[str, ...],
    expected_order: list[str],
) -> None:
    camera_ids = [f"cam_{i}" for i in range(4)]
    cfg = Config(
        cameras=[CameraConfig(camera_id=camera_id, source="0") for camera_id in camera_ids],
        zones=[],
    )
    cfg.dashboard.enabled = False
    polls = []
    detected = []
    waits = []
    shutdown = None

    def register_signal(sig, handler) -> None:
        nonlocal shutdown
        if sig == app.signal.SIGINT:
            shutdown = handler

    def get_frame(camera_id: str, timeout: float):
        polls.append((camera_id, timeout))
        if len(polls) == 2 * len(camera_ids):
            shutdown(app.signal.SIGINT, None)
        if camera_id in ready_cameras:
            return SimpleNamespace(camera_id=camera_id, timestamp=0.0, image=object())
        return None

    def make_capture(cam_cfg, **kwargs) -> Mock:
        capture = Mock()
        capture.get_frame.side_effect = lambda timeout: get_frame(cam_cfg.camera_id, timeout)
        return capture

    def detect(image, camera_id: str) -> list:
        detected.append(camera_id)
        return []

    event = Event()

    def wait(timeout: float) -> bool:
        waits.append((len(polls), timeout))
        return False

    monkeypatch.setattr(app.Config, "from_file", lambda _: cfg)
    monkeypatch.setattr(app, "configure_logging", Mock())
    monkeypatch.setattr(app, "EventStore", Mock())
    monkeypatch.setattr(app, "AlarmManager", Mock())
    monkeypatch.setattr(app, "HealthMonitor", Mock())
    monkeypatch.setattr(app, "RulesEngine", Mock())
    monkeypatch.setattr(app, "PersonDetector", Mock(return_value=SimpleNamespace(
        available=True, detect=detect,
    )))
    monkeypatch.setattr(app, "PPEMonitor", Mock())
    monkeypatch.setattr(app, "CameraCapture", make_capture)
    monkeypatch.setattr(app.signal, "signal", register_signal)
    monkeypatch.setattr(app, "Event", lambda: event)
    monkeypatch.setattr(event, "wait", wait)

    assert app.main([]) == 0
    assert polls == [(camera_id, 0) for camera_id in camera_ids] * 2
    assert detected == expected_order
    if ready_cameras:
        assert not waits
    else:
        assert [poll_count for poll_count, _ in waits] == [4, 8]
        assert all(0 < seconds <= 0.25 for _, seconds in waits)


@pytest.mark.parametrize("publication", ["during-wait", "during-pass"])
def test_main_wakes_on_new_frame(monkeypatch: pytest.MonkeyPatch, publication: str) -> None:
    cfg = Config(
        cameras=[CameraConfig(camera_id=f"cam_{i}", source="0") for i in range(2)],
        zones=[],
    )
    cfg.dashboard.enabled = False
    event = Event()
    wait_for_frame = event.wait
    captures = {}
    get_frame = CameraCapture.get_frame
    polls = []
    shutdown = None
    image = np.zeros((1, 1, 3), dtype=np.uint8)

    def register_signal(sig, handler) -> None:
        nonlocal shutdown
        if sig == app.signal.SIGINT:
            shutdown = handler

    def make_capture(cam_cfg, **kwargs) -> CameraCapture:
        capture = CameraCapture(cam_cfg, **kwargs)
        captures[cam_cfg.camera_id] = capture
        return capture

    def publish() -> None:
        source = Mock()
        source.read.side_effect = [(True, image), (False, None)]
        source.get.return_value = 1
        captures["cam_0"]._capture_loop(source)

    def poll(capture: CameraCapture, timeout: float):
        polls.append(capture.cfg.camera_id)
        assert len(polls) <= 4
        if publication == "during-pass" and len(polls) == 2:
            publish()
        return get_frame(capture, timeout)

    def wait(timeout: float) -> bool:
        if publication == "during-pass":
            assert event.is_set()
            assert wait_for_frame(timeout)
        else:
            producer = Thread(target=publish)
            producer.start()
            try:
                assert wait_for_frame(timeout)
            finally:
                producer.join()
        return True

    def detect(image, camera_id: str) -> list:
        shutdown(app.signal.SIGINT, None)
        return []

    detector = Mock(available=True, detect=Mock(side_effect=detect))
    monkeypatch.setattr(app.Config, "from_file", lambda _: cfg)
    monkeypatch.setattr(app, "configure_logging", Mock())
    monkeypatch.setattr(app, "EventStore", Mock())
    monkeypatch.setattr(app, "AlarmManager", Mock())
    monkeypatch.setattr(app, "HealthMonitor", Mock())
    monkeypatch.setattr(app, "RulesEngine", Mock())
    monkeypatch.setattr(app, "PersonDetector", Mock(return_value=detector))
    monkeypatch.setattr(app, "PPEMonitor", Mock())
    monkeypatch.setattr(app, "CameraCapture", make_capture)
    monkeypatch.setattr(CameraCapture, "start", Mock())
    monkeypatch.setattr(CameraCapture, "stop", Mock())
    monkeypatch.setattr(CameraCapture, "get_frame", poll)
    monkeypatch.setattr(app.signal, "signal", register_signal)
    monkeypatch.setattr(app, "Event", lambda: event)
    monkeypatch.setattr(event, "wait", Mock(side_effect=wait))

    assert app.main([]) == 0
    event.wait.assert_called_once()
    detector.detect.assert_called_once_with(image, "cam_0")


def test_main_gives_open_camera_until_first_heartbeat_to_produce_a_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = Config(cameras=[CameraConfig(camera_id="cam_0", source="0")], zones=[])
    cfg.dashboard.enabled = False
    now = 100.0
    first_heartbeat = now + cfg.health.heartbeat_interval_s
    offline_at = []
    shutdown = None

    def register_signal(sig, handler) -> None:
        nonlocal shutdown
        if sig == app.signal.SIGINT:
            shutdown = handler

    def wait(timeout: float) -> bool:
        nonlocal now
        if now == first_heartbeat:
            shutdown(app.signal.SIGINT, None)
        now = first_heartbeat
        return False

    def handle(event: SafetyEvent) -> None:
        if event.kind == EventKind.CAMERA_OFFLINE:
            offline_at.append(now)

    monkeypatch.setattr(app.Config, "from_file", lambda _: cfg)
    monkeypatch.setattr(app, "configure_logging", Mock())
    monkeypatch.setattr(app, "EventStore", Mock())
    monkeypatch.setattr(app, "AlarmManager", Mock(return_value=SimpleNamespace(
        handle=handle, purge_older_than=lambda cutoff_ts: None,
    )))
    monkeypatch.setattr(app, "RulesEngine", Mock())
    monkeypatch.setattr(app, "PersonDetector", Mock(return_value=Mock(available=True)))
    monkeypatch.setattr(app, "PPEMonitor", Mock())
    monkeypatch.setattr(CameraCapture, "start", CameraCapture._mark_online)
    monkeypatch.setattr(CameraCapture, "stop", Mock())
    monkeypatch.setattr(app.signal, "signal", register_signal)
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: 0.0))
    monkeypatch.setattr(app, "Event", Mock(return_value=Mock(wait=wait)))

    assert app.main([]) == 0
    assert offline_at == [first_heartbeat]


def _run_scripted_main(
    config: Config, monkeypatch: pytest.MonkeyPatch, script: list[str]
) -> tuple[list[tuple[int, EventKind]], list[tuple[str, HealthStatus]]]:
    """Roda `app.main` com um frame por item do script: "person", "error" ou "empty".

    Retorna os eventos, com o índice do frame em que ocorreram, e os status de
    saúde, rotulados com o item do script.
    """
    step = {"index": -1}
    handlers: dict = {}
    timeline: list[tuple[int, EventKind]] = []
    statuses: list[tuple[str, HealthStatus]] = []

    person = SimpleNamespace(boxes=[SimpleNamespace(
        id=_scalar(7), conf=_scalar(0.9),
        xyxy=[SimpleNamespace(tolist=lambda: [600.0, 300.0, 680.0, 600.0])],
    )])

    class ScriptedModel:
        def track(self, frame, **kwargs):
            outcome = script[step["index"]]
            if outcome == "error":
                raise ValueError("Invalid CUDA 'device=99' requested.")
            return [person] if outcome == "person" else []

    class ScriptedCapture:
        def __init__(self, cam_cfg, on_health_change, frame_ready=None) -> None:
            self._camera_id = cam_cfg.camera_id

        def start(self) -> None: ...
        def stop(self) -> None: ...

        def get_frame(self, timeout: float):
            step["index"] += 1
            if step["index"] >= len(script):
                handlers[app.signal.SIGINT](app.signal.SIGINT, None)
                return None
            return Frame(self._camera_id, np.zeros((720, 1280, 3), np.uint8),
                         time.monotonic())

    class RecordingHealthMonitor(HealthMonitor):
        def tick(self, *args, **kwargs):
            health = super().tick(*args, **kwargs)
            if 0 <= step["index"] < len(script):
                statuses.append((script[step["index"]], health.status))
            return health

    alarm = Mock()
    alarm.handle.side_effect = lambda event: timeline.append((step["index"], event.kind))
    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: config), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "DashboardServer", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "AlarmManager", lambda *args, **kwargs: alarm)
    monkeypatch.setattr(app, "HealthMonitor", RecordingHealthMonitor)
    monkeypatch.setattr(app, "CameraCapture", ScriptedCapture)
    monkeypatch.setattr(PersonDetector, "_load_model", lambda self, path: ScriptedModel())
    monkeypatch.setattr(app.signal, "signal", lambda sig, handler: handlers.update({sig: handler}))

    assert app.main(["--config", "unused.json", "--operation-active"]) == 0
    return [(i, kind) for i, kind in timeline if 0 <= i < len(script)], statuses


SAFETY_KINDS = (EventKind.INTRUSION_START, EventKind.INTRUSION_END, EventKind.MODEL_UNAVAILABLE)


def test_inference_failures_do_not_clear_intrusion(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pessoa entra, inferência falha por M frames, depois cena vazia real."""
    hysteresis = poc_config.rules.hysteresis_frames
    script = (
        ["person"] * poc_config.rules.confirmation_frames
        + ["error"] * hysteresis
        + ["empty"] * hysteresis
    )
    poc_config.health.heartbeat_interval_s = 0.0

    timeline, statuses = _run_scripted_main(poc_config, monkeypatch, script)

    safety = [(i, k) for i, k in timeline if k in SAFETY_KINDS]
    assert [(script[i], k) for i, k in safety] == [
        ("person", EventKind.INTRUSION_START),
        ("error", EventKind.MODEL_UNAVAILABLE),
        ("empty", EventKind.INTRUSION_END),
    ]
    assert safety[-1][0] == len(script) - 1
    assert {s for outcome, s in statuses if outcome == "error"} == {HealthStatus.FAILED}
    assert {s for outcome, s in statuses if outcome == "empty"} == {HealthStatus.OK}


def test_inference_failure_between_heartbeats_is_reported(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falha que se recupera antes do próximo heartbeat ainda gera MODEL_UNAVAILABLE."""
    poc_config.health.heartbeat_interval_s = 3600.0

    timeline, _ = _run_scripted_main(poc_config, monkeypatch, ["empty", "error", "empty"])

    assert (1, EventKind.MODEL_UNAVAILABLE) in timeline


@pytest.mark.parametrize("operation_active", [True, False])
def test_main_emits_operation_end_on_shutdown_only_when_active(
    poc_config: Config,
    monkeypatch: pytest.MonkeyPatch,
    operation_active: bool,
) -> None:
    """Encerrar app ativo emite OPERATION_END antes de fechar dashboard e banco."""
    events: list[str] = []
    store = Mock()
    store.close.side_effect = lambda: events.append("STORE_CLOSE")
    dashboard = Mock()
    dashboard.stop.side_effect = lambda: events.append("DASHBOARD_STOP")
    alarm = Mock()
    alarm.handle.side_effect = lambda event: (events.append(event.kind.value), len(events))[1]

    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: poc_config), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *args, **kwargs: store)
    monkeypatch.setattr(app, "DashboardServer", lambda *args, **kwargs: dashboard)
    monkeypatch.setattr(app, "AlarmManager", lambda *args, **kwargs: alarm)
    monkeypatch.setattr(app, "HealthMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "PersonDetector", lambda **kwargs: Mock(available=True))
    monkeypatch.setattr(app, "PPEMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "CameraCapture", lambda *args, **kwargs: Mock())

    def stop_before_loop(sig, handler) -> None:
        if sig == app.signal.SIGINT:
            handler(sig, None)

    monkeypatch.setattr(app.signal, "signal", stop_before_loop)

    argv = ["--config", "unused.json"]
    if operation_active:
        argv.append("--operation-active")

    assert app.main(argv) == 0

    if operation_active:
        assert "OPERATION_START" in events
        assert "OPERATION_END" in events
        assert events.index("OPERATION_END") < events.index("DASHBOARD_STOP")
        assert events.index("OPERATION_END") < events.index("STORE_CLOSE")
    else:
        assert "OPERATION_START" not in events
        assert "OPERATION_END" not in events


def test_main_emits_operation_end_if_interrupted_during_startup(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl+C durante carregamento do modelo ainda emite OPERATION_END e fecha recursos."""
    events: list[str] = []
    store = Mock()
    store.close.side_effect = lambda: events.append("STORE_CLOSE")
    dashboard = Mock()
    dashboard.stop.side_effect = lambda: events.append("DASHBOARD_STOP")
    alarm = Mock()
    alarm.handle.side_effect = lambda event: (events.append(event.kind.value), len(events))[1]

    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: poc_config), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *args, **kwargs: store)
    monkeypatch.setattr(app, "DashboardServer", lambda *args, **kwargs: dashboard)
    monkeypatch.setattr(app, "AlarmManager", lambda *args, **kwargs: alarm)
    monkeypatch.setattr(app, "HealthMonitor", lambda *args, **kwargs: Mock())

    def interrupt_detector(**kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(app, "PersonDetector", interrupt_detector)

    assert app.main(["--config", "unused.json", "--operation-active"]) == 0
    assert "OPERATION_START" in events
    assert "OPERATION_END" in events
    assert events.index("OPERATION_END") < events.index("DASHBOARD_STOP")
    assert events.index("OPERATION_END") < events.index("STORE_CLOSE")


@pytest.mark.parametrize("allow_toggle", [False, True])
def test_main_operation_toggle_opt_in_and_blocked_on_shutdown(
    poc_config: Config,
    monkeypatch: pytest.MonkeyPatch,
    allow_toggle: bool,
) -> None:
    """Controle de operacao no dashboard exige opt-in e recusa mutacoes apos shutdown."""
    poc_config.dashboard.enabled = True
    poc_config.dashboard.allow_operation_toggle = allow_toggle
    events: list[str] = []
    captured: dict[str, object] = {}

    store = Mock()
    store.close.side_effect = lambda: events.append("STORE_CLOSE")
    dashboard = Mock()

    def on_begin_shutdown() -> None:
        events.append("BEGIN_SHUTDOWN")
        setter = captured.get("set_operation_active")
        if callable(setter):
            with pytest.raises(RuntimeError):
                setter(True)

    dashboard.begin_shutdown.side_effect = on_begin_shutdown
    dashboard.stop.side_effect = lambda: events.append("DASHBOARD_STOP")
    alarm = Mock()
    alarm.handle.side_effect = lambda event: (events.append(event.kind.value), len(events))[1]

    def fake_dashboard(*args, **kwargs):
        captured["set_operation_active"] = kwargs.get("set_operation_active")
        return dashboard

    def stop_before_loop(sig, handler) -> None:
        if sig == app.signal.SIGINT:
            handler(sig, None)

    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: poc_config), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *args, **kwargs: store)
    monkeypatch.setattr(app, "DashboardServer", fake_dashboard)
    monkeypatch.setattr(app, "AlarmManager", lambda *args, **kwargs: alarm)
    monkeypatch.setattr(app, "HealthMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "PersonDetector", lambda **kwargs: Mock(available=True))
    monkeypatch.setattr(app, "PPEMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "CameraCapture", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app.signal, "signal", stop_before_loop)

    assert app.main(["--config", "unused.json", "--operation-active"]) == 0
    assert events.index("BEGIN_SHUTDOWN") < events.index("OPERATION_END")
    assert events.index("OPERATION_END") < events.index("DASHBOARD_STOP")

    setter = captured["set_operation_active"]
    if allow_toggle:
        assert callable(setter)
        with pytest.raises(RuntimeError):
            setter(True)
    else:
        assert setter is None


def test_demo_profile_opts_in_to_operation_toggle_while_default_stays_disabled() -> None:
    assert Config.from_file("config/demo.json").dashboard.allow_operation_toggle is True
    assert Config.from_file("config/example.json").dashboard.allow_operation_toggle is False


def test_main_keeps_camera_offline_after_eof_when_draining_queued_frames(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consumir frames enfileirados apos EOF nao pode remarcar a camera como online."""
    import cv2

    clip = tmp_path / "three_frames.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), 15, (64, 32))
    assert writer.isOpened()
    try:
        for _ in range(3):
            writer.write(np.zeros((32, 64, 3), dtype=np.uint8))
    finally:
        writer.release()

    cfg = Config(
        cameras=[CameraConfig(camera_id="cam_0", source=str(clip), loop=False)],
        zones=[],
    )
    cfg.dashboard.enabled = True
    cfg.alarm.artifacts_dir = str(tmp_path / "artifacts")
    cfg.dashboard.db_path = str(tmp_path / "artifacts" / "events.db")

    events: list[EventKind] = []
    observed_healths: dict[str, object] = {}
    captures_created: list[CameraCapture] = []
    shutdown = None
    drained_frames = 0

    def register_signal(sig, handler) -> None:
        nonlocal shutdown
        if sig == app.signal.SIGINT:
            shutdown = handler

    def make_capture(cam_cfg, **kwargs) -> CameraCapture:
        cap = CameraCapture(cam_cfg, **kwargs)
        captures_created.append(cap)
        return cap

    def fake_dashboard(*args, **kwargs):
        observed_healths["camera_healths"] = kwargs["camera_healths"]
        return Mock()

    def detect(image, camera_id: str) -> list:
        nonlocal drained_frames
        drained_frames += 1
        return []

    def wait_after_drain(timeout: float) -> bool:
        if captures_created and captures_created[0].finished and drained_frames >= 3:
            assert shutdown is not None
            shutdown(app.signal.SIGINT, None)
        return False

    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: cfg), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "DashboardServer", fake_dashboard)
    monkeypatch.setattr(
        app,
        "AlarmManager",
        lambda *args, **kwargs: SimpleNamespace(
            handle=lambda ev: (events.append(ev.kind), len(events))[1],
            purge_older_than=lambda cutoff_ts: None,
        ),
    )
    monkeypatch.setattr(app, "HealthMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(
        app, "PersonDetector", lambda **kwargs: Mock(available=True, detect=detect)
    )
    monkeypatch.setattr(app, "PPEMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "CameraCapture", make_capture)
    monkeypatch.setattr(app.signal, "signal", register_signal)

    orig_start = CameraCapture.start

    def start_and_wait_eof(self: CameraCapture) -> None:
        orig_start(self)
        self._thread.join(timeout=3)
        assert self.finished is True

    monkeypatch.setattr(CameraCapture, "start", start_and_wait_eof)
    monkeypatch.setattr(app, "Event", lambda: SimpleNamespace(
        set=lambda: None, clear=lambda: None, wait=wait_after_drain
    ))

    assert app.main(["--config", "unused.json"]) == 0
    assert drained_frames == 3
    assert events.count(EventKind.STREAM_LOST) == 1
    assert observed_healths["camera_healths"]["cam_0"].online is False


def test_slow_multicamera_round_robin_does_not_emit_false_camera_offline(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Câmeras que acabaram de concluir um frame no ciclo não devem emitir CAMERA_OFFLINE."""
    cfg = poc_config
    cfg.zones = []
    cfg.cameras = [
        CameraConfig(camera_id=f"cam_{i}", source=f"cam_{i}.mp4") for i in range(4)
    ]
    cfg.health.camera_timeout_s = 0.25
    cfg.health.heartbeat_interval_s = 0.0

    handlers: dict[int, object] = {}
    events: list[EventKind] = []
    cycles = {"count": 0}

    class FakeCapture:
        def __init__(self, cam_cfg: CameraConfig, on_health_change, frame_ready=None) -> None:
            self.cfg = cam_cfg
            self.health = CameraHealth(
                camera_id=cam_cfg.camera_id,
                online=True,
                last_frame_ts=time.monotonic(),
                online_since=time.monotonic(),
            )
            self._served = 0

        def start(self) -> None: ...
        def stop(self) -> None: ...

        def mark_frame_consumed(self, timestamp: float) -> None:
            self.health.last_frame_ts = max(self.health.last_frame_ts, timestamp, time.monotonic())
            self.health.online = True

        def get_frame(self, timeout: float):
            if self._served >= 1:
                cycles["count"] += 1
                if cycles["count"] >= 4:
                    handlers[app.signal.SIGINT](app.signal.SIGINT, None)
                return None
            self._served += 1
            return Frame(self.cfg.camera_id, np.zeros((32, 32, 3), np.uint8), time.monotonic())

    def slow_detect(frame, camera_id):
        # 4 * 0.09s = 0.36s > camera_timeout_s (0.25s)
        time.sleep(0.09)
        return []

    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: cfg), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "DashboardServer", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(
        app,
        "AlarmManager",
        lambda *args, **kwargs: SimpleNamespace(
            handle=lambda ev: (events.append(ev.kind), len(events))[1],
            purge_older_than=lambda cutoff_ts: None,
        ),
    )
    monkeypatch.setattr(
        app, "PersonDetector", lambda **kwargs: Mock(available=True, detect=slow_detect)
    )
    monkeypatch.setattr(app, "PPEMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "CameraCapture", FakeCapture)
    monkeypatch.setattr(app.signal, "signal", lambda sig, h: handlers.update({sig: h}))

    assert app.main(["--config", "unused.json"]) == 0
    assert EventKind.CAMERA_OFFLINE not in events


def _scalar(value: float) -> SimpleNamespace:
    """Imita um tensor escalar do ultralytics (`.item()`)."""
    return SimpleNamespace(item=lambda: value)
