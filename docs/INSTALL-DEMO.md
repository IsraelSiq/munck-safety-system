# Instalação local — demonstração Munck

Esta POC local de demonstração usa **uma câmera simulada por arquivo**,
detecção de pessoas em CPU e o dashboard integrado em `127.0.0.1:8080`.
As zonas são ilustrativas, sem calibração de campo. Não use para segurança
operacional. EPI, alarmes sonoros e câmeras reais não fazem parte deste perfil.

**Não inicie o legado `web_server.py`.** Ele usa a porta 5000, sem
autenticação, e pode escutar em `0.0.0.0:5000` se configurado para todas
as interfaces. Use só o dashboard integrado na porta 8080.

## Instalar e executar

Em Linux x86_64, use Python 3.12, Git, Bash, curl, sha256sum e
[uv 0.13.10](https://docs.astral.sh/uv/getting-started/installation/). Não é
necessário Docker, GPU ou uma sessão gráfica.

O QA conferiu o instalador em Ubuntu 22.04.5 LTS para preparar o ensaio
de quatro câmeras. O comando com `config/demo.json` abaixo é da demo
auxiliar, não o comando aprovado nesse ensaio.

Na raiz de um clone do repositório:

```bash
bash scripts/setup_demo.sh
SDL_AUDIODRIVER=dummy .venv/bin/munck-safety --config config/demo.json --operation-active
```

O script cria/sincroniza `.venv` a partir de `uv.lock`, incluindo o pip
(mínimo 26.2.0) e as ferramentas de build. O uv faz a instalação inicial sem
usar o pip do sistema. O script executa `pip check` e verifica os arquivos
baixados contra `scripts/demo-assets.txt`. Se um arquivo existente falhar na
verificação, remova-o e repita a instalação. Para um teste sem cache de pacotes,
use `UV_NO_CACHE=1 bash scripts/setup_demo.sh` em um clone novo.

Abra <http://127.0.0.1:8080/>. A aplicação também oferece o resumo em
`/api/summary` e o MJPEG em `/camera/cam_demo/stream`. O perfil habilita
`loop: true`: a captura reabre o clipe ao chegar ao fim, sem seguir seu
ritmo de exibição. Para parar, use Ctrl+C. Não use a duração da sessão
como medida de desempenho.

O perfil escuta somente em loopback. Não exponha a porta por proxy ou túnel.
O painel permite ativar e desativar as regras de zona sem parar a captura
nem reiniciar o app, pois este perfil habilita `dashboard.allow_operation_toggle`.
Os snapshots estão desabilitados e os eventos ficam em `artifacts/demo/`,
fora do Git. Para limpar os dados da demo, pare a aplicação e remova apenas
esse diretório.

## Origem dos arquivos

- **YOLO11n**: [Ultralytics Assets, release v8.3.0](https://github.com/ultralytics/assets/releases/tag/v8.3.0),
  pesos `yolo11n.pt`. [Licença AGPL-3.0 da Ultralytics](https://www.ultralytics.com/license).
- **Clipe com pessoas**: `People-counting-compressed.mp4`, amostra oficial do
  [Ultralytics Assets, release v0.0.0](https://github.com/ultralytics/assets/releases/tag/v0.0.0);
  [licença AGPL-3.0 do repositório de assets](https://github.com/ultralytics/assets/blob/main/LICENSE).

Os links diretos e os SHA-256 estão no manifesto. A configuração usa os arquivos
verificados em `videos/`, que não são versionados.

O instalador não baixa os quatro MP4s do Blender. Para esse perfil, obtenha
os originais com a equipe, salve-os em `videos/blender/` e confira
`sha256sum --check scripts/blender-4cameras-checksums.txt` na raiz do clone.
Só inicie o app depois que os quatro passarem na verificação. Veja o
[roteiro de quatro câmeras](ROTEIRO_DEMO_POC.md) para executar o perfil
ensaiado pelo QA.

## Preview e calibração (opcionais, com interface gráfica)

Use outra venv em uma sessão gráfica Linux com as bibliotecas de Qt/X11 do
sistema (no Ubuntu, inclua `libgl1` e `libxcb-cursor0`). A variante GUI roda
a partir de `src/` sem instalar o pacote: o wheel exige as distribuições
headless, que não podem coexistir com as GUI na mesma venv.

```bash
UV_PROJECT_ENVIRONMENT=artifacts/gui-venv uv sync --locked --python 3.12 \
  --group gui --group bootstrap --no-dev --no-install-project \
  --no-install-package opencv-python-headless --no-install-package ultralytics-opencv-headless
mkdir -p artifacts/demo
artifacts/gui-venv/bin/python scripts/calibrate_zone.py --source videos/People-counting-compressed.mp4 --camera-id cam_demo --output artifacts/demo/zones.json
PYTHONPATH=src SDL_AUDIODRIVER=dummy artifacts/gui-venv/bin/python -m munck_safety.app \
  --config config/demo.json --show-preview --operation-active
```

Use o clipe baixado no passo anterior. Para gravar a calibração, marque no
mínimo três vértices e pressione Enter. As zonas exportadas não alteram a
configuração da demo.

## Dependências e CI

`pyproject.toml` contém as faixas e `uv.lock` fixa as resoluções e hashes dos
dois perfis para Linux x86_64/Python 3.12. O pacote declara suporte apenas à
série 3.12. Atualize o lock com a mesma versão do uv. A instalação padrão usa as
distribuições `ultralytics-opencv-headless` e `opencv-python-headless`; o grupo
`gui` usa `ultralytics` e `opencv-python`. O lock usa wheels de CPU do
índice do PyTorch. `pip install .` instala o pacote sem o legado; o
`requirements.txt` também instala o extra `web` para o servidor Flask legado.
Nenhuma das duas opções com pip usa o lock nem o índice CPU.

O check **Python CI / Python 3.12 checks** testa com pytest e importa o wheel
instalado, verifica a configuração local e audita com pip-audit as versões
instaladas do lock, incluindo pip, setuptools, wheel e build. Somente para
consultar os avisos do PyPI, a auditoria
usa a versão pública de PyTorch/torchvision (sem o sufixo `+cpu`); a instalação
continua usando os wheels CPU do lock. A cobertura mínima do pytest é 81%
e o Ruff é obrigatório.
