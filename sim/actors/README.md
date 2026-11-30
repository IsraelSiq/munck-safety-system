# Atores CC0

Modelos e ciclos de caminhada de **Quaternius**, licenciados em
[CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/):

| Arquivo | Modelo e ação de origem | Página e licença do autor |
|---|---|---|
| `long-sleeve.glb` | `Smooth_Male_LongSleeve.blend`, `Man_Walk` | [Animated Men Pack, fevereiro de 2019](https://quaternius.com/packs/animatedmen.html) |
| `casual.glb` | `Smooth_Female_Casual.blend`, `Female_Walk` | [Animated Women Pack, fevereiro de 2019](https://quaternius.com/packs/animatedwomen.html) |

Os arquivos Blender vieram da [cópia dos pacotes de fevereiro de 2019,
rev. `dea756b`](https://github.com/beep2bleep/FreeAssetsByKenneyNLandQuaternius/tree/dea756baf3b3a4889d8c245e456a4791f961578a),
nas pastas `Animated Men Characters` e `Animated Women Characters`.
Cada GLB foi exportado no Blender 4.2.23, a 24 FPS, com apenas a ação de
caminhada ativa, assada no esqueleto. As cores difusas originais dos materiais
foram convertidas para Principled BSDF sem texturas externas. A escala é
normalizada na cena, não no arquivo de origem.

`sim/operacao.py` usa esses modelos com `USAR_HUMANOS = True` por padrão;
`sim/gerar.py` habilita esse modo explicitamente ao gerar o
[benchmark sintético](../../docs/BENCHMARK.md). Os GLB são ativos da
cena, não os MP4s da demonstração.

- `long-sleeve.glb` — SHA-256 `bc893094347391f0e442256e074f56d210e9f91a29542e9ea9cf13ece299c66c`
- `casual.glb` — SHA-256 `31ad8a45675379953dadb7cf31656f74be986553b2a36b1d0f6f05717b47eb9e`
