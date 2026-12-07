# Arquitetura — Munck Safety System

POC local de demonstração; dashboard integrado em `127.0.0.1:8080`.

## Visão de alto nível

```mermaid
flowchart TD
    Source["Webcam / arquivo / RTSP"] --> Capture["CameraCapture: thread e fila por câmera"]
    Capture --> Person["PersonDetector: YOLO + ByteTrack"]
    Person --> Rules["RulesEngine: zonas por câmera, com operação ativa"]
    HTTP -->|alternância local com opt-in| Rules
    Rules -->|estado e alertas ativos| HTTP
    Person --> JPEG["Anotações e JPEG"]
    JPEG --> HTTP["DashboardServer opcional: HTTP / MJPEG / SSE"]
    Capture -->|saúde e tempo da captura| HTTP
    Person --> PPE["PPEDetector opcional"]
    PPE --> Monitor["PPEMonitor"]
    Rules -->|ocupação por zona| Monitor
    Rules -->|eventos| Alarm["AlarmManager"]
    Capture -->|fonte indisponível| Alarm
    Health["HealthMonitor: modelo, câmeras, disco e heartbeat"] --> Alarm
    Monitor -->|eventos| Alarm
    Alarm --> JSONL["events.jsonl + JPG quando aplicável"]
    Alarm --> Sound["Som em thread separada quando aplicável"]
    Alarm --> Store["EventStore: SQLite"]
    Alarm -->|evento ao vivo SSE| HTTP
    Store -->|consultas, CSV e histórico SSE| HTTP
    JSONL -->|arquivos JPG| HTTP
```

`app.main` inicia um capturador por fonte e consulta cada fila de forma não
bloqueante. Sem quadros disponíveis, aguarda a sinalização de um capturador.
A fila comporta quatro quadros: webcam/RTSP descartam o mais antigo quando
enche, enquanto arquivos locais esperam espaço e preservam a ordem de
decodificação. Falhas de leitura podem iniciar reconexão. No fim de um
arquivo local com `loop: true`, a captura reabre o arquivo e registra
`video_loop_restart`. Se não conseguir ler nenhum quadro, pode entrar
na espera de reconexão. Sem repetição, o EOF registra `video_finished` e
encerra só aquela captura: quando a fonte passa de online para offline, o
app publica `STREAM_LOST`, mesmo em EOF normal. Quadros já na fila ainda
são processados sem recolocar a câmera online. Não há controle de cadência
por timestamp nem sincronização de reinícios. O pipeline não depende de
Jetson nem de um número fixo de câmeras; a inferência não é em lote.

`PersonDetector` usa `YOLO.track(..., tracker="bytetrack.yaml", persist=True)`
com uma instância de modelo por câmera, sem compartilhar o rastreador se
uma instância não carregar. Só são retornadas caixas da classe pessoa com
ID de track, que não é uma identidade global entre câmeras. Lista vazia é
uma inferência válida sem tracks; falha retorna `None`, não avança as
regras e dispara uma verificação imediata de saúde sem adiar o tick
periódico.

## Regras por zona e EPI

`RulesEngine.process` usa o centro inferior da caixa normalizada e
`Polygon.contains`: a borda não conta como dentro. Avalia todos os polígonos
da câmera independentemente e retorna a ocupação imediata
`{zone_id: {track_id, ...}}`, antes da confirmação do alerta. A configuração
rejeita IDs de câmera e IDs de zona duplicados.

- Fora da operação, a ocupação é vazia. `--operation-active` define o
  estado inicial. Com opt-in, o dashboard permite alternar o estado em
  execução; não há acionamento por sensor. O setter do motor emite
  `OPERATION_START` / `OPERATION_END`; ao desativar, encerra os alertas
  ativos com `ATTENTION_END` ou `INTRUSION_END`, conforme o nível. O
  encerramento do app também desativa a operação antes de fechar o
  dashboard e o SQLite.
- Cada track precisa de `confirmation_frames` quadros consecutivos dentro
  e `hysteresis_frames` quadros processados sem ele na zona para encerrar.
  Perder o track em uma inferência válida conta como ausência; não receber
  quadro ou falhar na inferência não avança o contador. O cooldown é por
  zona/track desde o último início. Estados inativos antigos são descartados
  após 60 s sem o track na zona, durante o processamento.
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
de pessoas e disco livre no filesystem raiz. Uma câmera recém-aberta tem
até `camera_timeout_s` para entregar o primeiro quadro, verificado no
próximo tick de saúde. Depois, o timeout usa o timestamp atualizado pela
captura e pelo consumo de quadros. O app renova esse timestamp após
processar o quadro e ao final do ciclo entre câmeras para não penalizar
as primeiras pela inferência sequencial. Drenar a fila não recoloca uma
captura offline como online; a leitura bem-sucedida de um novo quadro pode
restaurá-la.
Emite `CAMERA_OFFLINE` por timeout, `MODEL_UNAVAILABLE` (CRITICAL),
`STORAGE_FULL` (WARNING) e `HEARTBEAT` (INFO). A captura pode notificar
`STREAM_LOST` (WARNING) ao passar de online para offline, inclusive no
fim de arquivo sem loop. O monitor calcula
`FAILED` sem modelo ou sem câmeras online, `DEGRADED` com parte delas
offline e `OK` com todas online e modelo disponível. Esses estados não são
um endpoint de saúde do dashboard.

`AlarmManager` tenta gravar todos os eventos em JSONL e SQLite. Toca som
somente em `INTRUSION_START` e `ATTENTION_START`. Tenta salvar snapshots
para `INTRUSION_START` e `MODEL_UNAVAILABLE` se `save_snapshots` estiver
habilitado e houver frame; o app não fornece frame para `MODEL_UNAVAILABLE`.
O SQLite é inicializado mesmo com dashboard desabilitado. O app valida a pasta
de evidências e `snapshots/` antes de gravar, aplica permissão 0700 e recusa
redirecionamentos nessas pastas. Na partida, tenta migrar JPGs legados da raiz
para `snapshots/`. Se a gravação do JPG falhar, o evento não recebe referência
ao arquivo. A retenção descarta registros antigos do SQLite, linhas do JSONL
e JPGs elegíveis na partida e a cada hora. As consultas do dashboard também
filtram eventos vencidos independentemente do descarte físico.

Além do loop principal e das threads de captura (que também podem emitir
eventos), há threads do servidor HTTP e de suas requisições, de ping SSE
e threads de áudio por alerta sonoro. O servidor HTTP usa uma fila de até
64 conexões pendentes de aceitação; isso não limita o número de streams ativos.

## Dashboard integrado HTTP

`app.main` serve HTML/JS embutidos em `dashboard/server.py`, sem Flask e
sem depender de `dashboard/index.html`. A página mostra MJPEG anotado
(caixas, IDs e polígonos) e log de até 200 eventos. Faixa e bordas indicam
alertas ao vivo: N1 em âmbar e N2 em vermelho, com prioridade para N2.
Alertas sem término de uma câmera indisponível perdem a borda e só
aparecem na faixa como **Último estado conhecido** se não houver alerta
ao vivo a exibir.
**Reconhecer** esconde o nível exibido no navegador sem mudar o motor,
o histórico ou o áudio; um novo alerta do mesmo nível faz o destaque voltar.
O replay preenche apenas o log. O painel consulta `/api/summary` a cada
5 s para sincronizar alertas, operação, modelo e câmeras, sem sobrepor
consultas. Quando o navegador oferece `AbortController`, a consulta é
cancelada após 4 s se ainda estiver pendente.
A indisponibilidade do modelo tem faixa própria e, se a operação estiver
ativa, o painel a marca como degradada. Isso não equivale a desativar a
operação; as regras não avançam para os quadros em que a inferência falhou.

Conexão SSE, operação e estado de vídeo são indicadores distintos. Um
cartão pode mostrar vídeo saudável, aguardar a primeira imagem ou indicar
fonte indisponível, escurecendo o último frame se houver. No resumo HTTP,
uma captura online que já recebeu um quadro pode aparecer como aguardando
imagem enquanto ainda não publicou seu primeiro JPEG. Após a primeira
publicação, o resumo exige tanto a captura online com timestamp recente
quanto um JPEG publicado dentro de `camera_timeout_s`. Uma inferência
travada pode deixar o vídeo indisponível mesmo com a captura ativa. Os eventos
`STREAM_LOST` e `CAMERA_OFFLINE` recebidos ao vivo pelo SSE já marcam
o cartão indisponível, sem esperar a próxima consulta. **Tempo ativo**
usa o tempo desde o início do servidor. O MJPEG envia o último JPEG
disponível ao abrir e somente versões novas depois. Ao recuperar a
câmera ou a conexão SSE, a interface reabre o MJPEG do cartão online.

Se o SSE desconectar, os cartões perdem os destaques ao vivo e exibem
**Sem conexão** e **SSE desconectado — quadro congelado**. O resumo HTTP
continua sendo consultado, mas não atualiza os cartões nem o contador de
câmeras até o SSE reconectar. **Limitação conhecida:** o contador
**CÂMERAS ONLINE** mantém o último valor sem marcá-lo como desatualizado.

| Endpoint | Retorno |
|---|---|
| `GET /` | Dashboard embutido. |
| `GET /api/summary` | Contagens por tipo e severidade, até 10 eventos recentes, `cameras`, `camera_status` (`online` e `has_frame`), `cameras_online`, `operation_active`, `operation_toggleable`, `active_alerts`, `model_available` e `uptime_s`. |
| `GET /api/events` | Histórico paginado do SQLite (mais novo primeiro); filtros `kind`, `severity`, `camera_id`, `zone_id`; parâmetros `page` (a partir de 1) e `page_size` (1–500, padrão configurável). |
| `GET /api/export.csv` | Download dos eventos do SQLite em CSV; aceita filtro `kind`. |
| `GET /snapshots/<arquivo>` | JPEG de `snapshots/` pelo nome retornado em `snapshot`; exige referência por evento dentro da retenção. Se indisponível, retorna 404, com página em português para clientes que aceitam HTML. |
| `GET /camera/<camera_id>/stream` | Stream MJPEG. |
| `GET /events/stream` | SSE: até 200 eventos recentes em ordem cronológica com `is_replay: true`, depois eventos ao vivo e pings. A inscrição ocorre antes da consulta inicial e o ID evita repetir eventos presentes no histórico. |
| `POST /api/operation` | Altera o estado com JSON `{"active": true}` ou `{"active": false}` e retorna `operation_active`. Requer opt-in, origem local correspondente ao dashboard e token da interface; fica indisponível no encerramento. |

Não há autenticação nem TLS; quando ativo, o servidor integrado exige
`localhost` ou IPv4 de loopback e valida o cabeçalho HTTP `Host`. Não
exponha por proxy ou túnel. Não inicie o
[legado `web_server.py`](CLOUD_DEMO.md): é separado, usa Flask e Socket.IO
e escuta em `127.0.0.1:5000` por padrão. `MUNCK_WEB_HOST=0.0.0.0`
exporia o legado em todas as interfaces.

## Replay do benchmark

O [benchmark sintético](BENCHMARK.md) não passa pelo dashboard nem pela
captura assíncrona do app. `munck_safety.bench` lê vídeos locais com o
mesmo FPS e número de quadros, usa detector em CPU e alimenta o motor de
zonas com o relógio do vídeo (`frame_idx / fps`). A saída é
`detections.jsonl` e `events.jsonl`, usados pela avaliação contra a
referência do Blender. Não mede a latência do dashboard ou do alarme.

## Configuração JSON

| Chave | Comportamento e padrões |
|---|---|
| `cameras` | Lista com `camera_id` e `source` como string (índice, caminho ou URL); `width` 1280, `height` 720 e `fps` 15 solicitados ao OpenCV, sem garantia da fonte; `max_failures` 10 e `reconnect_delay_s` 5; `loop` (false) só vale para arquivo local. |
| `zones` | Lista com `zone_id`, `camera_id` cadastrado, `points` (mín. 3 pares `x`, `y` em [0,1]), `label` (padrão `zona`) e `level` (`critical` por padrão ou `attention`). |
| `detector` | `model_path` (`yolo11n.pt`), `confidence_threshold` (0,45), `iou_threshold` (0,5), `device` (`cpu`). Não há opção `classes`: o detector usa a classe pessoa (0). |
| `rules` | `confirmation_frames` (3), `cooldown_s` (10) e `hysteresis_frames` (5). |
| `alarm` | `sound_file` (opcional) e `volume` (1) para o som crítico via pygame; `artifacts_dir` (`artifacts`), `save_snapshots` (true) e limiar `disk_min_free_mb` (500). |
| `health` | `heartbeat_interval_s` (10; também é a cadência das verificações) e `camera_timeout_s` (5). |
| `ppe_detector` | `enabled` (false), `model_path` (`yolo11n-ppe.pt`), `confidence_threshold` (0,4), `device` (`cpu`). |
| `ppe_zones` | Vazia por padrão; entradas com `zone_id` cadastrado em `zones`, lista `required_ppe`, `confirmation_window_s` (5) e `cooldown_s` (30). |
| `dashboard` | `enabled` (true), `host` (`127.0.0.1`), `port` (8080), `retention_days` (30, mínimo 1; aplica-se mesmo sem dashboard), `db_path` (`artifacts/events.db`), `page_size` (50), `allow_operation_toggle` (false; true nos perfis `demo.json` e `blender_4cameras.json`). |
| `log_level` | Nível do log estruturado; padrão `INFO`. |

`--evidence-dir` sobrescreve `alarm.artifacts_dir` e `dashboard.db_path`.
Sem a opção, os dois caminhos são independentes.
