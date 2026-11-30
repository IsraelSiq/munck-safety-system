# Roteiro de demonstração — POC local do Munck Safety (4 min)

**Objetivo:** mostrar quatro vistas do mesmo cenário sintético no dashboard
integrado de `munck_safety.app` → `DashboardServer`, em
<http://127.0.0.1:8080/>. Os MP4s do Blender simulam as quatro câmeras do
Munck; não há câmeras físicas ligadas.

## O que NÃO será demonstrado

- Detecção, conformidade ou alertas de **EPI**.
- Execução ou desempenho no **Jetson**.
- Aquisição de vídeo de câmeras reais, nem sincronização de hardware.
- **Prontidão operacional**: não é validação em campo, certificação de
  segurança, comando de parada ou integração com um Munck real.

## Preparação (fora do cronômetro)

Da raiz do repositório, prepare o ambiente Python do projeto com as
dependências de `requirements.txt` e o peso `videos/yolo11n.pt`. Coloque
os quatro anexos nas rotas abaixo. Eles **não estão no Git**; obtenha os
originais antes do ensaio. Cada clipe tem 640 × 480, 24 fps e 3 min de vídeo.

| Sufixo do nome original (após `01.36.38`) | Arquivo local | `camera_id` |
| --- | --- | --- |
| `.mp4` | `videos/blender/cam_frente_esq.mp4` | `cam_frente_esq` |
| ` (1).mp4` | `videos/blender/cam_frente_dir.mp4` | `cam_frente_dir` |
| ` (2).mp4` | `videos/blender/cam_tras_esq.mp4` | `cam_tras_esq` |
| ` (3).mp4` | `videos/blender/cam_tras_dir.mp4` | `cam_tras_dir` |

```bash
sha256sum --check scripts/blender-4cameras-checksums.txt
```

Prossiga só se os quatro arquivos retornarem `OK`. Para testar apenas vídeo
e alertas, use a configuração do repositório:

```bash
DEMO="artifacts/demo-blender-$(date +%s)"
PYTHONPATH=src .venv/bin/python -m munck_safety.app \
  --config config/blender_4cameras.json --evidence-dir "$DEMO" --operation-active
```

**Para a apresentação completa**, antes de iniciar, copie
`config/blender_4cameras.json` para `config/blender_4cameras.local.json` e
adicione `"allow_operation_toggle": true` **dentro do objeto `dashboard`**.
Execute o mesmo comando, trocando apenas o valor de `--config` pela cópia
local. Não commite essa cópia. Sem o ajuste, o padrão é `false`,
`/api/summary` retorna `operation_toggleable: false` e os botões não
aparecem. Mantenha o bind em `127.0.0.1:8080`. Use uma pasta de evidências
nova por rodada. [Configuração][cfg], [padrão][config-default],
[inicialização][startup], [controle][toggle].

Deixe o navegador pronto para abrir o dashboard assim que o app subir; os
clipes começam a ser processados sem esperar o apresentador. Abra o SSE
em outro terminal e deixe uma aba pronta para consultar o histórico:

```bash
curl -N http://127.0.0.1:8080/events/stream
```

[A API de eventos](http://127.0.0.1:8080/api/events) aceita filtros
`camera_id`, `zone_id` e `kind`. O filtro por câmera exclui os eventos
globais de operação. Ensaiar no mesmo computador é importante: a leitura
finita preserva a ordem dos frames de cada MP4, mas não fixa o tempo dos
alertas no relógio da apresentação. Os tempos abaixo são da **fala**, não
marcações garantidas dos clipes. [Captura][capture], [laço de detecção][loop],
[rotas][routes].

## Demonstração (fala, ação e resultado esperado)

### 0:00–0:25 · Quatro vistas, pessoa fora, operação ativa

**Diga:** “São quatro vistas geradas no Blender da mesma cena. O dashboard
processa os vídeos localmente, sem comandar nenhuma máquina.”

**Mostre:** quatro cartões **Saudável**, **Câmeras Online: 4**,
**SSE conectado** e **Operação ativa**. Quando o detector encontra uma pessoa,
o vídeo mostra a caixa verde com ID. Os contornos desenhados no vídeo são
laranja; o piso amarelo/vermelho faz parte da cena do Blender. Com a pessoa
fora das zonas e sem alertas ativos, não há faixa, evento de zona ou JPEG.
No início da rodada apareceram `OPERATION_START`, `SYSTEM_READY` e
`HEARTBEAT` (`INFO`); não são alertas. Se não houver detecção, não
trate a ausência de alerta como prova de que a pessoa está fora.
[Inicialização][startup], [detector][detector], [vídeo anotado][mjpeg],
[saúde][health], [conexão][connection], [câmera][camera].

### 0:25–1:40 · N1, N2 e saída conforme os clipes avançam

**Diga:** “A regra usa o centro inferior da caixa da pessoa e avalia cada
zona por câmera. Atenção não conta como intrusão; vermelho tem prioridade
na faixa global.”

**Mostre:** acompanhe primeiro o cartão traseiro direito, que foi o primeiro
a alertar no ensaio, e aponte no log a câmera e a zona de cada evento. Use
o histórico se a faixa mudar antes de terminar a explicação:

- **N1:** `ATTENTION_START` / `WARNING`, faixa e borda **âmbar**,
  `⚠️ ATENÇÃO: Pessoa #<id> | <camera_id> | <zone_id>`. Não incrementa
  **Intrusões** e não salva snapshot.
- **N2:** `INTRUSION_START` / `CRITICAL`, faixa e borda **vermelhas**,
  `🚨 INTRUSÃO: Pessoa #<id> | <camera_id> | <zone_id>`. Incrementa
  **Intrusões** e gera snapshot. O contador registra entradas críticas,
  não pessoas únicas nem ocupação atual.
- **Saída:** `ATTENTION_END` em N1 e `INTRUSION_END` em N2, ambos `INFO`,
  sem novo snapshot. A borda do cartão reflete os alertas que restam nele;
  a faixa global volta ao âmbar se só restar N1, ou some se não restar
  alerta. Um alerta de outra câmera pode manter a faixa visível. Não clique
  em **Reconhecer** durante esta sequência: ele oculta o nível mostrado
  sem encerrar eventos.

A configuração exige 3 frames processados consecutivos para confirmar
entrada e 5 ausências para confirmar saída, por zona e ID. Há cooldown de
10 s entre inícios por ID e zona. N1 e N2 são independentes; a ordem varia
por câmera. A tabela mostra a primeira ocorrência de cada tipo no ensaio,
não uma sequência obrigatória nem um ID global entre câmeras:

| `camera_id` | `zone_id` N1 | `zone_id` N2 | Ordem observada |
| --- | --- | --- | --- |
| `cam_frente_esq` | `cam_frente_esq_atencao` | `cam_frente_esq_critica` | N1 entra → N1 sai → N2 entra → N2 sai |
| `cam_frente_dir` | `cam_frente_dir_atencao` | `cam_frente_dir_critica` | N1 entra → N1 sai → N2 entra → N2 sai |
| `cam_tras_esq` | `cam_tras_esq_atencao` | `cam_tras_esq_critica` | N1 entra → N1 sai → N2 entra → N2 sai (IDs distintos no ensaio) |
| `cam_tras_dir` | `cam_tras_dir_atencao` | `cam_tras_dir_critica` | N1 entra → N2 entra → N1 sai → N2 sai |

[Configuração][cfg], [geometria][geo], [ponto da caixa][foot],
[regras][operation], [entrada][entry], [saída][exit], [eventos na tela][client],
[faixa][banner], [cores][styles], [snapshot][alarm].

### 1:40–2:45 · Evidência por câmera

**Diga:** “O log mostra o que aconteceu e em qual câmera. A entrada crítica
também deixa um JPEG para consultar.”

**Mostre:** abra
<http://127.0.0.1:8080/api/events?camera_id=cam_tras_dir&kind=INTRUSION_START>.
Compare `id`, `kind`, `severity`, `camera_id`, `zone_id` e
`track_id` com o SSE. Aponte o filtro por câmera e troque o ID para consultar
os outros cartões. Copie `snapshot` de uma entrada crítica e abra
`http://127.0.0.1:8080/snapshots/<snapshot>`. Se a gravação falhar, o
evento ainda aparece e `snapshot` fica nulo. O arquivo, quando gravado,
`snapshot_<timestamp>_<camera_id>_INTRUSION_START.jpg` fica em
`$DEMO/snapshots/`: é o JPEG do frame da confirmação, sem as anotações
do MJPEG. O log do dashboard não tem link direto para o JPEG.
[Publicação][publish], [rotas][routes], [consulta][store],
[gravação][jpeg], [serviço de snapshots][snapshot-route].

### 2:45–3:40 · Operação inativa e volta, sem reiniciar

**Diga:** “Vou pausar as regras de zona sem parar o vídeo nem desconectar
o dashboard.”

**Mostre:** na configuração local, clique em **Desativar operação** e aceite
a confirmação. A tela muda para **Operação inativa (alertas pausados)**;
`OPERATION_END` / `INFO` entra no log, no SSE e na API. Se houver alertas
ativos, a desativação emite os `*_END` correspondentes e limpa os destaques.
Com a operação inativa, os vídeos e a detecção continuam, mas não começam
novos alertas de zona nem são gerados JPEGs de intrusão. Como a cena é
gravada, não prometa uma travessia sob demanda durante a pausa.

Clique em **Ativar operação**: a tela volta a **Operação ativa** e
`OPERATION_START` / `INFO` chega ao vivo. Os dois eventos globais têm
`camera_id`, `zone_id`, `track_id` e, na API, `snapshot` nulos. O
botão usa `POST /api/operation` na mesma origem com `X-Dashboard-Token` e
`{"active":false}` ou `{"active":true}`; a resposta HTTP 200 e
`GET /api/summary` mostram `operation_active`.
[Controle][toggle], [API][api-toggle], [resumo][routes],
[fechamento de alertas][clear], [laço de detecção][loop].

### 3:40–4:00 · Encerramento

**Diga:** “Vimos quatro vídeos sintéticos, detecção por zona e evidência
local. Isso não valida sensores, desempenho de campo nem segurança do Munck.”

**Mostre, se houver tempo:** pare o app com Ctrl+C mantendo o navegador
aberto para ver **SSE desconectado — reconectando…**. Não confunda a faixa
de conexão com um alerta de câmera ou de zona. Não espere os clipes
terminarem para encerrar a apresentação. [Parada][stop],
[conexão][connection], [encerramento SSE][sse-stop].

## Como ler a evidência e os limites da tela

- **SSE e API:** `/events/stream` usa `event: event`; o tipo está em
  `data.kind`. O registro ao vivo contém `id`, `ts` (UTC), `kind`,
  `severity`, `camera_id`, `track_id`, `zone_id` e `message`, sem
  `snapshot`. Já `GET /api/events` inclui `snapshot` em `items`. O
  SSE pode repetir até 200 registros com `is_replay: true` no log; a tela
  sincroniza as faixas atuais via `active_alerts` em `/api/summary`, não
  pelo replay. [Publicação][publish], [transporte e replay][sse],
  [cliente][client], [sincronização][sync].
- **Fim do MP4 ≠ queda de câmera ≠ queda do SSE.** No fim normal do
  arquivo, o capturador registra `video_finished` no terminal e não
  trata o EOF como perda de stream. O cartão passa para **Indisponível**
  com a última imagem congelada e escurecida. O SSE segue conectado;
  `/api/summary` expõe `camera_status[<camera_id>]` com `online` e
  `has_frame`, e o contador reflete as câmeras ainda online. Se a fonte
  nunca entregou frame, o estado é **sem sinal de vídeo**. Uma perda
  real de stream ou um timeout pode gerar os avisos de saúde, mas não
  faz parte deste ensaio. Use uma captura do fim dos vídeos se quiser
  explicar a diferença: nesta CPU os quatro MP4s só terminaram de ser
  processados em cerca de 11 min. [Captura][capture], [câmera][camera],
  [estado da câmera][camera-state], [perda da fonte][stream-lost],
  [saúde][health], [conexão][connection].

## Retenção, privacidade e encerramento

- **Responsável e prazo:** quem conduz a rodada é o responsável pela pasta
  `$DEMO` e a encerra no mesmo dia da demonstração. Nada dessa pasta sai da
  máquina.
- **Pasta privada:** o app cria `--evidence-dir` e `snapshots/` com `0700` e o
  banco com `0600`, e recusa iniciar se uma delas for um link. Use uma pasta
  nova por rodada, em disco local.
- **Retenção automática:** `dashboard.retention_days` (mínimo 1, padrão 30) é
  aplicado na partida, antes de o dashboard escutar, e depois a cada hora: apaga
  eventos do SQLite (com `secure_delete` e checkpoint do WAL), os
  `snapshot_*.jpg` vencidos de `snapshots/` (inclusive órfãos e os que versões
  anteriores gravavam na raiz, movidos para `snapshots/` na partida; em colisão de
  nome, o antigo entra como `snapshot_legacyN_*` e vence pelo próprio mtime) e as linhas
  vencidas de `events.jsonl`. Links não são seguidos e falhas de descarte são
  registradas só com o nome do arquivo e o tipo do erro.
- **Encerramento da rodada:**
  1. Pare o app com Ctrl+C e espere `system_stopped`; o encerramento trunca o
     WAL. Se a operação estiver ativa, o app registra `OPERATION_END` antes
     de fechar o dashboard. Use o toggle para demonstrar esse evento sem
     derrubar a conexão. [Parada][stop].
  2. Confirme que não restam `events.db-wal` nem `events.db-shm` em `$DEMO/`;
     se existirem, há processo com o banco aberto ou houve parada anormal:
     confira o processo antes de apagar.
  3. Apague apenas a pasta da rodada (banco, sidecars, JPGs e JSONL).
  4. Apague os `events.csv` baixados e qualquer captura, cópia ou gravação feita
     durante a demonstração.
  5. Os quatro clipes de entrada ficam fora de `$DEMO`; a limpeza da sessão
     não os apaga.

## Verificação do ensaio

Código executado: `0f4435e`, incluindo `main` `92d9de4` ([PR #36][blender])
e o head do [PR #34][phase3] `048337d`. Não é uma verificação pós-merge do #34.

- Os quatro hashes bateram. Com a configuração original, os quatro cartões
  ficaram online e a API confirmou que o controle de operação não estava
  habilitado.
- Com a cópia local e YOLO11n em CPU, sem injetar eventos, foram vistos
  N1 âmbar, N2 vermelho e faixa limpa na saída. Em cerca de 77 s, o SSE
  ao vivo e a API registraram os quatro tipos de evento de zona nas
  quatro câmeras. Um snapshot de N2 de cada câmera retornou
  `HTTP 200 image/jpeg`; as entradas de N1 e as saídas verificadas não
  tinham snapshot.
- Ambos os cliques retornaram HTTP 200, com `OPERATION_END` e
  `OPERATION_START` no SSE/API e zero eventos de zona entre eles. O
  ensaio desativou sem alertas ativos; o fechamento de alertas pendentes
  foi conferido no código. Ao fim dos arquivos, os cartões ficaram
  indisponíveis com SSE conectado; o Ctrl+C desconectou o SSE.

[cfg]: ../config/blender_4cameras.json#L1-L178
[config-default]: ../src/munck_safety/config.py#L100-L110
[geo]: ../src/munck_safety/rules/engine.py#L292-L294
[foot]: ../src/munck_safety/models.py#L69-L97
[startup]: ../src/munck_safety/app.py#L55-L200
[detector]: ../src/munck_safety/detector/person_detector.py#L67-L116
[mjpeg]: ../src/munck_safety/app.py#L325-L349
[client]: ../src/munck_safety/dashboard/server.py#L408-L461
[routes]: ../src/munck_safety/dashboard/server.py#L796-L848
[capture]: ../src/munck_safety/camera/capture.py#L78-L145
[operation]: ../src/munck_safety/rules/engine.py#L104-L175
[health]: ../src/munck_safety/utils/health.py#L45-L95
[entry]: ../src/munck_safety/rules/engine.py#L177-L218
[exit]: ../src/munck_safety/rules/engine.py#L220-L256
[banner]: ../src/munck_safety/dashboard/server.py#L355-L406
[styles]: ../src/munck_safety/dashboard/server.py#L87-L108
[alarm]: ../src/munck_safety/alarm/manager.py#L28-L36
[jpeg]: ../src/munck_safety/alarm/manager.py#L179-L196
[loop]: ../src/munck_safety/app.py#L221-L251
[publish]: ../src/munck_safety/app.py#L108-L121
[sse]: ../src/munck_safety/dashboard/server.py#L1003-L1046
[store]: ../src/munck_safety/dashboard/store.py#L124-L170
[stop]: ../src/munck_safety/app.py#L293-L312
[toggle]: ../src/munck_safety/dashboard/server.py#L280-L342
[api-toggle]: ../src/munck_safety/dashboard/server.py#L856-L938
[clear]: ../src/munck_safety/rules/engine.py#L258-L289
[connection]: ../src/munck_safety/dashboard/server.py#L229-L278
[camera]: ../src/munck_safety/dashboard/server.py#L463-L537
[camera-state]: ../src/munck_safety/dashboard/server.py#L964-L978
[stream-lost]: ../src/munck_safety/app.py#L182-L189
[sse-stop]: ../src/munck_safety/dashboard/server.py#L1218-L1244
[snapshot-route]: ../src/munck_safety/dashboard/server.py#L1055-L1075
[sync]: ../src/munck_safety/dashboard/server.py#L560-L619
[phase3]: https://github.com/IsraelSiq/munck-safety-system/pull/34
[blender]: https://github.com/IsraelSiq/munck-safety-system/pull/36
