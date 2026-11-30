import shutil
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

BLENDER = shutil.which("blender")
REPO = Path(__file__).resolve().parents[1]


def run_in_blender(code):
    result = subprocess.run(
        [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "--python-expr", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(BLENDER is None, reason="Blender não instalado")
def test_demo_actors_share_trajectory_and_animate():
    code = dedent("""
        import math
        import sys
        import bpy
        sys.path.insert(0, "sim")
        import operacao

        scene = bpy.context.scene
        trajectories = []
        for humans in (False, True):
            operacao.USAR_HUMANOS = humans
            operacao.build_full_simulation()
            roots = [bpy.data.objects[name] for name in ("Pessoa_1_Dir", "Pessoa_2_Esq")]
            for root in roots:
                rigs = [child for child in root.children_recursive if child.type == "ARMATURE"]
                assert bool(rigs) == humans
                if humans:
                    assert rigs[0].animation_data.nla_tracks[0].strips
                else:
                    leg = bpy.data.objects[root.name + "_PernaEsq_Pivot"]
                    scene.frame_set(180)
                    angle = leg.rotation_euler.y
                    scene.frame_set(194)
                    assert leg.rotation_euler.y != angle
                action = root.animation_data.action
                rotations = action.fcurves.find("rotation_euler", index=2)
                positions = action.fcurves.find("location")
                keys = list(positions.keyframe_points)[:3]
                start, junction, end = (int(key.co.x) for key in keys)
                path = []
                for frame in (start, junction, end):
                    scene.frame_set(frame)
                    path.append(root.location.copy())
                incoming, outgoing = path[1] - path[0], path[2] - path[1]
                arrival = math.atan2(incoming.y, incoming.x)
                departure = math.atan2(outgoing.y, outgoing.x)
                for frame in (junction - 12, junction):
                    assert math.isclose(rotations.evaluate(frame), arrival, abs_tol=1e-6)
                assert math.isclose(rotations.evaluate(junction + 1), departure, abs_tol=1e-6)
            positions = []
            for frame in (1, 180, 230, 469, 4320):
                scene.frame_set(frame)
                positions.append([tuple(root.location) for root in roots])
            trajectories.append(positions)
        assert trajectories[0] == trajectories[1]
        assert trajectories[0][0] != trajectories[0][2]
    """)
    run_in_blender(code)


@pytest.mark.skipif(BLENDER is None, reason="Blender não instalado")
@pytest.mark.parametrize("speed", [0.5, 1.0])
def test_crate_holds_position_from_release_through_pickup(speed):
    code = dedent("""
        import sys
        import bpy
        sys.path.insert(0, "sim")
        import operacao

        operacao.VELOCIDADE_BRACO = speed
        operacao.build_full_simulation()
        scene = bpy.context.scene
        crate = bpy.data.objects["Carga_Caixa"]
        hook = crate.constraints[0]
        influences = crate.animation_data.action.fcurves.find(hook.path_from_id("influence"))
        keys = list(influences.keyframe_points)
        for attached, released in zip(keys, keys[1:]):
            if attached.co.y != 1 or released.co.y != 0:
                continue
            start, end = int(attached.co.x), int(released.co.x)
            scene.frame_set(start)
            placed = crate.matrix_world.translation.copy()
            for half_frame in range(2 * start + 1, 2 * end + 1):
                frame, half = divmod(half_frame, 2)
                scene.frame_set(frame, subframe=half / 2)
                assert (crate.matrix_world.translation.xy - placed.xy).length < 1e-5
            assert (crate.matrix_world.translation - placed).length < 1e-5
        for released, picked_up in zip(keys, keys[1:]):
            if released.co.y != 0 or picked_up.co.y != 1:
                continue
            scene.frame_set(int(released.co.x))
            placed = crate.matrix_world.translation.copy()
            for frame in range(int(released.co.x) + 1, int(picked_up.co.x)):
                scene.frame_set(frame)
                assert 0 <= hook.influence < 1
                assert (crate.matrix_world.translation - placed).length < 1e-6
            scene.frame_set(int(picked_up.co.x))
            assert hook.influence == 1
            assert (crate.matrix_world.translation - placed).length < 1e-5
    """)
    run_in_blender(f"speed = {speed!r}\n{code}")
