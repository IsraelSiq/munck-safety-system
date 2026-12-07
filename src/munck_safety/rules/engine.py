"""
Motor de regras de segurança — Fase 1.

Separa completamente a IA (detector) da lógica de segurança.
O detector informa o que vê; o motor decide o que fazer.

Mecanismos:
  1. Teste de ponto dos pés dentro de zona poligonal (Shapely).
  2. Confirmação temporal: N frames consecutivos antes de disparar.
  3. Cooldown: evita flooding do mesmo track_id.
  4. Histerese: M frames fora da zona antes de encerrar evento.
  5. Estado de operação: intrusão só é relevante com operação ativa.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from shapely.geometry import Point, Polygon

from munck_safety.config import RulesConfig, ZoneConfig
from munck_safety.logging_cfg import get_logger
from munck_safety.models import (
    BGRFrame,
    Detection,
    EventKind,
    SafetyEvent,
    Severity,
    Zone,
    ZoneLevel,
)

log = get_logger(__name__)

EventCallback = Callable[[SafetyEvent], None]


@dataclass(slots=True)
class _TrackState:
    track_id: int
    zone_id: str
    last_seen_ts: float
    confirm_count: int = 0
    outside_count: int = 0
    active: bool = False
    last_event_ts: float | None = None


# Tempo sem ver um track (sem intrusao ativa) antes de descartar seu estado.
STATE_TTL_S = 60.0


class RulesEngine:
    """Motor de regras determinístico e testável."""

    def __init__(
        self,
        cfg: RulesConfig,
        zones: list[ZoneConfig],
        on_event: EventCallback | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cfg = cfg
        self._on_event = on_event
        self._clock = clock
        self._zones: list[Zone] = self._build_zones(zones)
        self._polygons: dict[str, Polygon] = {
            z.zone_id: Polygon(z.points) for z in self._zones
        }
        # zone_id -> {track_id -> estado}
        self._states: dict[str, dict[int, _TrackState]] = {
            z.zone_id: {} for z in self._zones
        }
        self._lock = threading.RLock()
        self._operation_active: bool = False

    @property
    def operation_active(self) -> bool:
        with self._lock:
            return self._operation_active

    def zones_for_camera(self, camera_id: str) -> list[Zone]:
        with self._lock:
            return [zone for zone in self._zones if zone.camera_id == camera_id]

    def replace_zone(self, cfg: ZoneConfig) -> None:
        zone, = self._build_zones([cfg])
        polygon = Polygon(zone.points)
        with self._lock:
            for index, previous in enumerate(self._zones):
                if previous.zone_id == zone.zone_id:
                    if previous.camera_id != zone.camera_id or previous.level != zone.level:
                        raise ValueError("Não é possível mudar a câmera ou o nível da zona.")
                    self._zones[index] = zone
                    break
            else:
                self._zones.append(zone)
            self._polygons[zone.zone_id] = polygon
            for state in self._states.setdefault(zone.zone_id, {}).values():
                state.confirm_count = 0
                state.outside_count = 0

    def active_alerts(self) -> list[dict[str, object]]:
        """Retorna snapshot dos alertas N1/N2 ativos no momento."""
        with self._lock:
            if not self._operation_active:
                return []
            zones_by_id = {z.zone_id: z for z in self._zones}
            alerts: list[dict[str, object]] = []
            for zone_id, zone_states in self._states.items():
                zone = zones_by_id.get(zone_id)
                if zone is None:
                    continue
                kind = (
                    EventKind.INTRUSION_START.value
                    if zone.level == ZoneLevel.CRITICAL
                    else EventKind.ATTENTION_START.value
                )
                for tid, state in zone_states.items():
                    if state.active:
                        alerts.append({
                            "kind": kind,
                            "level": zone.level.value,
                            "camera_id": zone.camera_id,
                            "zone_id": zone_id,
                            "track_id": tid,
                        })
            return alerts

    @operation_active.setter
    def operation_active(self, value: bool) -> None:
        with self._lock:
            if value != self._operation_active:
                self._operation_active = value
                kind = EventKind.OPERATION_START if value else EventKind.OPERATION_END
                self._emit(SafetyEvent(
                    kind=kind, severity=Severity.INFO,
                    camera_id=None, track_id=None, zone_id=None,
                    message="Operacao iniciada." if value else "Operacao encerrada.",
                ))
                if not value:
                    for event in self._clear_all_active():
                        self._emit(event)

    def process(
        self,
        detections: list[Detection],
        camera_id: str,
        frame: BGRFrame | None = None,
    ) -> dict[str, set[int]]:
        """
        Processa detecções de um frame de uma câmera.

        Deve ser chamado a cada frame mesmo se detections estiver vazio.
        Retorna {zone_id: track_ids dentro da zona} para reuso por outros
        monitores (EPI), evitando recalcular a geometria.
        """
        events: list[SafetyEvent] = []
        with self._lock:
            if not self._operation_active:
                return {}

            relevant_zones = [z for z in self._zones if z.camera_id == camera_id]
            if not relevant_zones:
                return {}

            now = self._clock()
            occupancy: dict[str, set[int]] = {}

            for zone in relevant_zones:
                poly = self._polygons[zone.zone_id]
                tracks_in_zone = {
                    d.track_id
                    for d in detections
                    if d.camera_id == camera_id and self._foot_in_zone(d, poly)
                }

                occupancy[zone.zone_id] = tracks_in_zone
                zone_states = self._states.setdefault(zone.zone_id, {})

                for tid, state in list(zone_states.items()):
                    if tid in tracks_in_zone:
                        continue
                    event = self._handle_exit(state, zone, camera_id, frame)
                    if event is not None:
                        events.append(event)
                    if not state.active and now - state.last_seen_ts > STATE_TTL_S:
                        del zone_states[tid]

                for tid in tracks_in_zone:
                    state = zone_states.get(tid)
                    if state is None:
                        state = _TrackState(track_id=tid, zone_id=zone.zone_id, last_seen_ts=now)
                        zone_states[tid] = state
                    state.last_seen_ts = now
                    event = self._handle_entry(state, zone, camera_id, frame, now)
                    if event is not None:
                        events.append(event)

            for event in events:
                self._emit(event)
            return occupancy

    def _handle_entry(
        self,
        state: _TrackState,
        zone: Zone,
        camera_id: str,
        frame: BGRFrame | None,
        now: float,
    ) -> SafetyEvent | None:
        state.outside_count = 0
        state.confirm_count += 1
        if state.active:
            return None
        if state.confirm_count >= self._cfg.confirmation_frames:
            if state.last_event_ts is not None and now - state.last_event_ts < self._cfg.cooldown_s:
                return None
            state.active = True
            state.last_event_ts = now

            if zone.level == ZoneLevel.CRITICAL:
                kind     = EventKind.INTRUSION_START
                severity = Severity.CRITICAL
                msg = (
                    f"PERIGO IMINENTE: pessoa #{state.track_id} "
                    f"na zona critica '{zone.label}' (camera {camera_id})."
                )
            else:  # ATTENTION
                kind     = EventKind.ATTENTION_START
                severity = Severity.WARNING
                msg = (
                    f"Atencao: pessoa #{state.track_id} "
                    f"na zona de monitoramento '{zone.label}' (camera {camera_id})."
                )

            return SafetyEvent(
                kind=kind, severity=severity,
                camera_id=camera_id,
                track_id=state.track_id,
                zone_id=zone.zone_id,
                message=msg,
                frame=frame,
            )
        return None

    def _handle_exit(
        self,
        state: _TrackState,
        zone: Zone,
        camera_id: str,
        frame: BGRFrame | None,
    ) -> SafetyEvent | None:
        state.confirm_count = 0
        if not state.active:
            return None
        state.outside_count += 1
        if state.outside_count >= self._cfg.hysteresis_frames:
            state.active = False
            state.outside_count = 0

            if zone.level == ZoneLevel.CRITICAL:
                kind = EventKind.INTRUSION_END
                msg  = (
                    f"Perigo encerrado: pessoa #{state.track_id} "
                    f"saiu da zona critica '{zone.label}' (camera {camera_id})."
                )
            else:
                kind = EventKind.ATTENTION_END
                msg  = (
                    f"Atencao encerrada: pessoa #{state.track_id} "
                    f"saiu da zona '{zone.label}' (camera {camera_id})."
                )

            return SafetyEvent(
                kind=kind, severity=Severity.INFO,
                camera_id=camera_id,
                track_id=state.track_id,
                zone_id=zone.zone_id,
                message=msg,
                frame=frame,
            )
        return None

    def _clear_all_active(self) -> list[SafetyEvent]:
        """Encerra alertas abertos ao fim da operacao, emitindo *_END por nivel."""
        events: list[SafetyEvent] = []
        zones_by_id = {z.zone_id: z for z in self._zones}
        for zone_id, zone_states in self._states.items():
            zone = zones_by_id.get(zone_id)
            for state in zone_states.values():
                if state.active and zone is not None:
                    if zone.level == ZoneLevel.CRITICAL:
                        kind = EventKind.INTRUSION_END
                        msg = (
                            f"Intrusao encerrada: operacao finalizada com pessoa "
                            f"#{state.track_id} na zona '{zone.label}'."
                        )
                    else:
                        kind = EventKind.ATTENTION_END
                        msg = (
                            f"Atencao encerrada: operacao finalizada com pessoa "
                            f"#{state.track_id} na zona '{zone.label}'."
                        )
                    events.append(SafetyEvent(
                        kind=kind,
                        severity=Severity.INFO,
                        camera_id=zone.camera_id,
                        track_id=state.track_id,
                        zone_id=zone_id,
                        message=msg,
                    ))
                state.active = False
                state.confirm_count = 0
                state.outside_count = 0
        return events

    @staticmethod
    def _foot_in_zone(det: Detection, poly: Polygon) -> bool:
        fx, fy = det.foot_point()
        return bool(poly.contains(Point(fx, fy)))

    def _emit(self, event: SafetyEvent) -> None:
        log.info(
            "safety_event", kind=event.kind.value, severity=event.severity.value,
            camera_id=event.camera_id, track_id=event.track_id,
            zone_id=event.zone_id, message=event.message,
        )
        if self._on_event:
            try:
                self._on_event(event)
            except Exception as exc:
                log.exception("event_callback_error", error=str(exc))

    @staticmethod
    def _build_zones(cfgs: list[ZoneConfig]) -> list[Zone]:
        zones = []
        for z in cfgs:
            points = tuple((p.x, p.y) for p in z.points)
            level  = ZoneLevel.ATTENTION if z.level == "attention" else ZoneLevel.CRITICAL
            zones.append(Zone(
                zone_id=z.zone_id, camera_id=z.camera_id,
                points=points, label=z.label, level=level,
            ))
        return zones
