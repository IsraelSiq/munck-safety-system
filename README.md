# 🏗️ MUNCK Safety System

> **POC local de demonstração de monitoramento de zonas de risco em operações com Caminhão Munck**
> Dois níveis de alerta | YOLO11n + ByteTrack | Dashboard local em tempo real | Demo com 4 câmeras simuladas (Blender)

**Esta é uma prova de conceito para demonstração local.** Não é um sistema pronto
para campo, não tem validação operacional nem certificação de segurança e não
deve ser usado como proteção de pessoas. Use o dashboard integrado em
[127.0.0.1:8080](http://127.0.0.1:8080/). **Não inicie o legado
`web_server.py`: ele escuta em `0.0.0.0:5000`, em todas as interfaces.**

> **Rascunho — comandos e status aguardam aceite do QA.**

## 📊 Status Atual

| Componente | Status | Detalhes |
|-----------|--------|----------|
| **Detecção de pessoas** | ✅ IMPLEMENTADO | YOLO11n + ByteTrack, confirmação temporal + histerese |
| **Dois níveis de alerta** | ✅ IMPLEMENTADO | ATTENTION (N1) + CRITICAL (N2) |
| **Dashboard** | ✅ IMPLEMENTADO | MJPEG, SSE, SQLite; escuta só em loopback |
| **Controles da demo** | ✅ IMPLEMENTADO | Faixas N1/N2, reconhecimento visual e alternância local da operação com opt-in |
| **Retenção de evidências** | ✅ IMPLEMENTADO | Eventos, snapshots e JSONL descartados após `retention_days` |
| **Demo com 4 câmeras** | ✅ DISPONÍVEL | `config/blender_4cameras.json` com vídeos do Blender fora do Git |
| **EPI (PPE)** | 🧪 EXPERIMENTAL | Código presente; desabilitado por padrão, sem modelo no repositório |
| **Jetson Orin Nano** | 📋 PRÓXIMO | TensorRT, aguardando hardware |
| **CI** | ✅ ATIVO | GitHub Actions: pytest com cobertura mínima de 81%, Ruff e pip-audit |
| **Benchmark sintético** | ✅ IMPLEMENTADO | Render Blender, replay sincronizado em CPU e métricas; jobs dependem dos assets |

## 🎯 Arquitetura de Zonas

O sistema avalia **polígonos estáticos independentes** por câmera. As zonas
podem se sobrepor, como neste exemplo, mas não precisam ser concêntricas;
um mesmo track pode disparar alertas nos dois níveis.

A referência de Israel usa 16 m para atenção (N1) e 5 m das bordas do
caminhão para perigo (N2). Na cena do benchmark, os 16 m são medidos
a partir do centro e os 5 m a partir do contorno do chassi. Os perfis do app
usam polígonos na imagem, não calculam distâncias em metros. Veja
[a modelagem e seus limites](docs/MUNCK-MODEL.md).

```
┌──────────────────────────────────────┐
│   ZONA N1 — ATENÇÃO (level: attention)│  → ATTENTION_START + som se disponível
│   ┌──────────────────────────┐       │  → registro em log
│   │  ZONA N2 — PERIGO        │       │
│   │  (level: critical)       │       │  → INTRUSION_START + som
│   │                          │       │  → snapshot (se ativo) + registro crítico
│   └──────────────────────────┘       │
└──────────────────────────────────────┘
```

O código atual não calcula raio nem ângulo da lança. O centro inferior da
caixa da pessoa precisa estar estritamente dentro do polígono; a borda não
conta. Por padrão são 3 quadros processados para confirmar a entrada, 5 sem
o track na zona para confirmar a saída e 10 s de cooldown por zona e track.

## 🏃 Quick Start

### 1. Demo local travada (1 câmera simulada, CPU)

Em Linux x86_64 com Python 3.12 e [uv 0.13.10](https://docs.astral.sh/uv/getting-started/installation/),
execute na raiz do clone:

```bash
bash scripts/setup_demo.sh
SDL_AUDIODRIVER=dummy .venv/bin/munck-safety --config config/demo.json --operation-active
```

`scripts/setup_demo.sh` cria a `.venv` a partir de `uv.lock` (`uv sync --locked`),
roda `pip check` e baixa o peso `yolo11n.pt` e um clipe de amostra para `videos/`,
conferindo o SHA-256 de cada arquivo contra `scripts/demo-assets.txt`. Detalhes em
[docs/INSTALL-DEMO.md](docs/INSTALL-DEMO.md).

### 2. Demo com 4 câmeras (vídeos do Blender)

Os quatro MP4 do Blender **não estão no Git** e não são baixados pelo
instalador. Obtenha os originais com a equipe, coloque-os em `videos/blender/`
com os nomes do manifesto e só inicie o app se a verificação listar os quatro
arquivos como `OK`:

```bash
bash scripts/setup_demo.sh   # instala a .venv e baixa os ativos da demo de uma câmera
sha256sum --check scripts/blender-4cameras-checksums.txt
SDL_AUDIODRIVER=dummy .venv/bin/munck-safety --config config/blender_4cameras.json --operation-active
```

O manifesto `scripts/blender-4cameras-checksums.txt` lista `cam_frente_esq.mp4`,
`cam_frente_dir.mp4`, `cam_tras_esq.mp4` e `cam_tras_dir.mp4`. A configuração
tem uma zona N1 e uma N2 por câmera, snapshots ligados, EPI desligado e grava
evidências em `artifacts/blender_4cameras/`. O perfil já habilita o controle
de operação e repete cada MP4 ao terminar, sem sincronizar os reinícios.
Encerre com Ctrl+C. Veja o [roteiro da demonstração](docs/ROTEIRO_DEMO_POC.md).

### 3. Câmera real com dois níveis (1 câmera)

```bash
.venv/bin/munck-safety --config config/1camera_two_zones.json --operation-active
```

### 4. Dashboard

```
http://127.0.0.1:8080
```

### Opções do app

Use `munck-safety` ou `python -m munck_safety.app` no ambiente instalado.

| Opção | Efeito |
|---|---|
| `--config ARQUIVO` | Carrega o JSON; padrão: `config/example.json`. |
| `--source FONTE` | Troca a fonte da primeira câmera: índice, arquivo ou URL RTSP. |
| `--operation-active` | Inicia com as regras de zona ativas. Sem a opção, inicia com a operação inativa; captura e saúde continuam, mas não há alertas de zona nem avaliação de EPI na zona enquanto estiver inativa. |
| `--evidence-dir PASTA` | Redireciona JSONL, snapshots e SQLite (`events.db`); remove espaços nas extremidades e rejeita valor vazio. |
| `--show-preview` | Mostra detecções e zonas em uma janela OpenCV; requer o ambiente separado com GUI. |

## 🔒 Dashboard só em loopback

O dashboard não tem autenticação nem TLS. Com `dashboard.enabled` verdadeiro,
`dashboard.host` precisa ser `127.0.0.1`, outro endereço IPv4 de loopback ou
`localhost`; qualquer outro valor (por exemplo `0.0.0.0`) é recusado ao carregar
a configuração. Não exponha a porta por proxy ou túnel.

Endpoints: `/`, `/api/events`, `/api/summary`, `/api/export.csv`,
`/snapshots/<arquivo>`, `/camera/<id>/stream` (MJPEG) e `/events/stream` (SSE).
`/snapshots/` serve apenas JPEGs da pasta `snapshots/` que estão registrados em
um evento.

O painel mostra o estado da operação, da conexão SSE e de cada câmera
separadamente. A faixa âmbar é de atenção (N1); a vermelha é de intrusão (N2)
e tem prioridade. **Reconhecer** oculta o nível exibido no navegador, sem
encerrar o alerta nem desativar a operação.

Quando `dashboard.allow_operation_toggle` é `true`, a página pode ativar
ou desativar as regras via `POST /api/operation`; esse controle local está
habilitado em `config/demo.json` e `config/blender_4cameras.json` e
desligado por padrão. Não controla o Munck, a captura nem a inferência de pessoas.

## 🗂️ Evidências e retenção

- `alarm.artifacts_dir` guarda `events.jsonl` e os JPGs em `snapshots/`;
  `dashboard.db_path` define o SQLite separadamente. `--evidence-dir`
  reúne os três na mesma pasta. A pasta de evidências e `snapshots/` usam
  permissão só do dono (0700) e não podem ser links simbólicos.
- Snapshots são gravados em `INTRUSION_START` (N2) e `MODEL_UNAVAILABLE`, quando há frame e
  `alarm.save_snapshots` está ligado. JPGs de versões anteriores na raiz da pasta
  são movidos para `snapshots/` na partida.
- `dashboard.retention_days` (padrão 30, mínimo 1) vale para eventos do SQLite,
  snapshots e linhas do JSONL. O descarte roda na partida e depois a cada hora;
  as leituras do dashboard já ignoram eventos vencidos mesmo antes do descarte.
- `artifacts/` e `videos/` estão no `.gitignore`.

## ⚙️ Configuração de Zonas

Cada zona no JSON define seu nível de risco (`critical` se omitido) e ao
menos três vértices com coordenadas normalizadas de 0 a 1. Exemplo de
entrada para a lista `zones`:

```json
{
  "zone_id": "zona_atencao",
  "camera_id": "cam_0",
  "label": "Área de Operação",
  "level": "attention",
  "points": [{"x": 0.1, "y": 0.9}, {"x": 0.5, "y": 0.2}, {"x": 0.9, "y": 0.9}]
}
```

IDs de câmera e de zona repetidos são recusados ao carregar a configuração.

Calibre os polígonos com (requer o ambiente GUI descrito em [docs/INSTALL-DEMO.md](docs/INSTALL-DEMO.md)):
```bash
python scripts/calibrate_zone.py --source <video_ou_camera> --camera-id cam_0
```

## 🔊 Comportamento de Alarme

| Nível | Evento | Som | Snapshot | Log |
|-------|--------|-----|----------|-----|
| N1 — Atenção | `ATTENTION_START` / `ATTENTION_END` | Na entrada: tom de 600 Hz via winsound, campainha do terminal com pygame ou silêncio no fallback | ❌ | ✅ |
| N2 — Perigo | `INTRUSION_START` / `INTRUSION_END` | Na entrada: arquivo via pygame (ou campainha sem arquivo), três tons de 1000 Hz via winsound ou campainha no fallback | Entrada, se habilitado | ✅ |

## 🏗️ Arquitetura

```
Câmera (thread/câmera)
  → PersonDetector (YOLO11n + ByteTrack)
  → RulesEngine (zona ATTENTION ou CRITICAL)
  → AlarmManager (som diferenciado + snapshot + JSONL)
  → EventStore (SQLite)
  → DashboardServer (MJPEG + SSE, 127.0.0.1:8080)
```

Veja a [arquitetura e a API](docs/ARCHITECTURE.md), o [roteiro da POC com
uma câmera](docs/POC-v0.1.md) e a [demo Flask opcional](docs/CLOUD_DEMO.md),
separada do dashboard integrado.

## 🧪 Testes e CI

```bash
PYTHONPATH=src .venv/bin/python -m pytest tests -q --cov=munck_safety --cov-fail-under=81
```

O workflow **Python CI** (`.github/workflows/ci.yml`) roda em push e PR para `main`
com Python 3.12: instala as dependências de `uv.lock`, gera e instala o wheel,
valida `config/demo.json` e `scripts/setup_demo.sh`, roda o pytest com
cobertura mínima de 81%, exige aprovação do Ruff e audita as dependências
com pip-audit.

O [benchmark sintético](docs/BENCHMARK.md) é separado da demonstração:
reproduz os quatro vídeos sincronizados pelo relógio do vídeo e mede detecção
e eventos lógicos, não desempenho ou segurança em campo.

## 📁 Configs disponíveis

| Arquivo | Descrição |
|---------|-----------|
| `config/demo.json` | 1 clipe de amostra em loop, CPU, snapshots desligados e controle local da operação |
| `config/blender_4cameras.json` | 4 vídeos do Blender em loop, N1+N2 por câmera e controle local da operação |
| `config/1camera_two_zones.json` | 1 câmera, 2 zonas (N1+N2) |
| `config/1camera_real.json` | Webcam 0, uma zona crítica; confirmação em 2 quadros, confiança 0,25 |
| `config/2cameras_real.json` | Webcams 0 e 1, uma zona crítica por câmera |
| `config/example.json` | Webcams 0 a 3, uma zona de atenção por câmera; detector EPI desabilitado |
| `config/poc-single-camera.json` | POC mínima, 1 câmera + 1 zona |

---

GitHub: https://github.com/IsraelSiq/munck-safety-system
