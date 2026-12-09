"""
Ponto de entrada do Munck Safety System — Fase 2.

Fase 1: detecção de intrusão, motor de regras, health monitor.
Fase 2: detecção de EPI, monitor de conformidade, dashboard HTTP, SQLite.

Uso:
    python -m munck_safety.app --config config/example.json
    python -m munck_safety.app --config config/example.json --operation-active --show-preview
"""
from __future__ import annotations

import argparse
import signal
import sqlite3
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock

from munck_safety.alarm import AlarmManager, prepare_evidence_dir
from munck_safety.camera import CameraCapture, Frame
from munck_safety.config import CameraConfig, Config
from munck_safety.dashboard import DashboardServer, EventStore
from munck_safety.detector import PersonDetector
from munck_safety.logging_cfg import configure_logging, get_logger
from munck_safety.models import (
    BGRFrame,
    CameraHealth,
    Detection,
    EventKind,
    SafetyEvent,
    Severity,
    Zone,
)
from munck_safety.ppe import PPEDetector, PPEMonitor
from munck_safety.rules import RulesEngine
from munck_safety.rules.zone_editor import ZoneEditor
from munck_safety.utils import HealthMonitor

log = get_logger(__name__)

_EVENT_DB_FILENAME = "events.db"
_EMPTY_EVIDENCE_DIR_ERROR = "--evidence-dir não pode ser vazio."
_IDLE_WAIT_TIMEOUT_S = 0.25


def _normalize_evidence_dir(value: str) -> str:
    directory = value.strip()
    if not directory:
        raise ValueError(_EMPTY_EVIDENCE_DIR_ERROR)
    return directory


def _parse_evidence_dir(value: str) -> str:
    try:
        return _normalize_evidence_dir(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Munck Safety System — Fase 2")
    p.add_argument("--config", default="config/example.json")
    p.add_argument("--source", default=None,
                   help="Sobrescreve source da camera 0")
    p.add_argument("--evidence-dir", default=None,
                   type=_parse_evidence_dir,
                   help="Sobrescreve o diretorio de snapshots, eventos e banco SQLite")
    p.add_argument("--operation-active", action="store_true")
    p.add_argument("--show-preview", action="store_true")
    return p.parse_args(argv)


def _configure_evidence_dir(cfg: Config, evidence_dir: str | None) -> None:
    """Override artifact storage in place; place the SQLite DB under the same directory."""
    if evidence_dir is None:
        return
    evidence_dir = _normalize_evidence_dir(evidence_dir)
    directory = Path(evidence_dir)
    cfg.alarm.artifacts_dir = str(directory)
    cfg.dashboard.db_path = str(directory / _EVENT_DB_FILENAME)


def main(argv=None) -> int:
    args = _parse_args(argv)
    cfg = Config.from_file(args.config)
    _configure_evidence_dir(cfg, args.evidence_dir)
    configure_logging(cfg.log_level)

    if args.source is not None and cfg.cameras:
        cfg.cameras[0] = CameraConfig(
            **{**cfg.cameras[0].model_dump(), "source": args.source}
        )

    log.info("system_starting", cameras=len(cfg.cameras), zones=len(cfg.zones),
             ppe_zones=len(cfg.ppe_zones))

    # --- Persistência e Dashboard ---
    # A pasta é validada (sem link, 0700) antes de o SQLite abrir qualquer arquivo nela.
    artifacts, _ = prepare_evidence_dir(cfg.alarm.artifacts_dir)
    cfg.alarm.artifacts_dir = str(artifacts)
    store = EventStore(cfg.dashboard.db_path, cfg.dashboard.retention_days)

    camera_healths = {
        cam.camera_id: CameraHealth(camera_id=cam.camera_id, online=False, last_frame_ts=0.0)
        for cam in cfg.cameras
    }
    # Purge antes do listener: conteúdo vencido nunca chega a ser servido.
    alarm = AlarmManager(cfg.alarm, store=store)
    _purge_expired(store, alarm, cfg.dashboard.retention_days)

    dashboard: DashboardServer | None = None

    def _alarm_handle_with_sse(event: SafetyEvent) -> None:
        event_id = alarm.handle(event)
        if dashboard is not None:
            with suppress(Exception):
                dashboard.push_event({
                    "id": event_id,
                    "ts": datetime.now(tz=timezone.utc).isoformat(),
                    "kind": event.kind.value,
                    "severity": event.severity.value,
                    "camera_id": event.camera_id,
                    "track_id": event.track_id,
                    "zone_id": event.zone_id,
                    "message": event.message,
                })

    # --- Motor de regras de intrusão ---
    engine = RulesEngine(cfg.rules, cfg.zones, on_event=_alarm_handle_with_sse)
    op_lock = Lock()
    shutting_down = False

    def _get_operation_active() -> bool:
        return engine.operation_active

    def _set_operation_active(active: bool) -> bool:
        with op_lock:
            if shutting_down:
                raise RuntimeError("Server shutting down")
            engine.operation_active = active
            return engine.operation_active

    captures: list[CameraCapture] = []
    try:
        zone_editor = ZoneEditor(cfg, Path(args.config), artifacts, engine)
        zone_frames: dict[str, BGRFrame] = {}
        zone_frames_lock = Lock()

        def _get_zone_frame(camera_id: str) -> bytes | None:
            import cv2

            with zone_frames_lock:
                image = zone_frames.get(camera_id)
            if image is None:
                return None
            ok, jpeg = cv2.imencode(".jpg", image)
            return jpeg.tobytes() if ok else None

        health_monitor = HealthMonitor(
            cfg.health, cfg.alarm, on_event=_alarm_handle_with_sse,
            started_at=time.monotonic(),
        )
        engine.operation_active = args.operation_active

        detector: PersonDetector | None = None

        def _get_model_available() -> bool:
            return True if detector is None else bool(detector.available)

        if cfg.dashboard.enabled:
            dashboard = DashboardServer(
                store, cfg.dashboard, cfg.alarm.artifacts_dir,
                camera_healths=camera_healths, health_cfg=cfg.health,
                get_operation_active=_get_operation_active,
                set_operation_active=(
                    _set_operation_active if cfg.dashboard.allow_operation_toggle else None
                ),
                get_active_alerts=engine.active_alerts,
                get_model_available=_get_model_available,
                zone_editor=zone_editor if cfg.dashboard.zone_editor_enabled else None,
                zone_frame=_get_zone_frame if cfg.dashboard.zone_editor_enabled else None,
            )
            dashboard.start()

        # --- Detector de pessoas ---
        detector = PersonDetector(
            model_path=cfg.detector.model_path,
            confidence=cfg.detector.confidence_threshold,
            iou=cfg.detector.iou_threshold,
            device=cfg.detector.device,
        )
        if not detector.available:
            _alarm_handle_with_sse(SafetyEvent(
                kind=EventKind.MODEL_UNAVAILABLE, severity=Severity.CRITICAL,
                camera_id=None, track_id=None, zone_id=None,
                message="Modelo de pessoas nao carregado na inicializacao.",
            ))

        # --- Detector de EPI ---
        ppe_detector = PPEDetector(
            model_path=cfg.ppe_detector.model_path,
            confidence=cfg.ppe_detector.confidence_threshold,
            device=cfg.ppe_detector.device,
        ) if cfg.ppe_detector.enabled else None

        # --- Monitor de EPI ---
        ppe_monitor = PPEMonitor(cfg.ppe_zones, on_event=_alarm_handle_with_sse)

        # --- Câmeras ---
        frame_ready = Event()

        def on_health(h: CameraHealth) -> None:
            camera_healths[h.camera_id] = h
            if not h.online:
                _alarm_handle_with_sse(SafetyEvent(
                    kind=EventKind.STREAM_LOST, severity=Severity.WARNING,
                    camera_id=h.camera_id, track_id=None, zone_id=None,
                    message=f"Stream da camera {h.camera_id} perdido.",
                ))

        for cam_cfg in cfg.cameras:
            cap = CameraCapture(cam_cfg, on_health_change=on_health, frame_ready=frame_ready)
            captures.append(cap)
            cap.start()

        _alarm_handle_with_sse(SafetyEvent(
            kind=EventKind.SYSTEM_READY, severity=Severity.INFO,
            camera_id=None, track_id=None, zone_id=None,
            message="Sistema inicializado e monitorando.",
        ))

        _running = True

        def _shutdown(sig: int, frame: object) -> None:
            nonlocal _running
            log.info("shutdown_requested", signal=sig)
            _running = False

        signal.signal(signal.SIGINT, _shutdown)
        signal.signal(signal.SIGTERM, _shutdown)

        last_health_tick = time.monotonic()
        last_purge_ts = time.monotonic()
        PURGE_INTERVAL_S = 3600.0  # purge de evidências antigas a cada hora

        # Mapa de zonas por câmera para o EPI monitor
        cam_to_zones: dict[str, list[str]] = {}
        for z in cfg.zones:
            cam_to_zones.setdefault(z.camera_id, []).append(z.zone_id)

        while _running:
            frame_ready.clear()
            processed_frame = False
            inference_failed = False
            processed_caps: list[tuple[CameraCapture, float]] = []
            for cap in captures:
                frame = cap.get_frame(timeout=0)
                if frame is None:
                    continue
                processed_frame = True

                if hasattr(cap, "mark_frame_consumed"):
                    cap.mark_frame_consumed(frame.timestamp)
                    camera_healths[frame.camera_id] = cap.health
                else:
                    h = camera_healths[frame.camera_id]
                    h.last_frame_ts = frame.timestamp
                    h.online = True

                # --- Detecção de pessoas ---
                detections = detector.detect(frame.image, frame.camera_id)

                # --- Motor de intrusão ---
                # Falha de inferência não é cena vazia: não conta para a
                # histerese de saída nem encerra intrusões ativas.
                if detections is None:
                    inference_failed = True
                    detections, occupancy = [], {}
                else:
                    occupancy = engine.process(
                        detections, frame.camera_id, frame=frame.image
                    )

                # --- Envia frame processado ao dashboard (MJPEG) ---
                zones = (
                    engine.zones_for_camera(frame.camera_id)
                    if dashboard or args.show_preview else []
                )
                if dashboard:
                    if cfg.dashboard.zone_editor_enabled:
                        with zone_frames_lock:
                            zone_frames[frame.camera_id] = frame.image
                    _push_frame_to_dashboard(
                        dashboard, frame.image, frame.camera_id, detections, zones
                    )

                # Atualiza o relógio da captura após a inferência e publicação do frame,
                # evitando penalizar a 1ª câmera pelo tempo de inferência dela própria.
                if hasattr(cap, "mark_frame_consumed"):
                    cap.mark_frame_consumed(frame.timestamp)
                    camera_healths[frame.camera_id] = cap.health
                    processed_caps.append((cap, frame.timestamp))

                # --- Detecção e monitoramento de EPI ---
                if ppe_detector is not None and detections:
                    ppe_results = ppe_detector.detect(
                        frame.image, detections, frame.camera_id
                    )
                    for zone_id in cam_to_zones.get(frame.camera_id, []):
                        ppe_monitor.process(
                            ppe_results, zone_id, frame.camera_id, frame=frame.image,
                            track_ids=occupancy.get(zone_id, set()),
                        )

                # --- Preview ---
                if args.show_preview:
                    _render_preview(frame, detections, zones)

            # Câmeras que acabaram de concluir um frame neste ciclo não devem sofrer
            # timeout por terem aguardado a inferência sequencial das demais câmeras.
            for cap, frame_ts in processed_caps:
                cap.mark_frame_consumed(frame_ts)
                camera_healths[cap.cfg.camera_id] = cap.health

            now = time.monotonic()

            # Health tick periódico, e imediato em falha de inferência (que pode
            # se recuperar antes do próximo intervalo sem ter sido reportada)
            # sem adiar o próximo tick periódico.
            health_due = now - last_health_tick >= cfg.health.heartbeat_interval_s
            if health_due:
                last_health_tick = now
            if health_due or inference_failed:
                health_monitor.tick(
                    list(camera_healths.values()),
                    model_available=detector.available,
                    now=now,
                )

            # Purge periódico
            if now - last_purge_ts >= PURGE_INTERVAL_S:
                last_purge_ts = now
                _purge_expired(store, alarm, cfg.dashboard.retention_days)

            if not processed_frame:
                frame_ready.wait(timeout=_IDLE_WAIT_TIMEOUT_S)

    except KeyboardInterrupt:
        log.info("shutdown_requested", signal="KeyboardInterrupt")
    finally:
        log.info("shutting_down")
        with op_lock:
            shutting_down = True
        if dashboard and hasattr(dashboard, "begin_shutdown"):
            dashboard.begin_shutdown()
        for cap in captures:
            cap.stop()
        engine.operation_active = False
        if dashboard:
            dashboard.stop()
        store.close()
        if args.show_preview:
            try:
                import cv2  # type: ignore[import-untyped]
                cv2.destroyAllWindows()
            except Exception:
                pass

    log.info("system_stopped")
    return 0


def _purge_expired(store: EventStore, alarm: AlarmManager, retention_days: int) -> None:
    """Aplica a mesma retenção ao SQLite, aos snapshots e ao JSONL."""
    cutoff_ts = time.time() - retention_days * 86400
    pending_snapshots = alarm.purge_older_than(cutoff_ts)
    try:
        store.purge_old(cutoff_ts, pending_snapshots=pending_snapshots)
    except sqlite3.Error as exc:
        log.warning("event_purge_failed", error=type(exc).__name__)


def _push_frame_to_dashboard(
    dashboard: DashboardServer,
    image: BGRFrame,
    camera_id: str,
    detections: list[Detection],
    zones: list[Zone],
) -> None:
    """Codifica frame com anotações como JPEG e envia ao dashboard para MJPEG."""
    try:
        import cv2
        import numpy as np
        img = image.copy()
        h, w = img.shape[:2]
        for det in detections:
            if det.camera_id != camera_id:
                continue
            x1, y1 = int(det.bbox.x1 * w), int(det.bbox.y1 * h)
            x2, y2 = int(det.bbox.x2 * w), int(det.bbox.y2 * h)
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 0), 2)
            cv2.putText(img, f"#{det.track_id}", (x1, y1 - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
        for z in zones:
            pts = np.array([(int(x * w), int(y * h)) for x, y in z.points], np.int32)
            cv2.polylines(img, [pts], True, (0, 120, 255), 2)
        ret, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ret:
            dashboard.push_frame(camera_id, buf.tobytes())
    except Exception:
        pass


def _render_preview(frame: Frame, detections: list[Detection], zones: list[Zone]) -> None:
    try:
        import cv2  # type: ignore[import-untyped]
        import numpy as np

        from munck_safety.camera.capture import Frame as CamFrame

        if not isinstance(frame, CamFrame):
            return
        img = frame.image.copy()
        h, w = img.shape[:2]

        for det in detections:
            if det.camera_id != frame.camera_id:
                continue
            x1, y1 = int(det.bbox.x1 * w), int(det.bbox.y1 * h)
            x2, y2 = int(det.bbox.x2 * w), int(det.bbox.y2 * h)
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 0), 2)
            cv2.putText(img, f"#{det.track_id} {det.confidence:.2f}",
                        (x1, y1 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
            cv2.circle(img, (int(det.bbox.foot_x * w), int(det.bbox.foot_y * h)),
                       5, (0, 0, 255), -1)

        for z in zones:
            pts = np.array([(int(x * w), int(y * h)) for x, y in z.points], np.int32)
            cv2.polylines(img, [pts], True, (255, 0, 0), 2)
            cx = int(sum(x for x, _ in z.points) / len(z.points) * w)
            cy = int(sum(y for _, y in z.points) / len(z.points) * h)
            cv2.putText(img, z.label, (cx, cy), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 0, 0), 2)

        cv2.imshow(f"Munck Safety — {frame.camera_id}", img)
        cv2.waitKey(1)
    except Exception as exc:
        log.warning("preview_error", error=str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
