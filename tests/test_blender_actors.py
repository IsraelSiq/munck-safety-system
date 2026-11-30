import shutil
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

BLENDER = shutil.which("blender")
REPO = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(BLENDER is None, reason="Blender não instalado")
def test_demo_actors_share_trajectory_and_animate():
    code = dedent("""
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
            positions = []
            for frame in (1, 180, 230, 469, 4320):
                scene.frame_set(frame)
                positions.append([tuple(root.location) for root in roots])
            trajectories.append(positions)
        assert trajectories[0] == trajectories[1]
        assert trajectories[0][0] != trajectories[0][2]
    """)
    result = subprocess.run(
        [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "--python-expr", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
