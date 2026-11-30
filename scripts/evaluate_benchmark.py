"""Verifica o dataset e mede M1–M6 em tempo de vídeo."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

LEVELS = ("attention", "critical")
KINDS = {
    "ATTENTION_START": ("attention", True), "ATTENTION_END": ("attention", False),
    "INTRUSION_START": ("critical", True), "INTRUSION_END": ("critical", False),
}
TOLERANCE_M = 0.25
MIN_DWELL_S = 1.0
MIN_VISIBILITY = 0.5
MIN_IOU = 0.5


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path):
    with path.open(encoding="utf-8") as file:
        for line in file:
            yield json.loads(line)


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def verify_dataset(dataset, weights):
    manifest = json_file(dataset / "manifest.json")
    if manifest["format_version"] != 1:
        raise ValueError("Versão desconhecida do manifesto.")
    hashes = manifest["files_sha256"]
    required = {"cameras.json", "config.json", "gt_events.json", "gt_frames.jsonl"}
    if not required <= hashes.keys():
        raise ValueError("Manifesto sem todos os arquivos obrigatórios.")
    for name, checksum in hashes.items():
        if name != Path(name).name or digest(dataset / name) != checksum:
            raise ValueError(f"Arquivo do dataset inválido ou com SHA-256 diferente: {name}")
    config = json_file(dataset / "config.json")
    if not config["cameras"] or any(
        camera["source"] not in hashes or not camera["source"].endswith(".mp4")
        for camera in config["cameras"]
    ):
        raise ValueError("Fontes de vídeo não fixadas pelo manifesto.")
    if digest(weights) != manifest["weights_sha256"]:
        raise ValueError("SHA-256 do peso não confere com o manifesto.")
    return manifest


def iou(a, b):
    def area(box):
        return max(0, box[2] - box[0]) * max(0, box[3] - box[1])

    intersection = area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))
    union = area(a) + area(b) - intersection
    return intersection / union if union else 0.0


def associate(tracks, truth, min_visibility=0.0):
    candidates = []
    for track in tracks:
        box = track["bbox"]
        foot = ((box[0] + box[2]) / 2, box[3])
        for person in truth:
            if person["bbox_visible"] is None or person["visibility"] < min_visibility:
                continue
            overlap = iou(box, person["bbox_visible"])
            if overlap >= MIN_IOU:
                reference = person["foot_image"]
                distance = math.dist(foot, reference) if reference else math.inf
                candidates.append((-overlap, distance, track["track_id"], person["person_id"]))
    pairs = {}
    used = set()
    for _, _, track_id, person_id in sorted(candidates):
        if track_id not in pairs and person_id not in used:
            pairs[track_id] = person_id
            used.add(person_id)
    return pairs


def quantile(values, fraction):
    if not values:
        return None
    index = (len(values) - 1) * fraction
    start, end = math.floor(index), math.ceil(index)
    return values[start] + (values[end] - values[start]) * (index - start)


def percentage(n, d):
    return 100 * n / d if d else None


def distance_band(distance):
    for limit, label in ((5, "<5"), (10, "5–<10"), (15, "10–<15"), (20, "15–<20")):
        if distance < limit:
            return label
    return "≥20"


def candidate_episodes(episodes, gt, cameras):
    result = {}
    for idx, episode in enumerate(episodes):
        first, end = episode["entry_frame_idx"], episode["end_frame_idx_exclusive"]
        person, level = episode["person_id"], episode["level"]
        if episode["left_censored"] or episode["duration_s"] < MIN_DWELL_S:
            continue
        by_cam = {
            cam: [
                gt[frame, cam][person] for frame in range(first, end)
                if person in gt[frame, cam]
            ]
            for cam in cameras
        }
        if not any(row["dist_to_boundary_m"][level] > TOLERANCE_M for row in by_cam[cameras[0]]):
            continue
        covered = {
            cam for cam, truth in by_cam.items() if any(row["visibility"] > 0 for row in truth)
        }
        result[idx] = {**episode, "covered": covered}
    return result


def event_metrics(events, association, gt, episodes, cameras, fps, frame_count):
    starts = defaultdict(list)
    counters = Counter()
    active = {}
    approaching = {}
    latest = {}
    by_frame = defaultdict(list)
    for event in events:
        if event["kind"] in KINDS:
            by_frame[event["frame_idx"], event["camera_id"]].append(event)
    if by_frame.keys() - association.keys():
        raise ValueError("Evento fora do intervalo ou de câmera não cadastrada.")
    by_person = defaultdict(list)
    for idx, episode in episodes.items():
        by_person[episode["person_id"], episode["level"]].append((idx, episode))

    for (frame, camera), tracks in sorted(association.items()):
        truth = gt[frame, camera]
        for track, person in tracks.items():
            latest[camera, track] = person
        for event in by_frame[frame, camera]:
            level, start = KINDS[event["kind"]]
            track = event["track_id"]
            track_key = camera, level, track
            person = tracks.get(track)
            if start:
                counters[camera, level, "starts"] += 1
                active[track_key] = person
                approaching.pop(track_key, None)
                possible = any(
                    row["dist_to_boundary_m"][level] >= -TOLERANCE_M
                    for row in truth.values()
                )
                if not possible:
                    counters[camera, level, "false"] += 1
                elif person is None or truth[person]["dist_to_boundary_m"][level] < -TOLERANCE_M:
                    counters[camera, level, "unassigned"] += 1
                elif truth[person]["dist_to_boundary_m"][level] <= 0:
                    approaching[track_key] = (person, frame)
                else:
                    for idx, episode in by_person[person, level]:
                        if episode["entry_frame_idx"] <= frame < episode["end_frame_idx_exclusive"]:
                            starts[idx, camera].append(frame)
                            break
            else:
                counters[camera, level, "ends"] += 1
                approaching.pop(track_key, None)
                person = active.pop(track_key, None) or person or latest.get((camera, track))
                if person in truth and truth[person]["dist_to_boundary_m"][level] > TOLERANCE_M:
                    counters[camera, level, "premature"] += 1
        for key, (person, start_frame) in tuple(approaching.items()):
            cam, level, track = key
            if cam != camera or person not in truth:
                continue
            if truth[person]["dist_to_boundary_m"][level] <= 0:
                continue
            for idx, episode in by_person[person, level]:
                if frame == episode["entry_frame_idx"] and tracks.get(track) == person:
                    starts[idx, camera].append(start_frame)
                    break
            del approaching[key]

    report = {}
    for view in ("combined", *cameras):
        selected = cameras if view == "combined" else [view]
        report[view] = {}
        for level in LEVELS:
            relevant = [
                (idx, episode) for idx, episode in episodes.items()
                if episode["level"] == level and (view == "combined" or view in episode["covered"])
            ]
            delays, duplicates = [], 0
            for idx, episode in relevant:
                observed = [f for camera in selected for f in starts[idx, camera]]
                if observed:
                    delays.append(max(0, min(observed) - episode["entry_frame_idx"]) / fps)
                duplicates += any(len(starts[idx, camera]) > 1 for camera in selected)
            missed = len(relevant) - len(delays)
            delays.sort()

            def total(key, selected=selected, level=level):
                return sum(counters[camera, level, key] for camera in selected)

            false = total("false")
            report[view][level] = {
                "crossings": len(relevant), "missed": missed,
                "missed_pct": percentage(missed, len(relevant)),
                "alarm_latency_s": {
                    "p50": quantile(delays, 0.5), "p95": quantile(delays, 0.95),
                    "max": delays[-1] if delays else None, "samples": delays,
                },
                "starts": total("starts"), "false_starts": false,
                "false_alarms_per_hour": false * fps * 3600 / frame_count,
                "unassigned_starts": total("unassigned"),
                "duplicates": duplicates, "duplicate_pct": percentage(duplicates, len(relevant)),
                "ends": total("ends"), "premature_ends": total("premature"),
            }
    return report


def evaluate(dataset, replay, manifest):
    fps, count = manifest["fps"], manifest["frame_count"]
    cameras = list(json_file(dataset / "cameras.json"))
    if fps <= 0 or count <= 0 or not cameras:
        raise ValueError("FPS, contagem de quadros ou câmeras inválidos.")
    expected = {(frame, camera) for frame in range(count) for camera in cameras}
    gt = defaultdict(dict)
    for row in rows(dataset / "gt_frames.jsonl"):
        key, person = (row["frame_idx"], row["camera_id"]), row["person_id"]
        if person in gt[key] or not math.isclose(row["pts_s"], key[0] / fps):
            raise ValueError(f"GT duplicado ou PTS inconsistente: {key}/{person}")
        gt[key][person] = row
    if gt.keys() != expected:
        raise ValueError("Referência GT não cobre os quadros esperados.")
    association = {}
    recall = Counter()
    eligible_people = set()
    recalled_people = set()
    for record in rows(replay / "detections.jsonl"):
        key = record["frame_idx"], record["camera_id"]
        pts_matches = math.isclose(record["pts_s"], key[0] / fps)
        if key in association or key not in expected or not pts_matches:
            raise ValueError(f"Quadro de replay duplicado, inesperado ou fora de sincronia: {key}")
        truth = gt[key].values()
        tracks = record["detections"]
        association[key] = associate(tracks, truth)
        recalled = set(associate(tracks, truth, MIN_VISIBILITY).values())
        for row in truth:
            if row["visibility"] < MIN_VISIBILITY or row["bbox_visible"] is None:
                continue
            person = key[0], row["person_id"]
            eligible_people.add(person)
            if row["person_id"] in recalled:
                recalled_people.add(person)
            bands = (
                "caixa_por_quadro_camera", f"camera:{key[1]}",
                f"dist_m:{distance_band(row['distance_m'])}",
                f"postura:{row['posture']}",
                "vis:50–<90%" if row["visibility"] < .9 else "vis:≥90%",
            )
            for band in bands:
                recall[band, "expected"] += 1
                recall[band, "matched"] += row["person_id"] in recalled
    if association.keys() != expected:
        raise ValueError("Replay não cobre os quadros esperados.")
    recall["pessoa_por_quadro", "expected"] = len(eligible_people)
    recall["pessoa_por_quadro", "matched"] = len(recalled_people)
    episodes = candidate_episodes(json_file(dataset / "gt_events.json"), gt, cameras)
    return {
        "scenario": manifest["scenario"], "fps": fps, "frames_per_camera": count,
        "eligible_episodes": len(episodes),
        "events": event_metrics(rows(replay / "events.jsonl"), association, gt, episodes,
                                cameras, fps, count),
        "frame_recall": {
            band: {
                "expected": recall[band, "expected"], "matched": recall[band, "matched"],
                "recall_pct": percentage(recall[band, "matched"], recall[band, "expected"]),
            }
            for band in sorted({band for band, _ in recall})
        },
    }


def fmt(number):
    return "—" if number is None else f"{number:.2f}"


def markdown(report):
    lines = [
        "# Benchmark de detecção — resultado informativo",
        "",
        f"Cenário: `{report['scenario']}` • {report['frames_per_camera']} quadros por câmera "
        f"({report['fps']} FPS). Latência em tempo de vídeo, não até o som audível.",
        "",
        "## M1–M5: eventos por zona",
        "",
        "| Visão | Zona | Cruzamentos | Perdidos (%) | p50 / p95 / máx (s) | "
        "Falsos (/h) | Não atribuídos | Duplicados | Fins prematuros |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for view, zones in report["events"].items():
        for level, data in zones.items():
            latency = " / ".join(fmt(data["alarm_latency_s"][p]) for p in ("p50", "p95", "max"))
            lines.append(
                f"| {view} | {level} | {data['crossings']} | "
                f"{data['missed']} ({fmt(data['missed_pct'])}) | {latency} | "
                f"{data['false_starts']} ({fmt(data['false_alarms_per_hour'])}) | "
                f"{data['unassigned_starts']} | {data['duplicates']} | {data['premature_ends']} |",
            )
    lines.extend([
        "",
        "A visão combinada conta uma entrada física uma única vez. STARTs de câmeras "
        "diferentes na mesma entrada não são duplicados. As taxas por hora usam duração "
        "observada, e são instáveis em clipes curtos.",
        "",
        "## M6: recall por quadro",
        "",
        "**Pessoa por quadro (câmeras combinadas):** uma pessoa por quadro com pelo "
        "menos uma vista elegível; basta uma correspondência em qualquer uma dessas vistas.",
        "",
        "**Caixa por quadro e câmera:** cada vista elegível conta separadamente; "
        "uma pessoa no mesmo quadro pode contribuir em várias câmeras. "
        "As demais faixas também usam caixas por quadro e câmera.",
        "",
        "| Recorte | Unidades GT elegíveis | Correspondências | Recall (%) |",
        "|---|---:|---:|---:|",
    ])
    labels = {
        "pessoa_por_quadro": "Pessoa por quadro (câmeras combinadas)",
        "caixa_por_quadro_camera": "Caixa por quadro e câmera (todas as câmeras)",
    }
    for band, data in report["frame_recall"].items():
        lines.append(
            f"| {labels.get(band, band)} | {data['expected']} | {data['matched']} | "
            f"{fmt(data['recall_pct'])} |",
        )
    lines.extend(["", "![Recall por distância e CDF de latência](graficos.svg)", ""])
    return "\n".join(lines)


def chart(report):
    distance = ["<5", "5–<10", "10–<15", "15–<20", "≥20"]
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="755" height="270" viewBox="0 0 755 270">',
        '<rect width="755" height="270" fill="white"/>',
        '<g font-family="sans-serif" font-size="12" fill="#213047">',
        '<text x="36" y="25">Recall por distância da câmera (%)</text>',
        '<text x="395" y="25">CDF do atraso — N2, alarmes emitidos</text>',
    ]
    for y, label in ((45, 100), (130, 50), (215, 0)):
        parts.append(
            f'<path d="M36,{y} H355 M395,{y} H715" stroke="#ddd"/>'
            f'<text x="5" y="{y + 4}">{label}</text>',
        )
    for idx, band in enumerate(distance):
        x = 40 + idx * 62
        value = report["frame_recall"].get(f"dist_m:{band}", {}).get("recall_pct")
        if value is not None:
            height = value * 1.7
            parts.append(
                f'<rect x="{x}" y="{215-height}" width="42" height="{height}" fill="#369"/>',
            )
        parts.append(f'<text x="{x}" y="235">{band.replace("<", "&lt;")}</text>')
    delays = report["events"]["combined"]["critical"]["alarm_latency_s"]["samples"]
    if delays:
        scale = max(1, delays[-1])
        previous_y = 215
        path = ["M395,215"]
        for idx, latency in enumerate(delays, 1):
            x, y = 395 + 320 * latency / scale, 215 - 170 * idx / len(delays)
            path.append(f"L{x:.2f},{previous_y:.2f} L{x:.2f},{y:.2f}")
            previous_y = y
        path.append(f"L715,{previous_y:.2f}")
        parts.append(f'<path d="{" ".join(path)}" fill="none" stroke="#369" stroke-width="2"/>')
        parts.append(f'<text x="685" y="235">{scale:.1f} s</text>')
    else:
        parts.append('<text x="475" y="130">Sem amostras de alarme</text>')
    return "".join(parts + ["</g></svg>"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = verify_dataset(args.dataset, args.weights)
        if args.verify_only:
            print("Dataset e peso: SHA-256 conferidos.")
            return 0
        if args.replay is None or args.output is None:
            parser.error("A avaliação requer --replay e --output.")
        report = evaluate(args.dataset, args.replay, manifest)
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "relatorio.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
        )
        (args.output / "relatorio.md").write_text(markdown(report), encoding="utf-8")
        (args.output / "graficos.svg").write_text(chart(report), encoding="utf-8")
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(f"Relatório informativo: {args.output / 'relatorio.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
