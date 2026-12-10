# Roteiro de demonstração — Munck Safety (4 min)

**Objetivo da POC local de demonstração:** mostrar quatro vistas do mesmo
cenário sintético no dashboard integrado de `munck_safety.app` → `DashboardServer`, em
<http://127.0.0.1:8080/>. Os MP4s do Blender simulam as quatro câmeras do
Munck; não há câmeras físicas ligadas.

## O que NÃO será demonstrado

- Detecção, conformidade ou alertas de **EPI**.
- Execução ou desempenho no **Jetson**.
- Aquisição de vídeo de câmeras reais, nem sincronização de hardware.
- **Prontidão operacional**: não é validação em campo, certificação de
  segurança, comando de parada ou integração com um Munck real.

## Preparação (fora do cronômetro)

Da raiz do repositório, use `bash scripts/setup_demo.sh` conforme o
[guia de instalação](INSTALL-DEMO.md) para preparar o ambiente e obter o
peso verificado `videos/yolo11n.pt`. Coloque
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

Prossiga só se os quatro arquivos retornarem `OK`. Use apenas o dashboard
integrado em `127.0.0.1:8080` e uma pasta de evidências nova por rodada.
**Não inicie o servidor legado `src/munck_safety/web_server.py`: ele não faz
parte da POC.** A porta 5000 fica em loopback por padrão e pode ser exposta
em `0.0.0.0:5000` com `MUNCK_WEB_HOST`.
[Servidor legado][legacy].

```bash
DEMO="artifacts/demo-blender-$(date +%s)"
PYTHONPATH=src .venv/bin/python -m munck_safety.app \
  --config config/blender_4cameras.json --evidence-dir "$DEMO" --operation-active
```

O perfil do repositório já habilita o controle de operação
(`dashboard.allow_operation_toggle: true`) e a repetição dos quatro
MP4s (`loop: true` em cada câmera). Não é preciso copiar nem alterar o JSON.
[Configuração][cfg], [inicialização][startup], [controle][toggle].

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
do MJPEG, reduzido para no máximo 640 px no lado maior e qualidade 70
(o frame usado na detecção não é alterado). O log do dashboard não tem link direto para o JPEG.
[Publicação][publish], [rotas][routes], [consulta][store],
[gravação][jpeg], [serviço de snapshots][snapshot-route].

### 2:45–3:40 · Operação inativa e volta, sem reiniciar

**Diga:** “Vou pausar as regras de zona sem parar o vídeo nem desconectar
o dashboard.”

**Mostre:** clique em **Desativar operação** e aceite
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

**Encerre com Ctrl+C:** os clipes se repetem até parar o app. Se mantiver
a aba aberta, mostre a faixa de SSE e os cartões **Sem conexão**, não o
contador como indicação de disponibilidade. A desconexão é opcional e não
faz parte da apresentação nominal aprovada. [Parada][stop],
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
- **Fim do MP4 em loop não é queda de câmera.** Quando chega ao fim de
  um MP4 válido, a captura reabre o arquivo e registra
  `video_loop_restart` no terminal, não no SSE. A volta normal não emite
  `STREAM_LOST` nem `CAMERA_OFFLINE`; o vídeo continua no mesmo cartão e
  o SSE permanece conectado. As câmeras voltam ao início separadamente.
  Não espere a primeira volta durante os quatro minutos: o tempo de
  processamento depende da CPU. [Configuração][cfg], [captura][capture].
- **Estado do vídeo é distinto da conexão SSE.** Em `/api/summary`,
  `camera_status[<camera_id>]` traz `online` e `has_frame`.
  **Saudável** indica vídeo disponível; **Aguardando** indica captura
  online sem primeiro frame; **Indisponível** mostra a última imagem
  escurecida e congelada quando há frame, ou **sem sinal de vídeo**
  quando não há. Com o SSE conectado, o contador **CÂMERAS ONLINE**
  acompanha `cameras_online` no resumo HTTP.
  Um JPEG vencido também torna o cartão indisponível, mesmo com captura
  ativa. Um alerta pendente dessa câmera pode aparecer como **Último
  estado conhecido**, sem borda de alerta ao vivo.
  Uma perda de stream ou um timeout pode gerar `STREAM_LOST` ou
  `CAMERA_OFFLINE` sem derrubar o SSE. A faixa **SSE desconectado —
  reconectando…** indica perda da conexão de eventos, não de um clipe.
  Nessa condição, os cartões exibem **SSE desconectado — quadro congelado**
  sem indicação de vídeo ao vivo. **Limitação conhecida:** o contador
  mantém o último valor sem avisar que está desatualizado. Na reconexão,
  a página reabre os MJPEG das câmeras disponíveis sem recarga manual.
  [Câmera][camera], [resumo][routes], [estado da câmera][camera-state],
  [perda da fonte][stream-lost], [saúde][health], [conexão][connection].
- **Modelo e tempo ativo.** A operação pode aparecer como degradada se
  o modelo estiver indisponível; isso não é uma pausa solicitada pelo
  apresentador. O resumo informa `model_available` e `uptime_s`; **Tempo
  ativo** se refere ao servidor, não à aba do navegador. [Resumo][routes].

## Retenção, privacidade e encerramento

- **Responsável e prazo:** quem conduz a rodada é o responsável pela pasta
  `$DEMO` e a encerra no mesmo dia da demonstração. Nada dessa pasta sai da
  máquina.
- **Pasta privada:** o app cria `--evidence-dir` e `snapshots/` com `0700` e o
  banco com `0600`. No Linux, se a pasta já existir, for do seu usuário e não
  tiver escrita para grupo/outros (por exemplo, `0755`), a partida a ajusta
  para `0700`. O app recusa iniciar se uma delas for link, pertencer a outro
  usuário ou for gravável por grupo/outros. As pastas acima dela devem
  pertencer ao seu usuário ou ao root e não permitir escrita por grupo/outros,
  exceto diretórios com sticky bit, como `/tmp`. Use uma pasta nova por
  rodada, em disco local.
- **Retenção automática:** `dashboard.retention_days` (mínimo 1, padrão 30) é
  aplicado na partida, antes de o dashboard escutar, e depois a cada hora: apaga
  eventos do SQLite (com `secure_delete` e checkpoint do WAL), os
  `snapshot_*.jpg` vencidos de `snapshots/` e as linhas vencidas de
  `events.jsonl`, com o mesmo instante de corte. Um JPG referenciado fica
  enquanto algum evento dele estiver na retenção; JPGs órfãos (inclusive os que
  versões anteriores gravavam na raiz, movidos para `snapshots/` na partida; em
  colisão de nome, o antigo entra como `snapshot_legacyN_*`) vencem pelo próprio
  mtime. Links não são seguidos e falhas de descarte são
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

## Ensaio aprovado pelo QA

O relatório da Fase 4 registra o reteste em Chromium sobre a `main`
`0e6ea1e`, após o [PR #47][qa-fixes], com o comando deste roteiro e os
quatro MP4s verificados. O QA aprovou a sequência nominal da POC local
de demonstração:

- As quatro vistas permaneceram disponíveis por mais de 15 minutos,
  incluindo a volta dos quatro MP4s, sem `CAMERA_OFFLINE` ou `STREAM_LOST`
  na janela observada. Isso não garante estabilidade sob outras cargas.
- Na passagem verificada da câmera traseira direita, N1 precedeu N2,
  com início e fim para cada zona. Consultas filtradas e paginadas ao
  histórico e a abertura do JPG de um evento N2 funcionaram com o
  painel aberto.
- Pausar encerrou alertas ativos sem interromper vídeo ou SSE. No
  intervalo observado da pausa não houve novos inícios de zona nem
  novos JPGs; a retomada voltou a gerar alertas sem reiniciar.
- Em um teste separado, os cartões indicaram a perda do SSE e os
  vídeos voltaram na mesma aba após a reconexão. O contador manteve
  o último valor sem aviso próprio; esse trecho não foi aprovado como
  demonstração de contagem em tempo real.

O aceite vale para os vídeos sintéticos locais. Não é resultado do
benchmark nem validação de segurança, de campo ou de produção.

## Registro histórico do ensaio anterior

Código executado: `main` `4204f4472105849272833657f0af16d90c4c523a`,
com os [PRs #34][phase3], [#36][blender] e [#38][blender-loop].
As observações abaixo são dessa rodada, não resultados finais do
[benchmark sintético](BENCHMARK.md) nem uma validação da versão atual.

- Os quatro hashes bateram. Com o perfil do repositório sem alterações
  e YOLO11n em CPU, os quatro cartões ficaram saudáveis com SSE conectado.
- Sem injetar eventos, foram vistos N1 âmbar, N2 vermelho e faixa limpa
  na saída. Em cerca de 82 s, o SSE ao vivo e a API registraram os quatro
  tipos de evento de zona nas quatro câmeras. Um snapshot de N2 de cada
  câmera retornou `HTTP 200 image/jpeg`; as entradas de N1 e as saídas
  verificadas não tinham snapshot.
- Ambos os cliques retornaram HTTP 200, com `OPERATION_END` e
  `OPERATION_START` no SSE/API e zero eventos de zona entre eles. O
  ensaio desativou sem alertas ativos; o fechamento de alertas pendentes
  foi conferido no código.
- Por volta de 12 min de execução, os quatro arquivos já tinham
  reiniciado (`video_loop_restart`). O resumo ainda mostrava quatro
  câmeras online, todos os cartões continuavam com vídeo e o SSE
  seguia conectado, sem `STREAM_LOST` ou `CAMERA_OFFLINE`. O Ctrl+C
  desconectou o SSE. Não foi provocada falha de câmera nesse ensaio.

[cfg]: ../config/blender_4cameras.json#L1-L183
[legacy]: ../src/munck_safety/web_server.py#L189-L195
[geo]: ../src/munck_safety/rules/engine.py#L322-L324
[foot]: ../src/munck_safety/models.py#L74-L101
[startup]: ../src/munck_safety/app.py#L86-L235
[detector]: ../src/munck_safety/detector/person_detector.py#L76-L134
[mjpeg]: ../src/munck_safety/app.py#L386-L414
[client]: ../src/munck_safety/dashboard/server.py#L577-L640
[routes]: ../src/munck_safety/dashboard/server.py#L1309-L1389
[capture]: ../src/munck_safety/camera/capture.py#L93-L164
[operation]: ../src/munck_safety/rules/engine.py#L134-L205
[health]: ../src/munck_safety/utils/health.py#L53-L118
[entry]: ../src/munck_safety/rules/engine.py#L207-L248
[exit]: ../src/munck_safety/rules/engine.py#L250-L286
[banner]: ../src/munck_safety/dashboard/server.py#L494-L567
[styles]: ../src/munck_safety/dashboard/server.py#L97-L124
[alarm]: ../src/munck_safety/alarm/manager.py#L35-L41
[jpeg]: ../src/munck_safety/alarm/manager.py#L242-L266
[loop]: ../src/munck_safety/app.py#L254-L327
[publish]: ../src/munck_safety/app.py#L116-L129
[sse]: ../src/munck_safety/dashboard/server.py#L1634-L1677
[store]: ../src/munck_safety/dashboard/store.py#L272-L320
[stop]: ../src/munck_safety/app.py#L351-L373
[toggle]: ../src/munck_safety/dashboard/server.py#L408-L481
[api-toggle]: ../src/munck_safety/dashboard/server.py#L1390-L1554
[clear]: ../src/munck_safety/rules/engine.py#L288-L319
[connection]: ../src/munck_safety/dashboard/server.py#L324-L406
[camera]: ../src/munck_safety/dashboard/server.py#L641-L746
[camera-state]: ../src/munck_safety/dashboard/server.py#L1580-L1608
[stream-lost]: ../src/munck_safety/app.py#L214-L222
[sse-stop]: ../src/munck_safety/dashboard/server.py#L1888-L1919
[snapshot-route]: ../src/munck_safety/dashboard/server.py#L1685-L1726
[sync]: ../src/munck_safety/dashboard/server.py#L1025-L1106
[phase3]: https://github.com/IsraelSiq/munck-safety-system/pull/34
[blender]: https://github.com/IsraelSiq/munck-safety-system/pull/36
[blender-loop]: https://github.com/IsraelSiq/munck-safety-system/pull/38
[qa-fixes]: https://github.com/IsraelSiq/munck-safety-system/pull/47
