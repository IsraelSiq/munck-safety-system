"""Renderiza a operação e gera a referência sincronizada para o benchmark."""

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
import operacao  # noqa: E402
from geometry import (  # noqa: E402
    amodal_pixels,
    bbox_mask,
    project,
    project_zone,
    signed_zone_distances,
    transform,
)

WIDTH, HEIGHT = 640, 480
FPS = operacao.FPS
CRF = 20
SEED = 0
WEIGHTS_SHA256 = "0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1"
PEOPLE = ("Pessoa_1_Dir", "Pessoa_2_Esq")
LEVELS = ("attention", "critical")


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def enable_gpu(device):
    preferences = bpy.context.preferences.addons["cycles"].preferences
    preferences.compute_device_type = device
    preferences.refresh_devices()
    gpus = [d for d in preferences.devices if d.type == device]
    if not gpus:
        raise RuntimeError(f"Nenhum dispositivo {device} disponível para o Cycles.")
    for item in preferences.devices:
        item.use = item.type == device
    print("BENCH_DEVICE", ", ".join(d.name for d in gpus), flush=True)


def setup_scene(index_path, threads, device):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    operacao.build_full_simulation(usar_humanos=True)
    scene = bpy.context.scene
    world = bpy.data.worlds.new("Luz ambiente")
    world.use_nodes = True
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (0.65, 0.75, 1, 1)
    background.inputs["Strength"].default_value = 0.4
    scene.world = world
    sun = bpy.data.objects.new("Sol", bpy.data.lights.new("Sol", "SUN"))
    scene.collection.objects.link(sun)
    sun.data.energy = 2.5
    sun.rotation_euler = tuple(map(math.radians, (27, -25, 18)))
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU" if device == "CPU" else "GPU"
    if device != "CPU":
        enable_gpu(device)
    scene.cycles.samples = 8
    scene.cycles.seed = SEED
    scene.cycles.use_denoising = True
    scene.render.resolution_x = WIDTH
    scene.render.resolution_y = HEIGHT
    scene.render.resolution_percentage = 100
    scene.render.threads_mode = "FIXED"
    scene.render.threads = threads
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.view_layers[0].use_pass_object_index = True
    scene.use_nodes = True
    tree = scene.node_tree
    tree.nodes.clear()
    passes = tree.nodes.new("CompositorNodeRLayers")
    beauty = tree.nodes.new("CompositorNodeComposite")
    tree.links.new(passes.outputs["Image"], beauty.inputs["Image"])
    index = tree.nodes.new("CompositorNodeOutputFile")
    index.base_path = str(index_path)
    index.file_slots[0].path = "actors-"
    index.format.file_format = "OPEN_EXR"
    index.format.color_depth = "32"
    tree.links.new(passes.outputs["IndexOB"], index.inputs[0])
    return scene


def calibrate(scene, camera):
    matrix = camera.matrix_world
    center = world_to_camera_view(scene, camera, matrix @ Vector((0, 0, -1)))
    right = world_to_camera_view(scene, camera, matrix @ Vector((1, 0, -1)))
    down = world_to_camera_view(scene, camera, matrix @ Vector((0, -1, -1)))
    intrinsics = np.array([
        [(right.x - center.x) * WIDTH, 0, center.x * WIDTH],
        [0, (center.y - down.y) * HEIGHT, (1 - center.y) * HEIGHT],
        [0, 0, 1],
    ])
    extrinsics = np.diag([1, -1, -1, 1]) @ np.array(matrix.inverted())
    return intrinsics, extrinsics


def zone_vertices():
    attention = bpy.data.objects["Area_Atencao_Raio_16m"]
    danger = bpy.data.objects["Area_Perigo_5m_Perimetro"]

    def ground_vertices(obj):
        return dict.fromkeys(
            (p.x, p.y, 0.0) for p in (obj.matrix_world @ v.co for v in obj.data.vertices)
        )

    center_x = -operacao.TOTAL_LENGTH / 2
    outer = sorted(ground_vertices(attention), key=lambda p: math.atan2(p[1], p[0] - center_x))
    return {"attention": outer, "critical": list(ground_vertices(danger))}


def export_calibration(scene, cameras, output):
    vertices = zone_vertices()
    config = {
        "cameras": [],
        "zones": [],
        "detector": {
            "model_path": "videos/yolo11n.pt", "confidence_threshold": 0.45, "iou_threshold": 0.5,
        },
        "dashboard": {"enabled": False},
    }
    calibration = {}
    for camera in cameras:
        name = camera.name
        k, extrinsics = calibrate(scene, camera)
        calibration[name] = {
            "K": k.tolist(), "world_to_camera": extrinsics.tolist(),
            "camera_to_world": np.linalg.inv(extrinsics).tolist(),
            "clip_start_m": camera.data.clip_start, "width": WIDTH, "height": HEIGHT,
        }
        config["cameras"].append({
            "camera_id": name, "source": f"{name}.mp4",
            "width": WIDTH, "height": HEIGHT, "fps": FPS,
        })
        for level, polygon in vertices.items():
            points = project_zone(polygon, extrinsics, k, camera.data.clip_start, WIDTH, HEIGHT)
            if len(points) < 3:
                raise ValueError(f"Zona {level} não enquadrada em {name}.")
            config["zones"].append({
                "zone_id": f"{name}_{level}", "camera_id": name, "level": level, "points": points,
            })
    write_json(output / "cameras.json", calibration)
    write_json(output / "config.json", config)
    return calibration


def actor_pose(root, depsgraph):
    meshes = [obj for obj in root.children_recursive if obj.type == "MESH"]
    rig, = (obj for obj in root.children_recursive if obj.type == "ARMATURE")
    rig = rig.evaluated_get(depsgraph)
    feet = (rig.matrix_world @ rig.pose.bones[name].head for name in ("Foot.L", "Foot.R"))
    mid = sum(feet, Vector())
    foot = (mid.x / 2, mid.y / 2, 0.0)
    vertices, triangles = [], []
    offset = 0
    for obj in meshes:
        obj = obj.evaluated_get(depsgraph)
        mesh = obj.to_mesh()
        try:
            xyz = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", xyz)
            mesh.calc_loop_triangles()
            indices = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", indices)
            vertices.append(transform(xyz.reshape(-1, 3), np.array(obj.matrix_world)))
            triangles.append(indices.reshape(-1, 3) + offset)
            offset += len(mesh.vertices)
        finally:
            obj.to_mesh_clear()
    return foot, np.concatenate(vertices), np.concatenate(triangles)


def read_index(path):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        pixels = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(pixels)
        return np.flipud(pixels.reshape(HEIGHT, WIDTH, -1)[:, :, 0])
    finally:
        bpy.data.images.remove(image)
        path.unlink()


def annotation(frame_idx, camera, calibration, label, pose, indices):
    foot, vertices, triangles = pose
    k = np.asarray(calibration["K"])
    extrinsics = np.asarray(calibration["world_to_camera"])
    verts = transform(vertices, extrinsics)
    ground = transform(foot, extrinsics)
    visible = np.isclose(indices, label, atol=0.01)
    bbox = bbox_mask(visible)
    amodal = None
    area = 0
    if np.all(verts[:, 2] > camera.data.clip_start):
        projected = project(verts, k)
        low, high = projected.min(axis=0), projected.max(axis=0)
        if np.all(high > 0) and np.all(low < [WIDTH, HEIGHT]):
            amodal = np.concatenate((low / [WIDTH, HEIGHT], high / [WIDTH, HEIGHT])).tolist()
            area = amodal_pixels(projected, triangles, WIDTH, HEIGHT)
    visible_pixels = int(visible.sum())
    if visible_pixels and not area:
        raise ValueError(f"Máscara amodal indisponível: {camera.name}/{frame_idx}/{label}")
    distances = signed_zone_distances(
        *foot[:2], operacao.TOTAL_LENGTH, operacao.CHASSIS_WIDTH,
        operacao.ATTENTION_RADIUS_M, operacao.DANGER_MARGIN_M,
    )
    return {
        "frame_idx": frame_idx, "pts_s": frame_idx / FPS, "camera_id": camera.name,
        "person_id": PEOPLE[label - 1], "bbox_visible": bbox, "bbox_amodal": amodal,
        "visibility": min(1.0, visible_pixels / area) if area else 0.0,
        "height_px": (bbox[3] - bbox[1]) * HEIGHT if bbox else 0.0,
        "distance_m": (Vector(foot) - camera.matrix_world.translation).length,
        "foot_world_m": foot,
        "foot_image": (project(ground, k) / [WIDTH, HEIGHT]).tolist() if ground[2] > 0 else None,
        "in_zone": {level: value > 0 for level, value in distances.items()},
        "dist_to_boundary_m": distances, "posture": "em_pe",
        "carrying_object": False, "vest": False,
    }


def update_episodes(episodes, open_episodes, row):
    frame = row["frame_idx"]
    for level in LEVELS:
        key = row["person_id"], level
        if row["in_zone"][level] and key not in open_episodes:
            open_episodes[key] = {
                "person_id": key[0], "level": level, "entry_frame_idx": frame,
                "left_censored": frame == 0,
            }
        elif not row["in_zone"][level] and key in open_episodes:
            close_episode(episodes, open_episodes.pop(key), frame, False)


def close_episode(episodes, episode, end, censored):
    episodes.append({
        **episode, "exit_frame_idx": None if censored else end, "end_frame_idx_exclusive": end,
        "duration_s": (end - episode["entry_frame_idx"]) / FPS, "right_censored": censored,
    })


def render_dataset(output, first, count, threads, device):
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("O diretório de saída deve estar vazio.")
    with TemporaryDirectory(prefix="render-", dir=output) as directory:
        scratch = Path(directory)
        scene = setup_scene(scratch, threads, device)
        bpy.context.view_layer.update()
        cameras = sorted(
            (obj for obj in scene.objects if obj.type == "CAMERA"), key=lambda obj: obj.name,
        )
        calibration = export_calibration(scene, cameras, output)
        for cam in cameras:
            (scratch / cam.name).mkdir()
        roots = [bpy.data.objects[name] for name in PEOPLE]
        for label, root in enumerate(roots, 1):
            for obj in root.children_recursive:
                if obj.type == "MESH":
                    obj.pass_index = label

        start = time.monotonic()
        episodes, open_episodes = [], {}
        with (output / "gt_frames.jsonl").open("w", encoding="utf-8") as gt:
            for frame_idx, blender_frame in enumerate(range(first, first + count)):
                scene.frame_set(blender_frame)
                depsgraph = bpy.context.evaluated_depsgraph_get()
                poses = [actor_pose(root, depsgraph) for root in roots]
                for cam_idx, camera in enumerate(cameras):
                    scene.camera = camera
                    scene.render.filepath = str(scratch / camera.name / f"{frame_idx:06}.png")
                    bpy.ops.render.render(write_still=True)
                    labels = read_index(scratch / f"actors-{blender_frame:04}.exr")
                    for label, pose in enumerate(poses, 1):
                        row = annotation(
                            frame_idx, camera, calibration[camera.name], label, pose, labels,
                        )
                        gt.write(json.dumps(row, allow_nan=False) + "\n")
                        if cam_idx == 0:
                            update_episodes(episodes, open_episodes, row)
                if frame_idx == 0 or (frame_idx + 1) % FPS == 0 or frame_idx + 1 == count:
                    gt.flush()
                    elapsed = time.monotonic() - start
                    print(f"BENCH_RENDER {frame_idx + 1}/{count} em {elapsed:.1f}s", flush=True)

        for episode in open_episodes.values():
            close_episode(episodes, episode, count, True)
        write_json(output / "gt_events.json", episodes)
        for camera in cameras:
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-framerate", str(FPS),
                "-start_number", "0", "-i", str(scratch / camera.name / "%06d.png"),
                "-frames:v", str(count), "-c:v", "libx264", "-crf", str(CRF), "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(output / f"{camera.name}.mp4"),
            ], check=True)
    sim = Path(__file__).resolve().parent
    inputs = [sim / name for name in ("operacao.py", "gerar.py", "geometry.py")]
    inputs.extend(sorted((sim / "actors").glob("*.glb")))
    write_json(output / "manifest.json", {
        "format_version": 1, "scenario": "operacao", "blender_version": bpy.app.version_string,
        "seed": SEED, "fps": FPS, "frame_count": count, "first_blender_frame": first,
        "width": WIDTH, "height": HEIGHT, "engine": f"CYCLES_{device}", "samples": 8,
        "video_codec": "H.264", "video_crf": CRF, "attention_radius_m": operacao.ATTENTION_RADIUS_M,
        "danger_margin_m": operacao.DANGER_MARGIN_M,
        "chassis_width_m": operacao.CHASSIS_WIDTH,
        "truck_length_m": operacao.TOTAL_LENGTH, "weights_sha256": WEIGHTS_SHA256,
        "inputs_sha256": {str(path.relative_to(sim)): sha256(path) for path in inputs},
        "files_sha256": {path.name: sha256(path) for path in sorted(output.iterdir())},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--frames", type=int)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--device", choices=("CPU", "CUDA", "OPTIX"), default="CPU")
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    args = parser.parse_args(argv)
    end = operacao.TOTAL_DURATION_SEC * FPS
    count = args.frames if args.frames is not None else end - args.first + 1
    if not 1 <= args.first <= end or count < 1 or args.first + count - 1 > end or args.threads < 1:
        parser.error("Intervalo de quadros ou quantidade de threads inválida.")
    if shutil.which("ffmpeg") is None:
        parser.error("ffmpeg não encontrado.")
    render_dataset(args.output.resolve(), args.first, count, args.threads, args.device)


if __name__ == "__main__":
    main()
