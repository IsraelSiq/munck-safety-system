# Arquitetura — Munck Safety System

## Visão de alto nível

```mermaid
flowchart TD
    Source["Webcam / arquivo / RTSP"] --> Capture["CameraCapture: thread e fila por câmera"]
    Capture --> Person["PersonDetector: YOLO + tracker padrão do Ultralytics"]
    Person --> Rules["RulesEngine: zonas por câmera, com operação ativa"]
    Person --> JPEG["Anotações e JPEG"]
    JPEG --> HTTP["DashboardServer opcional: HTTP / MJPEG / SSE"]
    Person --> PPE["PPEDetector opcional"]
    PPE --> Monitor["PPEMonitor"]
    Rules -->|ocupação por zona| Monitor
    Rules -->|eventos| Alarm["AlarmManager"]
    Capture -->|perda de stream| Alarm
    Health["HealthMonitor: modelo, câmeras, disco e heartbeat"] --> Alarm
    Monitor -->|eventos| Alarm
    Alarm --> JSONL["events.jsonl + JPG quando aplicável"]
    Alarm --> Sound["Som em thread separada quando aplicável"]
    Alarm --> Store["EventStore: SQLite"]
    Alarm -->|evento ao vivo SSE| HTTP
    Store -->|consultas, CSV e histórico SSE| HTTP
    JSONL -->|arquivos JPG| HTTP
```

`app.main` inicia um capturador por fonte e consome até um frame por câmera
em cada passagem do loop principal. A fila de captura comporta quatro quadros
e descarta o mais antigo ao encher. Falhas de leitura podem iniciar reconexão;
EOF reconhecido em arquivo gera `video_finished` e encerra só a captura, sem
`STREAM_LOST` nesse caminho. Não há looping nem controle de cadência por
timestamp nos arquivos. O pipeline não depende de Jetson nem de um número
fixo de câmeras; a inferência não é em lote.

`PersonDetector` usa `YOLO.track(..., persist=True)`, normalmente com uma
instância de modelo por câmera. A aplicação não seleciona ByteTrack
explicitamente. Só são retornadas caixas da classe pessoa com ID de track;
esse ID não é uma identidade global entre câmeras. Falha de inferência é
registrada e devolve uma lista vazia.

## Regras por zona e EPI

`RulesEngine.process` usa o centro inferior da caixa normalizada e
`Polygon.contains`: a borda não conta como dentro. Avalia todos os polígonos
da câmera independentemente e retorna a ocupação imediata
`{zone_id: {track_id, ...}}`, antes da confirmação do alerta. Use IDs de zona
distintos, pois a geometria e o estado são indexados por esse ID.

- Fora da operação, a ocupação é vazia. No app, apenas `--operation-active`
  sinaliza a operação na inicialização; não há acionamento pelo dashboard
  ou sensor. O setter do motor emite `OPERATION_START` / `OPERATION_END`;
  ao desativar, limpa alertas ativos emitindo `INTRUSION_END`, inclusive
  para zonas de atenção nesse caminho. Encerrar o app não chama o setter.
- Cada track precisa de `confirmation_frames` quadros consecutivos dentro
  e `hysteresis_frames` quadros processados sem ele na zona para encerrar.
  Perder o track em um quadro processado conta como ausência; não receber
  quadro não avança o contador. O cooldown é por zona/track desde o último
  início. Estados inativos antigos são descartados após 60 s sem o track
  na zona, durante o processamento.
- Zonas `attention` emitem `ATTENTION_START` (WARNING) e
  `ATTENTION_END` (INFO); zonas `critical`, `INTRUSION_START` (CRITICAL)
  e `INTRUSION_END` (INFO) na saída normal.
- EPI é opcional e desabilitado por padrão. Quando ligado e há pessoas
  detectadas, `PPEDetector` infere no quadro inteiro e associa itens à caixa
  da pessoa por IoU > 0,1. Use pesos especializados com as classes 0–4 na
  ordem `HELMET`, `VEST`, `GLOVES`, `BOOTS`, `GOGGLES`. No app, somente
  tracks ocupando zonas cadastradas em `ppe_zones` durante a operação são
  avaliados; a avaliação não espera o alerta de intrusão.
- Resultado sem caixas de EPI associadas (inclusive modelo indisponível) é
  inconclusivo, não uma violação. A ausência de item exigido em avaliações
  conclusivas após a janela gera `PPE_NON_COMPLIANT` (WARNING), com cooldown.
  Conformidade ou saída observada encerra violação ativa com
  `PPE_COMPLIANT` (INFO). Um quadro sem detecção de pessoa não chama o
  monitor EPI no app.

## Eventos, saúde e evidências

`Detection` leva `camera_id`, `track_id`, `bbox` normalizada,
`confidence` e timestamp monotônico. `SafetyEvent` leva `kind`,
`severity`, `camera_id`, `track_id`, `zone_id`, `message`,
timestamp de relógio e frame opcional. Os registros JSONL usam `ts` UTC
em ISO 8601; consultas ao SQLite incluem também o nome relativo do snapshot
quando salvo.

`HealthMonitor.tick` verifica timeout das câmeras, disponibilidade do modelo
de pessoas e disco livre no filesystem raiz. Emite `CAMERA_OFFLINE` por
timeout de câmera antes online, `MODEL_UNAVAILABLE` (CRITICAL),
`STORAGE_FULL` (WARNING) e `HEARTBEAT` (INFO). A captura pode notificar
`STREAM_LOST` (WARNING) ao cair após estar online. O monitor calcula
`FAILED` sem modelo ou sem câmeras online, `DEGRADED` com parte delas
offline e `OK` com todas online e modelo disponível. Esses estados não são
um endpoint de saúde do dashboard.

`AlarmManager` tenta gravar todos os eventos em JSONL e SQLite. Toca som
somente em `INTRUSION_START` e `ATTENTION_START`. Tenta salvar snapshots
para `INTRUSION_START` e `MODEL_UNAVAILABLE` se `save_snapshots` estiver
habilitado e houver frame; o app não fornece frame para `MODEL_UNAVAILABLE`.
O SQLite é inicializado mesmo com dashboard desabilitado. A retenção apaga
registros antigos do SQLite no início e a cada hora; não limpa JSONL nem JPGs.

Além do loop principal e das threads de captura (que também podem emitir
eventos), há threads do servidor HTTP e de suas requisições, de ping SSE
e threads de áudio por alerta sonoro.

## Dashboard integrado HTTP

`app.main` serve HTML/JS embutidos em `dashboard/server.py`, sem Flask e
sem depender de `dashboard/index.html`. A página mostra MJPEG anotado
(caixas, IDs e polígonos), log de até 200 eventos e um banner por 10 s após
intrusão crítica ao vivo. O painel descobre câmeras com frames via
`/api/summary` a cada 5 s: o contador é de câmeras descobertas, não de saúde
atual. O tempo exibido conta desde a abertura da página. O stream MJPEG
usa o último JPEG recebido, inclusive se a fonte deixar de atualizar.

| GET | Retorno |
|---|---|
| `/` | Dashboard embutido. |
| `/api/summary` | Contagens por tipo e severidade, até 10 eventos recentes e IDs de câmeras com JPEG. |
| `/api/events` | Histórico paginado do SQLite (mais novo primeiro); filtros `kind`, `severity`, `camera_id`, `zone_id`; parâmetros `page` (a partir de 1) e `page_size` (1–500, padrão configurável). |
| `/api/export.csv` | Download dos eventos do SQLite em CSV; aceita filtro `kind`. |
| `/snapshots/<arquivo>` | JPEG de evidência pelo nome retornado no campo `snapshot` da consulta. |
| `/camera/<camera_id>/stream` | Stream MJPEG. |
| `/events/stream` | SSE: até 200 eventos recentes em ordem cronológica com `is_replay: true`, depois eventos ao vivo e pings. |

Não há autenticação; restrinja o servidor a loopback para uso local. O
[servidor opcional de demonstração](CLOUD_DEMO.md) é separado e usa Flask
e Socket.IO.

## Configuração JSON

| Chave | Comportamento e padrões |
|---|---|
| `cameras` | Lista com `camera_id` e `source` como string (índice, caminho ou URL); `width` 1280, `height` 720 e `fps` 15 solicitados ao OpenCV, sem garantia da fonte; `max_failures` 10 e `reconnect_delay_s` 5. |
| `zones` | Lista com `zone_id`, `camera_id` cadastrado, `points` (mín. 3 pares `x`, `y` em [0,1]), `label` (padrão `zona`) e `level` (`critical` por padrão ou `attention`). |
| `detector` | `model_path` (`yolo11n.pt`), `confidence_threshold` (0,45), `iou_threshold` (0,5), `device` (`cpu`). O campo `classes` não é repassado pelo app: o detector usa a classe pessoa (0). |
| `rules` | `confirmation_frames` (3), `cooldown_s` (10) e `hysteresis_frames` (5). |
| `alarm` | `sound_file` (opcional) e `volume` (1) para o som crítico via pygame; `artifacts_dir` (`artifacts`), `save_snapshots` (true) e limiar `disk_min_free_mb` (500). |
| `health` | `heartbeat_interval_s` (10; também é a cadência das verificações) e `camera_timeout_s` (5). |
| `ppe_detector` | `enabled` (false), `model_path` (`yolo11n-ppe.pt`), `confidence_threshold` (0,4), `device` (`cpu`). |
| `ppe_zones` | Vazia por padrão; entradas com `zone_id` cadastrado em `zones`, lista `required_ppe`, `confirmation_window_s` (5) e `cooldown_s` (30). |
| `dashboard` | `enabled` (true), `host` (`0.0.0.0`), `port` (8080), `retention_days` (30), `db_path` (`artifacts/events.db`), `page_size` (50). |
| `log_level` | Nível do log estruturado; padrão `INFO`. |

`--evidence-dir` sobrescreve `alarm.artifacts_dir` e `dashboard.db_path`.
Sem a opção, os dois caminhos são independentes.
