# 🏗️ MUNCK Safety System — v0.2.0

> Sistema auxiliar de sinalização para operações com caminhão Munck: detecção de pessoas, dois níveis de alerta e dashboard local em tempo real.

**Prova de conceito:** o sistema não controla nem interrompe a máquina, não é certificado e não substitui isolamento de área ou outros controles de segurança. O uso em campo, o desempenho no Jetson Orin Nano e a detecção de EPI com um modelo adequado ainda precisam de validação.

## 🏃 Início rápido

Na raiz do repositório, com Python 3.10 ou superior em um ambiente virtual:

```bash
python -m pip install -e .
python -m munck_safety.app --config config/poc-single-camera.json --operation-active
```

A POC usa a webcam `"0"`, uma zona crítica de exemplo e o dashboard em [127.0.0.1:8080](http://127.0.0.1:8080). Calibre a zona antes de testar. O detector usa pesos YOLO11n em CPU por padrão (o Ultralytics pode baixar os pesos se não estiverem disponíveis localmente) e o rastreador padrão da versão instalada do Ultralytics.

| Opção de `munck-safety` / `python -m munck_safety.app` | Efeito |
|---|---|
| `--config ARQUIVO` | Carrega o JSON; padrão: `config/example.json`. |
| `--source FONTE` | Troca a fonte da **primeira** câmera: índice, arquivo ou URL RTSP. |
| `--operation-active` | Habilita as regras de zona na inicialização. Sem a opção, a captura e os eventos de saúde continuam, mas não há alertas de zona nem avaliação de EPI na zona. |
| `--evidence-dir PASTA` | Reúne `events.jsonl`, snapshots e `events.db` na pasta indicada; espaços nas pontas são removidos e valor vazio é rejeitado. |
| `--show-preview` | Abre janelas OpenCV com detecções e zonas; exige OpenCV com suporte a GUI (não apenas a variante headless) e sessão gráfica. O dashboard não exige GUI no servidor. |

O processo não termina automaticamente ao fim de um vídeo. Confirme os resultados e encerre com `Ctrl+C`. Veja o [roteiro completo da POC](docs/POC-v0.1.md).

## 🎯 Zonas e níveis de alerta

Cada zona é um polígono estático no quadro de uma câmera, com pelo menos três pontos `{"x": ..., "y": ...}` normalizados entre 0 e 1. O centro inferior da caixa da pessoa deve estar **dentro** do polígono; a borda não conta. As zonas são independentes: não precisam ser concêntricas e uma pessoa pode disparar os dois níveis quando os polígonos se sobrepõem.

| Nível da zona | Entrada / saída | Som na entrada | Snapshot na entrada |
|---|---|---|---|
| `attention` | `ATTENTION_START` (WARNING) / `ATTENTION_END` (INFO) | Um tom de 600 Hz com winsound, campainha do terminal com pygame, ou silêncio sem esses backends | Não |
| `critical` (padrão) | `INTRUSION_START` (CRITICAL) / `INTRUSION_END` (INFO) | Arquivo configurado com pygame (ou campainha do terminal sem arquivo válido); três tons de 1000 Hz com winsound; campainha no último fallback | Sim, se habilitado e houver frame |

A confirmação e a saída usam quadros **processados** consecutivos (padrão: 3 dentro e 5 sem o track na zona); o cooldown de 10 s por zona e track limita novas entradas. Eventos de ambos os níveis são registrados no JSONL e no SQLite. Não há cálculo automático de raio, ângulo da lança ou zona dinâmica.

Veja [como calibrar](docs/MUNCK-MODEL.md#calibração-de-zonas) e [as opções de configuração](docs/ARCHITECTURE.md#configuração-json).

## 📹 Fontes e configurações

| Arquivo | Fontes e zonas de exemplo |
|---|---|
| `config/poc-single-camera.json` | Webcam 0; uma zona crítica; dashboard em loopback. |
| `config/1camera_two_zones.json` | Webcam 0; uma zona de atenção e outra crítica. |
| `config/1camera_real.json` | Webcam 0; uma zona crítica; confirmação em 2 quadros, confiança 0,25. |
| `config/2cameras_real.json` | Webcams 0 e 1; uma zona crítica por câmera. |
| `config/example.json` | Webcams 0 a 3; uma zona **de atenção** por câmera; requisitos de EPI de exemplo, com detector EPI desabilitado. |

O dashboard embutido usa HTTP (MJPEG para vídeo, SSE para eventos). **Não tem autenticação:** use `dashboard.host: "127.0.0.1"` para testes locais; os exemplos, exceto a POC, escutam em `0.0.0.0`. Consulte [os endpoints](docs/ARCHITECTURE.md#dashboard-integrado-http) e [a demo web opcional](docs/CLOUD_DEMO.md).

Para exercitar quatro fontes sem câmeras, ajuste o host e calibre as zonas de uma cópia de `config/example.json` salva como `config/local_4cameras.json`. Informe os vídeos na ordem: frente esquerda, frente direita, traseira esquerda e traseira direita.

```bash
python scripts/simulate_4cameras.py --config config/local_4cameras.json \
  --videos videos/cam0.mp4 videos/cam1.mp4 videos/cam2.mp4 videos/cam3.mp4
```

O script ativa a operação e lê cada arquivo uma vez; não faz looping. Os vídeos não acompanham o repositório. `python scripts/generate_test_videos.py` gera quatro vídeos com retângulos sintéticos para teste visual do fluxo, não para validar o detector. Não há cena nem script Blender versionado.

## 🧪 Testes e próximos passos

```bash
python -m pip install -e '.[dev]'
python -m pytest tests/ -v
```

Veja o [plano de validação](docs/VALIDATION.md) e o [roadmap](docs/ROADMAP.md).
