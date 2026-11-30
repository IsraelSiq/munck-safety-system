import math
from pathlib import Path

import bpy
from mathutils import Vector

# ==============================================================================
# CONFIGURAÇÕES GERAIS (3 MINUTOS = 180 SEGUNDOS A 24 FPS = 4320 FRAMES)
# ==============================================================================
FPS = 24
TOTAL_DURATION_SEC = 180
VELOCIDADE_BRACO = 1.0          # > 1.0 mais rápido | < 1.0 mais devagar
CONFIGURAR_4_VIEWPORTS = True   # Divide a viewport 3D em 4 telas travadas nas câmeras
USAR_HUMANOS = True            # False: bonecos articulados da cena original

# Dimensões do caminhão (em metros)
TOTAL_LENGTH = 10.120
FRONT_OVERHANG = 1.610
WB_1_2 = 4.040
WB_2_3 = 1.360
CHASSIS_WIDTH = 2.520
CAB_WIDTH = 2.336
TOTAL_HEIGHT = 2.990
OUTRIGGER_MAX_SPAN = 5.736
ATTENTION_RADIUS_M = 16.0
DANGER_MARGIN_M = 5.0
OUTSIDE_WAYPOINT_Y_M = 19.5


# ==============================================================================
# UTILITÁRIOS DE CENA, MATERIAIS E GEOMETRIA (BLENDER 4.2.23 LTS - PT/EN)
# ==============================================================================
def clean_old_collections(target_name):
  old_names = {
      "Caminhao_Munk",
      "Caminhao_Munk_Animado",
      "Caminhao_Munk_Loop",
      target_name,
  }
  for name in old_names:
    if name in bpy.data.collections:
      col = bpy.data.collections[name]
      for obj in list(col.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
      bpy.data.collections.remove(col)

  new_col = bpy.data.collections.new(target_name)
  bpy.context.scene.collection.children.link(new_col)
  return new_col


def link_to_collection(obj, collection):
  for col in list(obj.users_collection):
    col.objects.unlink(obj)
  collection.objects.link(obj)


def get_or_create_material(name, base_color, metallic=0.0, roughness=0.4):
  mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
  mat.use_nodes = True
  mat.diffuse_color = (*base_color, 1.0)  # Visível também no modo Sólidos

  bsdf = next(
      (n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None
  )
  if bsdf:
    bsdf.inputs[0].default_value = (*base_color, 1.0)  # Base Color
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Roughness"].default_value = roughness
  return mat


def create_empty(name, location, collection, parent=None, size=0.4):
  empty = bpy.data.objects.new(name, None)
  empty.empty_display_type = "PLAIN_AXES"
  empty.empty_display_size = size
  empty.location = location
  collection.objects.link(empty)
  if parent:
    empty.parent = parent
  return empty


def create_box(
    name,
    size_xyz,
    location_xyz,
    collection,
    material=None,
    parent=None,
    rotation_euler=(0.0, 0.0, 0.0),
):
  bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 0.0))
  obj = bpy.context.active_object
  obj.name = name
  obj.scale = size_xyz
  bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
  obj.location = location_xyz
  obj.rotation_euler = rotation_euler
  link_to_collection(obj, collection)
  if material:
    obj.data.materials.append(material)
  if parent:
    obj.parent = parent
  return obj


def create_cylinder(
    name,
    radius,
    depth,
    location_xyz,
    collection,
    material=None,
    parent=None,
    rotation_euler=(0.0, 0.0, 0.0),
    vertices=24,
):
  bpy.ops.mesh.primitive_cylinder_add(
      vertices=vertices, radius=radius, depth=depth, location=(0.0, 0.0, 0.0)
  )
  obj = bpy.context.active_object
  obj.name = name
  obj.rotation_euler = rotation_euler
  bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
  obj.location = location_xyz
  link_to_collection(obj, collection)
  if material:
    obj.data.materials.append(material)
  if parent:
    obj.parent = parent
  return obj


def create_rounded_rect_zone(
    name,
    x_min,
    x_max,
    y_min,
    y_max,
    margin,
    z_height,
    collection,
    material=None,
    corner_segs=16,
):
  """Cria uma área plana que acompanha o perímetro retangular com margem exata (em metros)."""
  corners = [
      (x_max, y_max, 0.0, math.pi / 2.0),
      (x_min, y_max, math.pi / 2.0, math.pi),
      (x_min, y_min, math.pi, 1.5 * math.pi),
      (x_max, y_min, 1.5 * math.pi, 2.0 * math.pi),
  ]
  verts = []
  for cx, cy, a_start, a_end in corners:
    for i in range(corner_segs + 1):
      ang = a_start + (a_end - a_start) * (i / corner_segs)
      verts.append((cx + margin * math.cos(ang), cy + margin * math.sin(ang), z_height))

  mesh = bpy.data.meshes.new(name)
  mesh.from_pydata(verts, [], [list(range(len(verts)))])
  mesh.update()

  obj = bpy.data.objects.new(name, mesh)
  collection.objects.link(obj)
  if material:
    obj.data.materials.append(material)
  return obj


def create_fixed_camera(
    name, location_xyz, target_xyz, collection, parent, mat_housing, lens_mm=18.0
):
  cam_data = bpy.data.cameras.new(name=name)
  cam_data.lens = lens_mm
  cam_data.clip_start = 0.1
  cam_data.clip_end = 200.0

  cam_obj = bpy.data.objects.new(name, cam_data)
  cam_obj.location = location_xyz

  direction = Vector(target_xyz) - Vector(location_xyz)
  cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

  collection.objects.link(cam_obj)
  cam_obj.parent = parent

  create_box(
      f"{name}_Carcaca",
      (0.14, 0.14, 0.22),
      (0.0, 0.0, 0.12),
      collection,
      material=mat_housing,
      parent=cam_obj,
  )
  return cam_obj


def create_box_person(name, root, collection, blue_shirt):
  shirt_name, shirt_color = (
      ("Pessoa1_Camisa_Azul", (0.05, 0.35, 0.90)) if blue_shirt
      else ("Pessoa2_Camisa_Verde", (0.05, 0.75, 0.25))
  )
  shirt = get_or_create_material(shirt_name, shirt_color, 0.0, 0.7)
  pants = get_or_create_material("Pessoa_Calca", (0.12, 0.14, 0.20), 0.0, 0.8)
  skin = get_or_create_material("Pessoa_Pele", (0.85, 0.68, 0.54), 0.0, 0.6)

  legs = []
  for side, sign in (("Esq", 1), ("Dir", -1)):
    leg = create_empty(
        f"{name}_Perna{side}_Pivot", (0.0, sign * 0.11, 0.85),
        collection, parent=root, size=0.1,
    )
    create_box(
        f"{name}_Perna{side}", (0.14, 0.14, 0.85), (0.0, 0.0, -0.425),
        collection, pants, parent=leg,
    )
    legs.append(leg)
    create_box(
        f"{name}_Braco{side}", (0.12, 0.12, 0.56), (0.0, sign * 0.28, 1.13),
        collection, shirt, parent=root,
    )
  create_box(
      f"{name}_Tronco", (0.24, 0.42, 0.60), (0.0, 0.0, 1.15), collection, shirt, parent=root,
  )
  bpy.ops.mesh.primitive_uv_sphere_add(radius=0.13, location=(0.0, 0.0, 0.0))
  head = bpy.context.active_object
  head.name = f"{name}_Cabeca"
  head.location = (0.0, 0.0, 1.60)
  link_to_collection(head, collection)
  head.data.materials.append(skin)
  head.parent = root
  return root, legs, None


def create_person(name, start_pos, collection, asset, height_m, *, usar_humanos, blue_shirt):
  """Importa o ator riggeado e separa sua trajetória da animação de caminhada."""
  root = create_empty(name, start_pos, collection, size=0.35)
  if not usar_humanos:
    return create_box_person(name, root, collection, blue_shirt)
  previous = set(bpy.data.objects)
  bpy.ops.import_scene.gltf(filepath=str(Path(__file__).with_name("actors") / asset))
  imported = set(bpy.data.objects) - previous
  rig, = (obj for obj in imported if obj.type == "ARMATURE")
  walk = rig.animation_data.action
  rig.animation_data_clear()
  rig.data.pose_position = "REST"
  bpy.context.view_layer.update()
  vertices = [
      obj.matrix_world @ Vector(corner)
      for obj in imported if obj.type == "MESH"
      for corner in obj.bound_box
  ]
  min_z, max_z = min(p.z for p in vertices), max(p.z for p in vertices)
  scale = height_m / (max_z - min_z)
  visual = create_empty(f"{name}_Visual", (0.0, 0.0, -min_z * scale), collection, parent=root)
  visual.rotation_euler.z = math.pi / 2
  visual.scale = (scale,) * 3
  for obj in imported:
    if obj.parent not in imported:
      obj.parent = visual
    link_to_collection(obj, collection)
  rig.data.pose_position = "POSE"
  return root, rig, walk


def animate_box_legs(legs, start, end):
  for index, frame in enumerate(range(start, end, 14)):
    angle = math.radians(24.0) * (-1) ** index
    kf(legs[0], "rotation_euler", angle, frame, index=1)
    kf(legs[1], "rotation_euler", -angle, frame, index=1)
  for leg in legs:
    kf(leg, "rotation_euler", 0.0, end, index=1)


def animate_person_loop(
    root,
    rig_or_legs,
    walk,
    waypoints,
    start_frame,
    total_frames,
    speed_m_per_sec=1.35,
):
  """Anima a pessoa percorrendo os pontos (fora -> atenção -> perigo -> fora) em loop."""
  t = start_frame
  track = rig_or_legs.animation_data_create().nla_tracks.new() if walk is not None else None

  while t < total_frames:
    loop_start = t
    for i in range(len(waypoints) - 1):
      p0 = Vector(waypoints[i])
      p1 = Vector(waypoints[i + 1])
      dist = (p1 - p0).length
      dur = max(12, int(round((dist / speed_m_per_sec) * FPS)))

      # Direção para a qual a pessoa olha
      vec = p1 - p0
      yaw = math.atan2(vec.y, vec.x)

      kf(root, "location", p0, t)
      kf(root, "rotation_euler", yaw, t + 1 if i else t, index=2)
      kf(root, "location", p1, t + dur)
      kf(root, "rotation_euler", yaw, t + dur, index=2)

      if track is None:
        animate_box_legs(rig_or_legs, t, t + dur)
      t += dur
      if t >= total_frames:
        break

    if track is not None:
      strip = track.strips.new(walk.name, loop_start, walk)
      stride_frames = (walk.frame_range[1] - walk.frame_range[0]) * 1.35 / speed_m_per_sec
      strip.scale = 1.35 / speed_m_per_sec
      strip.repeat = (t - loop_start) / stride_frames
      strip.extrapolation = "HOLD"

    # Pequena pausa fora da área antes de entrar de novo
    t += 36


def kf(obj, data_path, value, frame, index=-1):
  if index == -1:
    setattr(obj, data_path, value)
    obj.keyframe_insert(data_path=data_path, frame=frame)
  else:
    prop = getattr(obj, data_path)
    prop[index] = value
    obj.keyframe_insert(data_path=data_path, index=index, frame=frame)


def smooth_fcurves(objs):
  for obj in objs:
    if obj.animation_data and obj.animation_data.action:
      for fc in obj.animation_data.action.fcurves:
        for kp in fc.keyframe_points:
          kp.interpolation = "BEZIER"
          kp.handle_left_type = "AUTO_CLAMPED"
          kp.handle_right_type = "AUTO_CLAMPED"


# ==============================================================================
# CONFIGURAÇÃO DAS 4 VIEWPORTS DE CÂMERA
# ==============================================================================
def apply_cameras_to_4_viewports():
  cam_names = [
      "Cam_Cabine_Dir",
      "Cam_Cabine_Esq",
      "Cam_Traseira_Dir",
      "Cam_Traseira_Esq",
  ]
  cams = [bpy.data.objects.get(name) for name in cam_names]
  if not all(cams):
    return None

  screen = bpy.context.screen
  view3d_areas = [a for a in screen.areas if a.type == "VIEW_3D"]
  if len(view3d_areas) < 4:
    return None

  top4 = sorted(view3d_areas, key=lambda a: a.width * a.height, reverse=True)[:4]
  top4.sort(key=lambda a: (-a.y, a.x))

  for area, cam in zip(top4, cams, strict=True):
    space = area.spaces.active
    space.use_local_camera = True
    space.camera = cam
    space.lock_camera = False
    space.region_3d.view_perspective = "CAMERA"
    space.shading.type = "MATERIAL"
    space.show_region_toolbar = False
    space.show_region_ui = False
    area.tag_redraw()

  return None


def setup_4_camera_viewports():
  screen = bpy.context.screen
  view3d_areas = [a for a in screen.areas if a.type == "VIEW_3D"]
  if len(view3d_areas) >= 4:
    apply_cameras_to_4_viewports()
    return
  if not view3d_areas:
    return

  main_area = max(view3d_areas, key=lambda a: a.width * a.height)
  before = set(screen.areas)
  with bpy.context.temp_override(area=main_area):
    bpy.ops.screen.area_split(direction="VERTICAL", factor=0.5)
  right_area = (set(screen.areas) - before).pop()

  with bpy.context.temp_override(area=main_area):
    bpy.ops.screen.area_split(direction="HORIZONTAL", factor=0.5)
  with bpy.context.temp_override(area=right_area):
    bpy.ops.screen.area_split(direction="HORIZONTAL", factor=0.5)

  bpy.app.timers.register(apply_cameras_to_4_viewports, first_interval=0.15)


# ==============================================================================
# CONSTRUÇÃO COMPLETA DA SIMULAÇÃO
# ==============================================================================
def build_full_simulation(*, usar_humanos=None):
  if usar_humanos is None:
    usar_humanos = USAR_HUMANOS
  total_frames = FPS * TOTAL_DURATION_SEC
  scene = bpy.context.scene
  scene.render.fps = FPS
  scene.frame_start = 1
  scene.frame_end = total_frames

  col = clean_old_collections("Caminhao_Munk_Simulacao")

  # Materiais
  mat_white_cab = get_or_create_material("Cabine_Branca", (0.92, 0.93, 0.95), 0.1, 0.3)
  mat_dark_steel = get_or_create_material("Chassi_Aco_Escuro", (0.12, 0.13, 0.15), 0.75, 0.45)
  mat_munk_yellow = get_or_create_material("Munk_Amarelo", (0.95, 0.74, 0.03), 0.25, 0.32)
  mat_tire = get_or_create_material("Pneu_Borracha", (0.04, 0.04, 0.045), 0.0, 0.85)
  mat_rim = get_or_create_material("Roda_Cinza", (0.65, 0.67, 0.70), 0.8, 0.35)
  mat_glass = get_or_create_material("Vidro_Cabine", (0.18, 0.28, 0.34), 0.1, 0.08)
  mat_chrome = get_or_create_material("Cromo_Cilindro", (0.85, 0.87, 0.90), 0.95, 0.15)
  mat_crate = get_or_create_material("Carga_Caixa", (0.55, 0.30, 0.10), 0.1, 0.6)
  mat_ground = get_or_create_material("Chao_Cinza_60x60", (0.32, 0.33, 0.35), 0.0, 0.9)
  mat_zone_attention = get_or_create_material("Area_Atencao_16m", (0.95, 0.58, 0.05), 0.0, 0.8)
  mat_zone_danger = get_or_create_material("Area_Perigo_5m", (0.85, 0.05, 0.05), 0.0, 0.8)
  mat_cam_housing = get_or_create_material("Camera_Carcaca", (0.05, 0.05, 0.06), 0.4, 0.3)

  truck_center_x = -TOTAL_LENGTH / 2.0

  # 1. Chão cinza 60x60m + zonas de atenção e perigo
  create_box(
      "Chao_Cinza_60x60",
      (60.0, 60.0, 0.10),
      (truck_center_x, 0.0, -0.05),
      col,
      mat_ground,
  )
  create_cylinder(
      "Area_Atencao_Raio_16m",
      radius=ATTENTION_RADIUS_M,
      depth=0.01,
      location_xyz=(truck_center_x, 0.0, 0.005),
      collection=col,
      material=mat_zone_attention,
      vertices=128,
  )
  create_rounded_rect_zone(
      "Area_Perigo_5m_Perimetro",
      x_min=-TOTAL_LENGTH,
      x_max=0.0,
      y_min=-CHASSIS_WIDTH / 2.0,
      y_max=CHASSIS_WIDTH / 2.0,
      margin=DANGER_MARGIN_M,
      z_height=0.014,
      collection=col,
      material=mat_zone_danger,
      corner_segs=18,
  )

  # 2. Caminhão Munk (fixo e patolado)
  truck_root = create_empty("Munk_Root", (0.0, 0.0, 0.0), col, size=0.8)

  x_front = 0.0
  x_axle_1 = -FRONT_OVERHANG
  x_axle_2 = -(FRONT_OVERHANG + WB_1_2)
  x_axle_3 = -(FRONT_OVERHANG + WB_1_2 + WB_2_3)
  x_rear = -TOTAL_LENGTH

  tire_r = 0.52
  tire_w = 0.30
  track_half_y = (CHASSIS_WIDTH / 2.0) - 0.18

  for idx, ax_x in enumerate([x_axle_1, x_axle_2, x_axle_3], start=1):
    for side, sign in [("Esq", 1.0), ("Dir", -1.0)]:
      create_cylinder(
          f"Eixo{idx}_{side}_Pneu",
          tire_r,
          tire_w,
          (ax_x, sign * track_half_y, tire_r),
          col,
          mat_tire,
          parent=truck_root,
          rotation_euler=(math.radians(90.0), 0.0, 0.0),
          vertices=28,
      )
      create_cylinder(
          f"Eixo{idx}_{side}_Roda",
          tire_r * 0.56,
          tire_w * 1.04,
          (ax_x, sign * track_half_y, tire_r),
          col,
          mat_rim,
          parent=truck_root,
          rotation_euler=(math.radians(90.0), 0.0, 0.0),
          vertices=20,
      )
    create_cylinder(
        f"Eixo{idx}_Barra",
        0.07,
        track_half_y * 2.0,
        (ax_x, 0.0, tire_r),
        col,
        mat_dark_steel,
        parent=truck_root,
        rotation_euler=(math.radians(90.0), 0.0, 0.0),
    )

  chassis_z = 0.88
  rail_h = 0.24
  chassis_len = TOTAL_LENGTH - 0.35
  chassis_cx = -chassis_len / 2.0 - 0.15

  create_box(
      "Chassi_Longarina_Esq", (chassis_len, 0.09, rail_h), (chassis_cx, 0.44, chassis_z), col,
      mat_dark_steel, parent=truck_root,
  )
  create_box(
      "Chassi_Longarina_Dir", (chassis_len, 0.09, rail_h), (chassis_cx, -0.44, chassis_z), col,
      mat_dark_steel, parent=truck_root,
  )
  create_box(
      "Parachoque_Dianteiro", (0.22, CAB_WIDTH * 0.96, 0.36), (x_front + 0.11, 0.0, 0.56), col,
      mat_dark_steel, parent=truck_root,
  )
  create_box(
      "Parachoque_Traseiro", (0.18, CHASSIS_WIDTH * 0.92, 0.30), (x_rear + 0.09, 0.0, 0.72), col,
      mat_dark_steel, parent=truck_root,
  )

  deck_start_x = -(FRONT_OVERHANG + WB_1_2 - 0.35)
  deck_len = abs(x_rear - deck_start_x) - 0.15
  deck_cx = deck_start_x - deck_len / 2.0
  create_box(
      "Plataforma_Carga", (deck_len, CHASSIS_WIDTH, 0.14),
      (deck_cx, 0.0, chassis_z + rail_h / 2.0 + 0.07), col, mat_dark_steel, parent=truck_root,
  )

  cab_len = 1.95
  cab_cx = -(FRONT_OVERHANG - 0.45)
  cab_base_z = 0.95
  cab_h = TOTAL_HEIGHT - cab_base_z
  create_box(
      "Cabine_Corpo", (cab_len, CAB_WIDTH, cab_h), (cab_cx, 0.0, cab_base_z + cab_h / 2.0), col,
      mat_white_cab, parent=truck_root,
  )
  create_box(
      "Cabine_Parabrisa", (0.06, CAB_WIDTH * 0.86, cab_h * 0.36),
      (cab_cx + cab_len / 2.0 + 0.01, 0.0, cab_base_z + cab_h * 0.68), col, mat_glass,
      parent=truck_root,
  )

  # Patolas estendidas
  outrigger_xs = [-(FRONT_OVERHANG + WB_1_2 - 0.75), x_rear + 0.55]
  y_extended = OUTRIGGER_MAX_SPAN / 2.0
  leg_h = chassis_z + 0.06

  for idx, ox in enumerate(outrigger_xs, start=1):
    for side_name, sign in [("Esq", 1.0), ("Dir", -1.0)]:
      create_box(
          f"Patola_{idx}_{side_name}_Caixa", (0.32, 0.34, 0.34),
          (ox, sign * (CHASSIS_WIDTH / 2.0), chassis_z), col, mat_munk_yellow, parent=truck_root,
      )
      create_box(
          f"Patola_{idx}_{side_name}_Viga", (0.22, y_extended, 0.22),
          (ox, sign * (y_extended / 2.0), chassis_z - 0.02), col, mat_munk_yellow,
          parent=truck_root,
      )
      create_box(
          f"Patola_{idx}_{side_name}_Perna", (0.18, 0.18, leg_h),
          (ox, sign * y_extended, leg_h / 2.0), col, mat_dark_steel, parent=truck_root,
      )
      create_box(
          f"Patola_{idx}_{side_name}_Sapata", (0.40, 0.40, 0.06), (ox, sign * y_extended, 0.045),
          col, mat_dark_steel, parent=truck_root,
      )

  # 3. Torre, lança, telescópio, cabo e moitão
  slew_x = -(FRONT_OVERHANG + WB_1_2 - 0.15)
  slew_z = chassis_z + rail_h / 2.0 + 0.14

  slew_pivot = create_empty(
      "Munk_Slew_Pivot", (slew_x, 0.0, slew_z), col, parent=truck_root, size=0.6,
  )
  create_cylinder(
      "Munk_Coluna_Giro", 0.52, 0.95, (0.0, 0.0, 0.475), col, mat_munk_yellow, parent=slew_pivot,
      vertices=32,
  )

  boom_pivot = create_empty("Munk_Boom_Pivot", (0.0, 0.0, 0.85), col, parent=slew_pivot, size=0.5)
  base_boom_len = 5.4
  create_box(
      "Munk_Lanca_Base", (base_boom_len, 0.42, 0.48), (-base_boom_len / 2.0, 0.0, 0.0), col,
      mat_munk_yellow, parent=boom_pivot,
  )

  tele_ext = 2.0
  total_boom_reach = base_boom_len + tele_ext
  tele_pivot = create_empty(
      "Munk_Tele_Pivot", (-total_boom_reach, 0.0, 0.0), col, parent=boom_pivot, size=0.4,
  )
  tele_len = 4.2
  create_box(
      "Munk_Lanca_Telescopica", (tele_len, 0.32, 0.36), (tele_len / 2.0 - 0.3, 0.0, 0.0), col,
      mat_munk_yellow, parent=tele_pivot,
  )
  create_box(
      "Munk_Cabeca_Lanca", (0.65, 0.36, 0.40), (0.0, 0.0, 0.0), col, mat_munk_yellow,
      parent=tele_pivot,
  )

  hook_hang_pivot = create_empty(
      "Munk_Hook_Hang_Pivot", (0.0, 0.0, 0.0), col, parent=tele_pivot, size=0.3,
  )
  lim = hook_hang_pivot.constraints.new(type="LIMIT_ROTATION")
  lim.use_limit_x = True
  lim.use_limit_y = True
  lim.min_x = 0.0
  lim.max_x = 0.0
  lim.min_y = 0.0
  lim.max_y = 0.0
  lim.owner_space = "WORLD"

  cable_obj = create_cylinder(
      "Munk_Cabo_Aco", 0.025, 1.0, (0.0, 0.0, -0.5), col, mat_chrome, parent=hook_hang_pivot,
      vertices=12,
  )
  for v in cable_obj.data.vertices:
    v.co.z -= 0.5
  cable_obj.location = (0.0, 0.0, 0.0)

  hook_block_pivot = create_empty(
      "Munk_Hook_Block_Pivot", (0.0, 0.0, -1.2), col, parent=hook_hang_pivot, size=0.3,
  )
  create_box(
      "Munk_Moitao", (0.28, 0.18, 0.42), (0.0, 0.0, -0.21), col, mat_munk_yellow,
      parent=hook_block_pivot,
  )
  create_cylinder(
      "Munk_Gancho", 0.14, 0.06, (0.0, 0.0, -0.48), col, mat_chrome, parent=hook_block_pivot,
      rotation_euler=(math.radians(90.0), 0.0, 0.0), vertices=20,
  )

  crate_h = 1.0
  hook_attach = create_empty(
      "Munk_Hook_Attach", (0.0, 0.0, -0.55 - crate_h / 2.0), col, parent=hook_block_pivot,
      size=0.25,
  )

  # 4. Posicionamento das 4 câmeras fixas na estrutura do caminhão
  elev_low_rad = math.radians(28.0)
  elev_high_rad = math.radians(46.0)
  pivot_world_z = slew_z + 0.85
  reach_xy = total_boom_reach * math.cos(elev_low_rad)
  tip_low_z = pivot_world_z + total_boom_reach * math.sin(elev_low_rad)

  cable_down_len = tip_low_z - 0.55 - crate_h
  cable_up_len = 1.3
  pos_right = Vector((slew_x, -reach_xy, crate_h / 2.0))
  pos_left = Vector((slew_x, reach_xy, crate_h / 2.0))

  # Alvos apontados para cobrir a carga e as áreas de atenção e perigo
  target_right = Vector((slew_x, -7.5, 1.2))
  target_left = Vector((slew_x, 7.5, 1.2))

  cab_back_x = cab_cx - (cab_len / 2.0) - 0.08
  cam_cab_z = TOTAL_HEIGHT - 0.18
  cam_cab_y = (CAB_WIDTH / 2.0) - 0.12

  cam_cab_dir = create_fixed_camera(
      "Cam_Cabine_Dir", (cab_back_x, -cam_cab_y, cam_cab_z), target_right, col, truck_root,
      mat_cam_housing, lens_mm=18.0,
  )
  create_fixed_camera(
      "Cam_Cabine_Esq", (cab_back_x, cam_cab_y, cam_cab_z), target_left, col, truck_root,
      mat_cam_housing, lens_mm=18.0,
  )

  rear_cam_x = x_rear + 0.20
  rear_cam_y = (CHASSIS_WIDTH / 2.0) - 0.12
  rear_cam_z = chassis_z + rail_h / 2.0 + 0.55

  for side_name, sign, tgt in [("Dir", -1.0, target_right), ("Esq", 1.0, target_left)]:
    create_box(
        f"Suporte_Cam_Traseira_{side_name}", (0.06, 0.06, 0.45),
        (rear_cam_x, sign * rear_cam_y, rear_cam_z - 0.22), col, mat_dark_steel, parent=truck_root,
    )
    create_fixed_camera(
        f"Cam_Traseira_{side_name}", (rear_cam_x, sign * rear_cam_y, rear_cam_z), tgt, col,
        truck_root, mat_cam_housing, lens_mm=18.0,
    )

  scene.camera = cam_cab_dir

  # 5. Animação do braço mecânico e carga em loop (3 minutos)
  crate = create_box("Carga_Caixa", (1.2, 1.2, crate_h), pos_right, col, mat_crate)
  copy_loc = crate.constraints.new(type="COPY_LOCATION")
  copy_loc.target = hook_attach
  copy_loc.influence = 0.0

  def set_cable(length, frame):
    kf(cable_obj, "scale", length, frame, index=2)
    kf(hook_block_pivot, "location", -length, frame, index=2)

  def f(base_t, offset):
    return int(round(base_t + offset / VELOCIDADE_BRACO))

  t = 1
  while t < total_frames:
    # Fase 1: Pega na direita -> leva para a esquerda
    kf(slew_pivot, "rotation_euler", math.radians(90.0), f(t, 0), index=2)
    kf(boom_pivot, "rotation_euler", elev_low_rad, f(t, 0), index=1)
    set_cable(cable_down_len, f(t, 0))
    kf(crate, "location", pos_right, f(t, 0))
    copy_loc.influence = 1.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 0))

    kf(boom_pivot, "rotation_euler", elev_high_rad, f(t, 18), index=1)
    set_cable(cable_up_len, f(t, 18))

    kf(slew_pivot, "rotation_euler", math.radians(90.0), f(t, 8), index=2)
    kf(slew_pivot, "rotation_euler", math.radians(-90.0), f(t, 46), index=2)

    kf(boom_pivot, "rotation_euler", elev_high_rad, f(t, 38), index=1)
    set_cable(cable_up_len, f(t, 38))
    kf(boom_pivot, "rotation_euler", elev_low_rad, f(t, 56), index=1)
    set_cable(cable_down_len, f(t, 56))

    copy_loc.influence = 1.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 56))
    kf(crate, "location", pos_left, f(t, 56))
    copy_loc.influence = 0.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 57))

    set_cable(cable_down_len - 0.65, f(t, 60))
    set_cable(cable_down_len, f(t, 64))

    # Fase 2: Pega na esquerda -> leva para a direita
    copy_loc.influence = 0.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 64))
    copy_loc.influence = 1.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 65))

    kf(boom_pivot, "rotation_euler", elev_low_rad, f(t, 65), index=1)
    set_cable(cable_down_len, f(t, 65))
    kf(boom_pivot, "rotation_euler", elev_high_rad, f(t, 83), index=1)
    set_cable(cable_up_len, f(t, 83))

    kf(slew_pivot, "rotation_euler", math.radians(-90.0), f(t, 73), index=2)
    kf(slew_pivot, "rotation_euler", math.radians(90.0), f(t, 111), index=2)

    kf(boom_pivot, "rotation_euler", elev_high_rad, f(t, 103), index=1)
    set_cable(cable_up_len, f(t, 103))
    kf(boom_pivot, "rotation_euler", elev_low_rad, f(t, 121), index=1)
    set_cable(cable_down_len, f(t, 121))

    copy_loc.influence = 1.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 121))
    kf(crate, "location", pos_right, f(t, 121))
    copy_loc.influence = 0.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 122))

    set_cable(cable_down_len - 0.65, f(t, 125))
    set_cable(cable_down_len, f(t, 128))
    copy_loc.influence = 0.0
    copy_loc.keyframe_insert(data_path="influence", frame=f(t, 128))

    t = f(t, 129)

  for curve in crate.animation_data.action.fcurves:
    if curve.data_path == "location":
      for key in curve.keyframe_points:
        key.interpolation = "CONSTANT"

  smooth_fcurves([slew_pivot, boom_pivot, cable_obj, hook_block_pivot])

  # 6. Duas pessoas simulando intrusão (Fora -> Atenção -> Perigo -> Fora) em loop
  # Pessoa 1: entra pelo LADO DIREITO (Y negativo)
  p1_waypoints = [
      (truck_center_x - 1.5, -OUTSIDE_WAYPOINT_Y_M, 0.015),  # Totalmente fora
      (truck_center_x - 1.0, -8.5, 0.015),   # Área de atenção
      (truck_center_x - 0.5, -3.8, 0.015),   # Área de perigo / intrusão
      (truck_center_x + 1.5, -4.0, 0.015),   # Anda um pouco dentro da área vermelha
      (truck_center_x + 2.0, -9.0, 0.015),   # Sai para a área de atenção
      (truck_center_x - 1.5, -OUTSIDE_WAYPOINT_Y_M, 0.015),  # Sai completamente
  ]
  p1_actor = create_person(
      "Pessoa_1_Dir", p1_waypoints[0], col, "long-sleeve.glb", 1.75,
      usar_humanos=usar_humanos, blue_shirt=True,
  )
  animate_person_loop(
      *p1_actor, p1_waypoints, start_frame=40, total_frames=total_frames, speed_m_per_sec=1.4,
  )

  # Pessoa 2: entra pelo LADO ESQUERDO (Y positivo), intercalada
  p2_waypoints = [
      (truck_center_x + 1.5, OUTSIDE_WAYPOINT_Y_M, 0.015),   # Totalmente fora
      (truck_center_x + 1.0, 8.5, 0.015),    # Área de atenção
      (truck_center_x + 0.5, 3.8, 0.015),    # Área de perigo / intrusão
      (truck_center_x - 1.5, 4.0, 0.015),    # Anda um pouco dentro da área vermelha
      (truck_center_x - 2.0, 9.0, 0.015),    # Sai para a área de atenção
      (truck_center_x + 1.5, OUTSIDE_WAYPOINT_Y_M, 0.015),   # Sai completamente
  ]
  p2_actor = create_person(
      "Pessoa_2_Esq", p2_waypoints[0], col, "casual.glb", 1.68,
      usar_humanos=usar_humanos, blue_shirt=False,
  )
  animate_person_loop(
      *p2_actor, p2_waypoints, start_frame=160, total_frames=total_frames, speed_m_per_sec=1.3,
  )

  scene.frame_set(1)

  if CONFIGURAR_4_VIEWPORTS and not bpy.app.background:
    setup_4_camera_viewports()

  return col


if __name__ == "__main__":
  build_full_simulation()