# Roteiro de demonstração — POC local do Munck Safety (4 min)

**Objetivo:** com uma única câmera fixa, mostrar como a passagem de uma pessoa
por dois polígonos aparece no dashboard integrado de `munck_safety.app` →
`DashboardServer`, em <http://127.0.0.1:8080/>. Não usar o dashboard de
`munck_safety.web_server`.

## O que NÃO será demonstrado

- Detecção, conformidade ou alertas de **EPI**.
- Aquisição ou processamento de **quatro câmeras**.
- Execução ou desempenho no **Jetson**.
- **Prontidão operacional**: não é validação em campo, certificação de
  segurança, comando de parada ou integração com um Munck real.

## Preparação (fora do cronômetro)

1. Use um ambiente Python do projeto (`python -m pip install -e .`, se
   necessário), com o peso `yolo11n.pt` disponível e CPU. Use uma webcam fixa
   (índice `0`) em área controlada, sem máquina em operação, com autorização da
   pessoa em cena. Marque três posições no chão: fora de N1, dentro de N1 mas
   fora de N2, e dentro de N2. Use um enquadramento que mostre a pessoa de corpo
   inteiro nas três posições.
2. Copie `config/1camera_two_zones.json` para `config/poc-demo-local.json`; na
   cópia, mude `dashboard.host` para `127.0.0.1`, mantenha a porta `8080` e
   defina `dashboard.allow_operation_toggle` como `true`. O controle só
   aparece quando habilitado explicitamente.
   Ajuste os polígonos ao enquadramento, mantendo N2 dentro de N1 e os IDs
   `zona_atencao` e `zona_perigo`. O critério é o centro inferior da caixa da
   pessoa dentro do polígono, não qualquer sobreposição com a caixa.
   `config/poc-single-camera.json` tem só uma zona e não serve para este roteiro.
   O servidor não tem autenticação; mantenha o acesso local. [Configuração][cfg],
   [geometria][geo], [ponto da caixa][foot], [rotas][routes].
3. Execute da raiz do repositório, com a pessoa fora das zonas. Use uma pasta
   de evidências nova para não misturar o histórico de rodadas:

   ```bash
   DEMO=artifacts/demo-$(date +%s)
   python -m munck_safety.app --config config/poc-demo-local.json \
     --evidence-dir "$DEMO/ativa" --operation-active
   ```

   Abra o dashboard e confirme **SSE conectado**, **Operação ativa** e o
   cartão de `cam_0` com **Saudável** e a caixa verde numerada da pessoa.
   Abra o SSE em outro terminal **antes** dos movimentos e deixe o histórico
   pronto para consulta. Se o modelo não carregar ou não houver caixa com ID,
   não interprete ausência de alerta como um teste bem-sucedido.
   [Inicialização][startup], [detector][detector], [vídeo anotado][mjpeg],
   [conexão][connection], [câmera][camera].

   ```bash
   curl -N http://127.0.0.1:8080/events/stream
   curl -sS 'http://127.0.0.1:8080/api/events' | python -m json.tool
   ```

   Os comandos acima são consultas separadas: o primeiro fica aberto; execute
   o segundo em outro terminal ou abra a URL no navegador. Para ver só
   eventos da câmera, use `?camera_id=cam_0`; esse filtro exclui os eventos
   de operação, cujo `camera_id` é nulo. Se usar vídeo em vez de webcam,
   passe `--source`: a leitura direta de arquivo preserva a ordem dos frames,
   mas não acompanha o relógio da fala. Para conduzir a cena ao vivo, prefira
   uma webcam ou uma fonte cadenciada.
   Não use os retângulos de `scripts/generate_test_videos.py` como evidência de
   detecção de pessoas. [Captura][capture],
   [gerador de retângulos][generator].

## Demonstração (fala, ação e resultado esperado)

### 0:00–0:40 · Pessoa fora (operação ativa)

**Diga:** “É uma prova de conceito local: uma câmera, dois perímetros, sem
acionar nenhum equipamento. A pessoa está sendo rastreada, mas está fora dos
dois perímetros.”

**Faça e mostre:** aponte a caixa verde com `#<id>` e os dois contornos, ambos
laranja. Em execução nova, o cartão **Intrusões** fica em 0, sem faixa de
alarme. Não há evento de zona nem snapshot. O histórico pode ter
`OPERATION_START` (via `--operation-active`), `SYSTEM_READY` e `HEARTBEAT`,
todos `INFO`, com `camera_id`, `track_id` e `zone_id` nulos; o SSE também
pode entregar `ping`. **SSE conectado** confirma a conexão de eventos;
**Saudável** / **Vídeo saudável — ao vivo** no cartão indica vídeo disponível;
**Operação ativa** indica que a regra de zonas está habilitada. Nenhum é
certificação de prontidão. [Operação e regras][operation],
[inicialização][startup], [saúde][health], [vídeo anotado][mjpeg],
[conexão][connection], [câmera][camera].

### 0:40–1:20 · Entrada em N1 (atenção)

**Diga:** “O ponto de referência da pessoa entrou no perímetro externo. N1
registra atenção, não intrusão crítica.”

**Faça e mostre:** entre apenas em N1 e aguarde o log. Após 3 frames processados
consecutivos dentro de N1 com o mesmo ID, espere `ATTENTION_START` /
`WARNING`, `camera_id: cam_0`, `zone_id: zona_atencao`, `track_id: <id>`
e mensagem iniciada por `Atencao: pessoa #<id>`. Mostre a faixa **âmbar**
(`#f59e0b`, texto escuro)
`⚠️ ATENÇÃO: Pessoa #<id> | cam_0 | zona_atencao`, a borda âmbar do cartão
e a linha no **Log de Eventos**. O contador de intrusões não muda e não há
snapshot (`snapshot: null` na API). [Configuração][cfg], [entrada][entry],
[eventos na tela][client], [faixa][banner], [cores][styles], [snapshot][alarm].

### 1:20–2:10 · Entrada em N2 (intrusão crítica)

**Diga:** “Agora a pessoa entrou no perímetro interno. Este é o evento crítico;
além do registro, o sistema guardou uma imagem.”

**Faça e mostre:** entre em N2 e, assim que o evento for confirmado, aponte a
faixa **vermelha**
(`#ef4444`, texto branco), com o texto dinâmico
`🚨 INTRUSÃO: Pessoa #<id> | cam_0 | zona_perigo`. O cartão da câmera, se
já renderizado, fica com borda vermelha; **Intrusões** passa a 1 na sessão
limpa. Após 3 frames processados dentro de N2, SSE e API mostram
`INTRUSION_START` / `CRITICAL`, `camera_id: cam_0`,
`zone_id: zona_perigo`, `track_id: <id>` e mensagem iniciada por
`PERIGO IMINENTE: pessoa #<id>`. A faixa vermelha tem prioridade sobre a
âmbar. N1 continua ocupado: não espere `ATTENTION_END` ao entrar em N2.

Em uma segunda aba, consulte
<http://127.0.0.1:8080/api/events?kind=INTRUSION_START>; copie o valor de
`snapshot` e abra `http://127.0.0.1:8080/snapshots/<snapshot>`. É um JPEG
do frame de entrada, **sem** as anotações do MJPEG, salvo como
`snapshot_<timestamp>_cam_0_INTRUSION_START.jpg` em `$DEMO/ativa/snapshots/`.
Não há link de snapshot no log da tela. [Zonas independentes][operation],
[entrada][entry], [cliente][client], [faixa][banner], [cores][styles], [rotas][routes],
[snapshot][alarm], [gravação do JPEG][jpeg], [vídeo anotado][mjpeg].

### 2:10–3:00 · Saída de N2, depois de N1

**Diga:** “A saída é confirmada separadamente em cada zona. Vamos voltar ao
perímetro externo, aguardar o fim da intrusão e só depois sair dele.”

**Faça e mostre:** volte à posição só em N1 e espere 5 frames processados fora
de N2: `INTRUSION_END` / `INFO` (mensagem `Perigo encerrado: ...`,
`zone_id: zona_perigo`). A faixa e a borda voltam de vermelho para âmbar
enquanto N1 ainda estiver ativo. Em seguida saia também de N1, permaneça visível e
aguarde 5 frames fora de N1: `ATTENTION_END` / `INFO` (mensagem
`Atencao encerrada: ...`, `zone_id: zona_atencao`). A faixa e o destaque
do cartão desaparecem. Ambos os eventos mantêm
`camera_id: cam_0` e o mesmo ID de rastreamento se o rastreador o conservar.
Não há novos snapshots; o anterior continua acessível. O contador não é de
ocupação atual e não volta a zero. Não clique em **Reconhecer** nesta
sequência: ele oculta a faixa e os destaques do nível exibido, podendo revelar
o outro nível, sem encerrar os eventos ou desativar a operação.
Para repetir uma entrada, respeite o cooldown de 10 s por pessoa/zona após o
último início. [Configuração][cfg], [entrada][entry], [saída][exit],
[faixa][banner], [cliente][client], [snapshot][alarm].

### 3:00–4:00 · Operação inativa (sem reiniciar)

**Diga:** “Vou desativar a regra pelo dashboard, sem parar o vídeo. A pessoa
continua sendo detectada, mas não gera alerta de zona.”

**Faça e mostre:** clique em **Desativar operação** e aceite a confirmação.
Sem recarregar, mostre **Operação inativa (alertas pausados)**, o botão
**Ativar operação** e
`OPERATION_END` / `INFO` no log, SSE e API (`camera_id`, `track_id`
e `zone_id` nulos; mensagem `Operacao encerrada.`; sem snapshot).
O botão usa `POST /api/operation` com `{"active":false}` e o token de
controle da página, na mesma origem. A resposta
traz `{"operation_active":false}`; o mesmo estado aparece em
`GET /api/summary`. Se ainda houvesse alertas ativos, a faixa e as bordas
de alerta sumiriam e o motor emitiria os `ATTENTION_END` /
`INTRUSION_END` correspondentes, sem novos JPEGs.

Com o SSE conectado e a câmera saudável, leve a pessoa para N2: a caixa
verde e os contornos continuam, sem faixa de alerta, sem novos eventos de zona
e sem novo snapshot. O contador conserva o histórico. Para mostrar a volta,
peça à pessoa para sair dos polígonos e clique em **Ativar operação**:
o POST envia `{"active":true}`, a tela volta a **Operação ativa** e o SSE
e a API registram `OPERATION_START` / `INFO` (`Operacao iniciada.`,
mesmos IDs nulos, sem snapshot). [Controle no dashboard][toggle],
[API][api-toggle], [resumo][routes], [motor][operation],
[fechamento de alertas][clear], [laço de detecção][loop], [eventos na tela][client].

## Como ler a evidência e os limites da tela

- SSE em `/events/stream`: o nome de transporte dos registros é
  `event: event`; o tipo de negócio está em `data.kind`. Ao vivo, o JSON traz
  `id`, `ts` (UTC), `kind`, `severity`, `camera_id`, `track_id`,
  `zone_id` e `message`, **sem** `snapshot`. Na conexão, até 200 registros
  persistidos chegam com `is_replay: true`; eles alimentam o log, mas não
  reconstroem faixas nem bordas por si só. Ao abrir ou reconectar, a tela
  sincroniza os alertas atuais por `/api/summary` (`active_alerts`).
  Conecte antes da entrada para ver as transições ao vivo.
  [Publicação][publish], [transporte e replay][sse], [eventos na tela][client],
  [sincronização][sync].
- `GET /api/events` lista os mesmos tipos em `items`, com `id` e
  `snapshot` (nome de arquivo ou `null`), sem `is_replay`. Use a API e abra
  o JPEG para comprovar a evidência: não há link de snapshot no dashboard.
  As cores de N1/N2 são da faixa e da borda do cartão; os dois polígonos no
  MJPEG continuam laranja. [Rotas][routes], [consulta][store],
  [gravação do JPEG][jpeg], [serviço de snapshots][snapshot-route],
  [vídeo anotado][mjpeg].
- **Câmera indisponível ≠ SSE desconectado.** Em um ensaio à parte, interrompa
  só a fonte: o cartão passa a **Indisponível** (última imagem escurecida e
  congelada, ou **sem sinal de vídeo** se ainda não recebeu imagem); a conexão
  SSE pode seguir verde. `/api/summary` informa `camera_status.cam_0`
  (`online`, `has_frame`) e **Câmeras Online** cai a 0. A perda de stream
  pode registrar `STREAM_LOST` ou, por timeout, `CAMERA_OFFLINE`, com
  severidade `WARNING`, `camera_id: cam_0`, `track_id` e `zone_id` nulos, sem
  snapshot. Ao parar o servidor, espere **SSE desconectado — reconectando…**
  e a faixa separada de conexão interrompida, não um alerta de zona.
  [Conexão][connection], [câmera][camera], [resumo][routes],
  [estado da câmera][camera-state], [perda da fonte][stream-lost], [saúde][health],
  [encerramento SSE][sse-stop].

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
     de fechar o dashboard. Use o toggle no passo anterior para demonstrar
     esse evento sem derrubar a conexão. Confirme que
     `pgrep -f munck_safety.app` não retorna nada. [Parada][stop].
  2. Confirme que não restam `events.db-wal` nem `events.db-shm` em `$DEMO/*/`;
     se existirem, há processo com o banco aberto ou houve parada anormal:
     confira o processo antes de apagar.
  3. Apague a pasta da rodada: `rm -rf -- "$DEMO"` (banco, sidecars, JPGs e
     JSONL).
  4. Apague os `events.csv` baixados e qualquer captura, cópia ou gravação feita
     durante a demonstração.
  5. Guarde o clipe passado em `--source` fora de `$DEMO`; a limpeza do app
     nunca o toca. Mantenha ou apague conforme a autorização de uso.

## Verificação da Fase 3

Base: [PR #34][phase3], SHA `048337d47475c3a91ba643cc6818f1caf9588746`.

**Ensaio executado:** aplicação e modelo `yolo11n.pt` reais, em CPU, sem mocks
ou injeção de eventos. Como não havia webcam no ambiente, a única fonte foi
um MJPEG local a 8 fps, com o recorte de uma pessoa da foto de exemplo
`bus.jpg` da Ultralytics deslocado em frente à câmera simulada. Os polígonos
foram ajustados a esse quadro, preservando os IDs e as regras. Não equivale
a validar vídeo de campo, webcam física ou áudio.

| Passo | Observado no ensaio |
| --- | --- |
| Fora, ativa | SSE conectado, operação ativa e `cam_0` saudável no navegador; nenhum evento de zona na API. |
| N1 | SSE ao vivo + API: `ATTENTION_START` / `WARNING`, ID 1. Faixa e borda âmbar, contador 0. A faixa ativa voltou ao recarregar o dashboard. |
| N2 | SSE ao vivo + API: `INTRUSION_START` / `CRITICAL`, mesmo ID. Faixa e borda vermelhas; snapshot retornou HTTP 200 e `image/jpeg`. |
| Saída | `INTRUSION_END` voltou a faixa para âmbar, depois `ATTENTION_END` a removeu; contador continuou em 1. |
| Inativa e reativada | Os dois botões responderam HTTP 200, sem reinício; `OPERATION_END` e `OPERATION_START` chegaram pelo SSE. Com operação inativa, a caixa apareceu em N2 sem novo evento de zona. |
| Fonte interrompida e servidor parado | Câmera indisponível com imagem congelada, SSE ainda conectado e `STREAM_LOST`. Depois do Ctrl+C com operação reativada, outro `OPERATION_END` foi registrado, e a tela mostrou SSE desconectado. |

O ensaio não mediu separadamente a contagem de frames, o cooldown,
**Reconhecer**, a desativação com alertas ainda ativos ou a reprodução direta
de MP4; esses comportamentos foram conferidos no código.

[cfg]: ../config/1camera_two_zones.json#L20-L87
[geo]: ../src/munck_safety/rules/engine.py#L292-L294
[foot]: ../src/munck_safety/models.py#L69-L97
[startup]: ../src/munck_safety/app.py#L55-L200
[detector]: ../src/munck_safety/detector/person_detector.py#L67-L116
[mjpeg]: ../src/munck_safety/app.py#L325-L349
[client]: ../src/munck_safety/dashboard/server.py#L408-L461
[routes]: ../src/munck_safety/dashboard/server.py#L796-L848
[capture]: ../src/munck_safety/camera/capture.py#L78-L138
[generator]: ../scripts/generate_test_videos.py#L7-L56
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
