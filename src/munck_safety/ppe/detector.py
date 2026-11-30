"""Detecção de EPI por pessoa rastreada usando pesos YOLO especializados."""
from __future__ import annotations

import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, cast

from munck_safety.logging_cfg import get_logger
from munck_safety.models import BGRFrame, BoundingBox, Detection, PPEDetection, PPEItem

if TYPE_CHECKING:
    from ultralytics import YOLO
    from ultralytics.engine.results import Boxes, Results

log = get_logger(__name__)

_NAME_TO_PPE = {
    **{item.value.lower(): (item, True) for item in PPEItem},
    **{f"no_{item.value.lower()}": (item, False) for item in PPEItem},
}


class PPEDetector:
    """
    Detecta EPIs para cada pessoa rastreada num frame.

    Associa cada item à pessoa que contém a maior fração da caixa de EPI.
    """

    def __init__(
        self,
        model_path: str = "yolo11n-ppe.pt",
        confidence: float = 0.40,
        device: str = "cpu",
    ) -> None:
        self._conf = confidence
        self._device = device
        self._class_to_ppe: dict[int, tuple[PPEItem, bool]] = {}
        self._model = self._load_model(model_path)
        self._explicit_absence = any(not present for _, present in self._class_to_ppe.values())

    @property
    def available(self) -> bool:
        return self._model is not None

    def detect(
        self,
        frame: BGRFrame,
        person_detections: list[Detection],
        camera_id: str,
    ) -> list[PPEDetection]:
        """
        Retorna uma PPEDetection por pessoa presente no frame.

        Nunca lança exceção. Se o modelo falhar, retorna lista com
        PPEDetection(detected=frozenset()) para cada track — o monitor
        trata como inconclusivo.
        """
        people = [det for det in person_detections if det.camera_id == camera_id]
        if not people:
            return []

        if self._model is not None:
            try:
                return self._run(frame, people, camera_id)
            except Exception as exc:
                log.exception("ppe_detection_error", camera_id=camera_id, error=str(exc))

        return [
            PPEDetection(
                camera_id=camera_id,
                track_id=det.track_id,
                detected=frozenset(),
                confidence={},
                absent=frozenset() if self._explicit_absence else None,
            )
            for det in people
        ]

    def _run(
        self,
        frame: BGRFrame,
        person_detections: list[Detection],
        camera_id: str,
    ) -> list[PPEDetection]:
        h, w = frame.shape[:2]
        ts = time.monotonic()

        results = cast("YOLO", self._model)(
            frame, conf=self._conf, device=self._device, verbose=False
        )

        observations: dict[int, dict[tuple[PPEItem, bool], float]] = {
            det.track_id: {} for det in person_detections
        }
        for result in cast("Iterable[Results]", results):
            if result.boxes is None:
                continue
            for box in cast("Iterable[Boxes]", result.boxes):
                cls_id = int(box.cls[0].item())
                label = self._class_to_ppe.get(cls_id)
                if label is None:
                    continue
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                ppe_bbox = BoundingBox(x1=x1/w, y1=y1/h, x2=x2/w, y2=y2/h)
                coverage, _, track_id = max(
                    (
                        _item_coverage(det.bbox, ppe_bbox),
                        -abs(det.bbox.cx - ppe_bbox.cx),
                        det.track_id,
                    )
                    for det in person_detections
                )
                if coverage > 0.5:
                    items = observations[track_id]
                    items[label] = max(items.get(label, 0.0), float(box.conf[0].item()))

        result_list: list[PPEDetection] = []
        for det in person_detections:
            items = observations[det.track_id]
            evidence = {
                (item, present): conf
                for (item, present), conf in items.items()
                if (item, not present) not in items
            }
            result_list.append(PPEDetection(
                camera_id=camera_id,
                track_id=det.track_id,
                detected=frozenset(item for item, present in evidence if present),
                confidence={item.value: conf for (item, _), conf in evidence.items()},
                timestamp=ts,
                absent=(
                    frozenset(item for item, present in evidence if not present)
                    if self._explicit_absence else None
                ),
            ))

        return result_list

    def _load_model(self, model_path: str) -> YOLO | None:
        try:
            from ultralytics import YOLO  # type: ignore[import-untyped]
            model = YOLO(model_path)
            self._class_to_ppe = {
                cls: _NAME_TO_PPE[name]
                for cls, label in model.names.items()
                if (name := label.strip().lower()) in _NAME_TO_PPE
            }
            if not self._class_to_ppe:
                raise ValueError("Nenhuma classe de EPI reconhecida nos pesos.")
            log.info("ppe_model_loaded", path=model_path, device=self._device)
            return model
        except Exception as exc:
            log.warning("ppe_model_unavailable", path=model_path, error=str(exc),
                        hint="PPE detector rodando sem modelo — eventos PPE desabilitados.")
            return None


def _item_coverage(person: BoundingBox, item: BoundingBox) -> float:
    """Fração da caixa do EPI contida na caixa da pessoa."""
    area = (item.x2 - item.x1) * (item.y2 - item.y1)
    if area <= 0.0:
        return 0.0
    width = max(0.0, min(person.x2, item.x2) - max(person.x1, item.x1))
    height = max(0.0, min(person.y2, item.y2) - max(person.y1, item.y1))
    return width * height / area
