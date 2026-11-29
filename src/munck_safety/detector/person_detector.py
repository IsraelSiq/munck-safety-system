"""
Detector de pessoas usando YOLO (ultralytics) com ByteTrack.

Responsabilidade única: receber frame numpy → retornar lista de Detection.
Nunca toma decisões de segurança.
"""
from __future__ import annotations

import time
from collections.abc import Iterable
from typing import TYPE_CHECKING, cast

from munck_safety.logging_cfg import get_logger
from munck_safety.models import BGRFrame, BoundingBox, Detection

if TYPE_CHECKING:
    from ultralytics import YOLO
    from ultralytics.engine.results import Boxes

log = get_logger(__name__)


class PersonDetector:
    """Wrapper sobre YOLO com tracking por câmera.

    O estado do ByteTrack vive dentro da instância do modelo; câmeras
    diferentes precisam de instâncias diferentes, caso contrário os
    track_ids de uma câmera são reciclados/atribuídos aos alvos de outra.
    """

    def __init__(
        self,
        model_path: str = "yolo11n.pt",
        confidence: float = 0.45,
        iou: float = 0.5,
        device: str = "cpu",
        person_class_id: int = 0,
        *,
        imgsz: int | None = None,
        torch_threads: int | None = None,
    ) -> None:
        self._conf = confidence
        self._iou = iou
        self._device = device
        self._cls = person_class_id
        self._imgsz = imgsz
        self._torch_threads = torch_threads
        self._model_path = model_path
        self._model = self._load_model(model_path)
        self._models: dict[str, YOLO | None] = {}
        self._failing_cameras: set[str] = set()

    @property
    def available(self) -> bool:
        """Modelo carregado, modelos por câmera disponíveis e última inferência bem-sucedida."""
        return (
            self._model is not None
            and all(model is not None for model in self._models.values())
            and not self._failing_cameras
        )

    def _model_for(self, camera_id: str) -> YOLO | None:
        """Retorna a instância dedicada do modelo para a câmera."""
        if self._model is None:
            return None
        if camera_id not in self._models:
            if not self._models:
                self._models[camera_id] = self._model
            else:
                model = self._load_model(self._model_path)
                self._models[camera_id] = model
                if model is None:
                    log.error("model_unavailable", camera_id=camera_id)
        return self._models[camera_id]

    def detect(self, frame: BGRFrame, camera_id: str) -> list[Detection] | None:
        """
        Executa inferência + tracking num frame BGR.

        Retorna lista de Detection (vazia = cena sem pessoas) ou None quando
        a inferência não pôde ser feita, que não deve ser tratado como cena vazia.
        Nunca lança exceção — falhas são logadas e marcam o detector indisponível.
        """
        model = self._model_for(camera_id)
        if model is None:
            if self._model is None:
                log.error("model_unavailable", camera_id=camera_id)
            return None
        try:
            detections = self._run(model, frame, camera_id)
        except Exception as exc:
            log.exception("detection_error", camera_id=camera_id, error=str(exc))
            self._failing_cameras.add(camera_id)
            return None
        self._failing_cameras.discard(camera_id)
        return detections

    def _run(self, model: YOLO, frame: BGRFrame, camera_id: str) -> list[Detection]:
        h, w = frame.shape[:2]
        ts = time.monotonic()

        results = model.track(
            frame,
            conf=self._conf,
            iou=self._iou,
            classes=[self._cls],
            device=self._device,
            tracker="bytetrack.yaml",
            persist=True,
            verbose=False,
            **({"imgsz": self._imgsz} if self._imgsz is not None else {}),
        )

        detections: list[Detection] = []
        for result in results:
            if result.boxes is None:
                continue
            for box in cast("Iterable[Boxes]", result.boxes):
                if box.id is None:
                    continue
                track_id = int(box.id.item())
                conf = float(box.conf.item())
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                bbox = BoundingBox(
                    x1=x1 / w, y1=y1 / h, x2=x2 / w, y2=y2 / h,
                )
                detections.append(Detection(
                    camera_id=camera_id,
                    track_id=track_id,
                    bbox=bbox,
                    confidence=conf,
                    timestamp=ts,
                ))
        return detections

    def _load_model(self, model_path: str) -> YOLO | None:
        try:
            from ultralytics import YOLO  # type: ignore[import-untyped]
            model = YOLO(model_path)
            if (threads := self._torch_threads) is not None:
                import torch

                def restore_threads(_predictor: object) -> None:
                    if torch.get_num_threads() != threads:
                        torch.set_num_threads(threads)

                model.add_callback("on_predict_start", restore_threads)
            log.info("model_loaded", path=model_path, device=self._device)
            return model
        except Exception as exc:
            log.error("model_load_failed", path=model_path, error=str(exc))
            return None
