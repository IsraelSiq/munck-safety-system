# 🏗️ MUNCK Safety System v0.3.0

> **Sistema de Monitoramento e Detecção de Intrusões para Operações com Caminhão Munck**  
> Dois níveis de alerta | Simulação 3D (Blender) | YOLO11 + ByteTrack | Dashboard em tempo real | Pronto para Jetson Orin Nano

## 📊 Status Atual

| Componente | Status | Detalhes |
|-----------|--------|----------|
| **Detecção de Intrusão** | ✅ PRODUÇÃO | YOLO11n + ByteTrack, confirmação temporal + histerese |
| **Dois Níveis de Alerta** | ✅ IMPLEMENTADO | ATTENTION (zona geral) + CRITICAL (perigo iminente) |
| **Dashboard** | ✅ IMPLEMENTADO | MJPEG streaming, SSE eventos em tempo real, SQLite |
| **EPI (PPE)** | ✅ IMPLEMENTADO | Detecção de capacete/colete por zona |
| **Simulação 3D** | ✅ DISPONÍVEL | Cena Blender com munck, zonas e câmeras |
| **Jetson Orin Nano** | 📋 PRÓXIMO | TensorRT, aguardando hardware |
| **Testes** | ✅ 56/56 PASSANDO | pytest |

## 🎯 Arquitetura de Zonas (v0.3.0)

O sistema opera com **dois níveis de risco concêntricos** por câmera:

```
┌──────────────────────────────────────┐
│   ZONA N1 — ATENÇÃO (level: attention)│  raio total da lança (~16m)
│   ┌──────────────────────────┐       │  → ATTENTION_START + beep suave
│   │  ZONA N2 — PERIGO        │       │  → registro em log
│   │  (level: critical)       │       │
│   │  raio fixo ~5m           │       │  → INTRUSION_START + alarme pleno
│   │  próximo ao caminhão     │       │  → snapshot + registro crítico
│   └──────────────────────────┘       │
└──────────────────────────────────────┘
```

**Futuro:** Zona N2 com raio dinâmico calculado pelo ângulo da lança via encoder.

## 🏃 Quick Start

### 1. Configuração com dois níveis de alerta (1 câmera)
```powershell
python -m munck_safety.app --config config/1camera_two_zones.json --operation-active
```

### 2. Simulação com 4 câmeras
```powershell
python scripts/simulate_4cameras.py \
  --videos videos/cam0.mp4 videos/cam1.mp4 videos/cam2.mp4 videos/cam3.mp4 \
  --config config/example.json
```

### 3. Dashboard
```
http://localhost:8080
```

## 🎮 Simulação 3D (Blender)

Ambiente virtual para validação do sistema sem hardware físico:

```
munck_blender_scene.py  ← rodar dentro do Blender 4.2 LTS
```

**Cena inclui:**
- Caminhão munck esquemático (8m × 2.5m, lança 19.2m a 30°)
- Zona N1 — Atenção: círculo vermelho, raio ~16.6m
- Zona N2 — Perigo iminente: círculo laranja, raio 5m
- 4 câmeras estratégicas (frontal, lateral lança, traseira, aérea)
- 2 pessoas animadas cruzando as zonas (250 frames @ 30fps)

**Referência:** Madal 10T / HIAB 165 — mercado brasileiro médio  
Alcance: 12m horizontal / 15m vertical (ângulo máximo 51.3°)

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

Calibre os polígonos com:
```powershell
python scripts/calibrate_zone.py --source <video_ou_camera> --camera-id cam_0
```

## 🔊 Comportamento de Alarme

| Nível | Evento | Som | Snapshot | Log |
|-------|--------|-----|----------|-----|
| N1 — Atenção | `ATTENTION_START` | Beep 600Hz × 1 | ❌ | ✅ |
| N2 — Perigo | `INTRUSION_START` | Beep 1000Hz × 3 | ✅ | ✅ |

## 🏗️ Arquitetura

```
Câmera (thread/câmera)
  → PersonDetector (YOLO11n + ByteTrack)
  → RulesEngine (zona ATTENTION ou CRITICAL)
  → AlarmManager (som diferenciado + snapshot + JSONL)
  → EventStore (SQLite)
  → DashboardServer (MJPEG + SSE, porta 8080)
```

## 🧪 Testes

```powershell
python -m pytest tests/ -v
```

## 📁 Configs disponíveis

| Arquivo | Descrição |
|---------|-----------|
| `config/1camera_two_zones.json` | 1 câmera, 2 zonas (N1+N2) — **recomendado para início** |
| `config/example.json` | 4 câmeras, múltiplas zonas |
| `config/poc-single-camera.json` | POC mínima, 1 câmera + 1 zona |

---

**Desenvolvido para Operações de Guindaste Seguras**  
GitHub: https://github.com/IsraelSiq/munck-safety-system
