# 🏗️ MUNCK Safety System

> **POC de demonstração local para monitoramento de zonas de risco em operações com Caminhão Munck**
> Dois níveis de alerta | YOLO11n + ByteTrack | Dashboard local em tempo real | Demo com 4 câmeras simuladas (Blender)

**Esta é uma prova de conceito para demonstração local.** Não é um sistema pronto
para campo, não tem validação operacional nem certificação de segurança e não
deve ser usado como proteção de pessoas.

## 📊 Status Atual

| Componente | Status | Detalhes |
|-----------|--------|----------|
| **Detecção de pessoas** | ✅ IMPLEMENTADO | YOLO11n + ByteTrack, confirmação temporal + histerese |
| **Dois níveis de alerta** | ✅ IMPLEMENTADO | ATTENTION (N1) + CRITICAL (N2) |
| **Dashboard** | ✅ IMPLEMENTADO | MJPEG, SSE, SQLite; escuta só em loopback |
| **Retenção de evidências** | ✅ IMPLEMENTADO | Eventos, snapshots e JSONL descartados após `retention_days` |
| **Demo com 4 câmeras** | ✅ DISPONÍVEL | `config/blender_4cameras.json` com vídeos do Blender fora do Git |
| **EPI (PPE)** | 🧪 EXPERIMENTAL | Código presente; desabilitado por padrão, sem modelo no repositório |
| **Jetson Orin Nano** | 📋 PRÓXIMO | TensorRT, aguardando hardware |
| **CI** | ✅ ATIVO | GitHub Actions: pytest com cobertura mínima de 81%, pip-audit |

## 🎯 Arquitetura de Zonas

O sistema opera com **dois níveis de risco concêntricos** por câmera:

```
┌──────────────────────────────────────┐
│   ZONA N1 — ATENÇÃO (level: attention)│  → ATTENTION_START + beep suave
│   ┌──────────────────────────┐       │  → registro em log
│   │  ZONA N2 — PERIGO        │       │
│   │  (level: critical)       │       │  → INTRUSION_START + alarme pleno
│   │                          │       │  → snapshot + registro crítico
│   └──────────────────────────┘       │
└──────────────────────────────────────┘
```

**Futuro:** Zona N2 com raio dinâmico calculado pelo ângulo da lança via encoder.

## 🏃 Quick Start

### 1. Demo local travada (1 câmera simulada, CPU)

Em Linux x86_64 com Python 3.12 e [uv 0.13.10](https://docs.astral.sh/uv/getting-started/installation/):

```bash
bash scripts/setup_demo.sh
SDL_AUDIODRIVER=dummy .venv/bin/munck-safety --config config/demo.json --operation-active
```

`scripts/setup_demo.sh` cria a `.venv` a partir de `uv.lock` (`uv sync --locked`),
roda `pip check` e baixa o peso `yolo11n.pt` e um clipe de amostra para `videos/`,
conferindo o SHA-256 de cada arquivo contra `scripts/demo-assets.txt`. Detalhes em
[docs/INSTALL-DEMO.md](docs/INSTALL-DEMO.md).

### 2. Demo com 4 câmeras (vídeos do Blender)

Os quatro MP4 do Blender **não estão no Git**. Coloque-os em `videos/blender/`
com os nomes do manifesto e confira os checksums:

```bash
bash scripts/setup_demo.sh   # instala a .venv e baixa videos/yolo11n.pt
sha256sum --check scripts/blender-4cameras-checksums.txt
SDL_AUDIODRIVER=dummy .venv/bin/munck-safety --config config/blender_4cameras.json --operation-active
```

O manifesto `scripts/blender-4cameras-checksums.txt` lista `cam_frente_esq.mp4`,
`cam_frente_dir.mp4`, `cam_tras_esq.mp4` e `cam_tras_dir.mp4`. A configuração
tem uma zona N1 e uma N2 por câmera, snapshots ligados, EPI desligado e grava
evidências em `artifacts/blender_4cameras/`.

### 3. Câmera real com dois níveis (1 câmera)

```bash
python -m munck_safety.app --config config/1camera_two_zones.json --operation-active
```

### 4. Dashboard

```
http://127.0.0.1:8080
```

## 🔒 Dashboard só em loopback

O dashboard não tem autenticação nem TLS. Com `dashboard.enabled` verdadeiro,
`dashboard.host` precisa ser `127.0.0.1`, outro endereço IPv4 de loopback ou
`localhost`; qualquer outro valor (por exemplo `0.0.0.0`) é recusado ao carregar
a configuração. Não exponha a porta por proxy ou túnel.

Endpoints: `/`, `/api/events`, `/api/summary`, `/api/export.csv`,
`/snapshots/<arquivo>`, `/camera/<id>/stream` (MJPEG) e `/events/stream` (SSE).
`/snapshots/` serve apenas JPEGs da pasta `snapshots/` que estão registrados em
um evento.

## 🗂️ Evidências e retenção

- Cada execução grava em `alarm.artifacts_dir` (ou em `--evidence-dir`, que também
  leva o SQLite para essa pasta): `events.jsonl`, o banco SQLite e os snapshots
  em `snapshots/`. As pastas são criadas com permissão só do dono (0700) e
  links simbólicos são recusados.
- Snapshots são gravados em `INTRUSION_START` (N2) e `MODEL_UNAVAILABLE`, quando há frame e
  `alarm.save_snapshots` está ligado. JPGs de versões anteriores na raiz da pasta
  são movidos para `snapshots/` na partida.
- `dashboard.retention_days` (padrão 30, mínimo 1) vale para eventos do SQLite,
  snapshots e linhas do JSONL. O descarte roda na partida e depois a cada hora;
  as leituras do dashboard já ignoram eventos vencidos mesmo antes do descarte.
- `artifacts/` e `videos/` estão no `.gitignore`.

## ⚙️ Configuração de Zonas

Cada zona no JSON define seu nível de risco:

```json
{
  "zone_id": "zona_atencao",
  "camera_id": "cam_0",
  "label": "Área de Operação",
  "level": "attention",
  "points": [...]
},
{
  "zone_id": "zona_perigo",
  "camera_id": "cam_0",
  "label": "Zona de Perigo Iminente",
  "level": "critical",
  "points": [...]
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
| N1 — Atenção | `ATTENTION_START` | Beep curto (600 Hz no Windows) | ❌ | ✅ |
| N2 — Perigo | `INTRUSION_START` | Alarme (arquivo de som, ou 1000 Hz × 3 no Windows) | ✅ | ✅ |

## 🏗️ Arquitetura

```
Câmera (thread/câmera)
  → PersonDetector (YOLO11n + ByteTrack)
  → RulesEngine (zona ATTENTION ou CRITICAL)
  → AlarmManager (som diferenciado + snapshot + JSONL)
  → EventStore (SQLite)
  → DashboardServer (MJPEG + SSE, 127.0.0.1:8080)
```

## 🧪 Testes e CI

```bash
PYTHONPATH=src .venv/bin/python -m pytest tests -q --cov=munck_safety --cov-fail-under=81
```

O workflow **Python CI** (`.github/workflows/ci.yml`) roda em push e PR para `main`
com Python 3.12: instala as dependências de `uv.lock`, gera e instala o wheel,
valida `config/demo.json` e `scripts/setup_demo.sh`, roda o pytest com
cobertura mínima de 81% e audita as dependências com pip-audit. O Ruff roda
apenas como informativo.

## 📁 Configs disponíveis

| Arquivo | Descrição |
|---------|-----------|
| `config/demo.json` | Demo local travada: 1 clipe de amostra, CPU, snapshots desligados |
| `config/blender_4cameras.json` | 4 vídeos do Blender, N1+N2 por câmera |
| `config/1camera_two_zones.json` | 1 câmera, 2 zonas (N1+N2) |
| `config/example.json` | 4 câmeras, múltiplas zonas |
| `config/poc-single-camera.json` | POC mínima, 1 câmera + 1 zona |

---

GitHub: https://github.com/IsraelSiq/munck-safety-system
