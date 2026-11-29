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
   cópia, mude `dashboard.host` para `127.0.0.1` e mantenha a porta `8080`.
   Ajuste os polígonos ao enquadramento, mantendo N2 dentro de N1 e os IDs
   `zona_atencao` e `zona_perigo`. O critério é o centro inferior da caixa da
   pessoa dentro do polígono, não qualquer sobreposição com a caixa.
   `config/poc-single-camera.json` tem só uma zona e não serve para este roteiro.
   O servidor não tem autenticação; mantenha o acesso local. [Configuração][cfg],
   [geometria][geo], [ponto da caixa][foot], [rotas][routes].
3. Execute da raiz do repositório, com a pessoa fora das zonas. Escolha dois
   diretórios novos para não misturar históricos ou confundir replay com
   eventos ao vivo:

   ```bash
   DEMO=artifacts/demo-$(date +%s)
   python -m munck_safety.app --config config/poc-demo-local.json \
     --evidence-dir "$DEMO/ativa" --operation-active
   ```

   Abra o dashboard e espere **✅ Online** e a imagem de `cam_0` com a caixa
   verde numerada da pessoa. Abra o SSE em outro terminal **antes** dos
   movimentos, e deixe o histórico pronto para consulta. Se o modelo não
   carregar ou não houver caixa com ID, não interprete ausência de alerta como
   um teste bem-sucedido. [Inicialização][startup], [detector][detector],
   [vídeo anotado][mjpeg], [cliente][client].

   ```bash
   curl -N http://127.0.0.1:8080/events/stream
   curl -sS 'http://127.0.0.1:8080/api/events?camera_id=cam_0' | python -m json.tool
   ```

   Os comandos acima são consultas separadas: o primeiro fica aberto; execute
   o segundo em outro terminal ou abra a URL no navegador. Se usar vídeo em
   vez de webcam, passe `--source` com uma fonte cadenciada em tempo real.
   No SHA verificado, passar o MP4 diretamente pode pular frames e perder
   transições; prefira uma webcam para conduzir o roteiro no ritmo da fala.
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
pode entregar `ping`. **Online** significa conexão SSE, não operação ativa nem
prontidão. [Operação e regras][operation], [inicialização][startup],
[saúde][health], [vídeo anotado][mjpeg], [cliente][client].

### 0:40–1:20 · Entrada em N1 (atenção)

**Diga:** “O ponto de referência da pessoa entrou no perímetro externo. N1
registra atenção, não intrusão crítica.”

**Faça e mostre:** entre apenas em N1 e aguarde o log. Após 3 frames processados
consecutivos dentro de N1 com o mesmo ID, espere `ATTENTION_START` /
`WARNING`, `camera_id: cam_0`, `zone_id: zona_atencao`, `track_id: <id>`
e mensagem iniciada por `Atencao: pessoa #<id>`. A linha aparece no **Log de
Eventos**, sem faixa amarela, sem mudança no contador de intrusões e sem
snapshot (`snapshot: null` na API). [Configuração][cfg], [entrada][entry],
[cliente][client], [snapshot][alarm].

### 1:20–2:10 · Entrada em N2 (intrusão crítica)

**Diga:** “Agora a pessoa entrou no perímetro interno. Este é o evento crítico;
além do registro, o sistema guardou uma imagem.”

**Faça e mostre:** entre em N2 e aponte imediatamente a faixa **vermelha**
(`#ef4444`, texto branco), com o texto dinâmico
`🚨 INTRUSÃO: Pessoa #<id> | cam_0 | zona_perigo`. O cartão da câmera, se
já renderizado, fica com borda vermelha; **Intrusões** passa a 1 na sessão
limpa. Após 3 frames processados dentro de N2, SSE e API mostram
`INTRUSION_START` / `CRITICAL`, `camera_id: cam_0`,
`zone_id: zona_perigo`, `track_id: <id>` e mensagem iniciada por
`PERIGO IMINENTE: pessoa #<id>`. N1 continua ocupado: não espere
`ATTENTION_END` ao entrar em N2.

Em uma segunda aba, consulte
<http://127.0.0.1:8080/api/events?kind=INTRUSION_START>; copie o valor de
`snapshot` e abra `http://127.0.0.1:8080/snapshots/<snapshot>`. É um JPEG
do frame de entrada, **sem** as anotações do MJPEG, salvo como
`snapshot_<timestamp>_cam_0_INTRUSION_START.jpg` no diretório de evidências.
Não há link de snapshot no log da tela. [Zonas independentes][operation],
[entrada][entry], [cliente][client], [faixa][banner], [cores][styles], [rotas][routes],
[snapshot][alarm], [gravação do JPEG][jpeg], [vídeo anotado][mjpeg].

### 2:10–3:00 · Saída de N2, depois de N1

**Diga:** “A saída é confirmada separadamente em cada zona. Vamos voltar ao
perímetro externo, aguardar o fim da intrusão e só depois sair dele.”

**Faça e mostre:** volte à posição só em N1 e espere 5 frames processados fora
de N2: `INTRUSION_END` / `INFO` (mensagem `Perigo encerrado: ...`,
`zone_id: zona_perigo`). Em seguida saia também de N1, permaneça visível e
aguarde 5 frames fora de N1: `ATTENTION_END` / `INFO` (mensagem
`Atencao encerrada: ...`, `zone_id: zona_atencao`). Ambos mantêm
`camera_id: cam_0` e o mesmo ID de rastreamento se o rastreador o conservar.
Não há novos snapshots; o anterior continua acessível. O contador não é de
ocupação atual e não volta a zero. A faixa e a borda somem após 10 s da entrada
crítica ou ao clicar em **Reconhecer**, **não** por causa de `INTRUSION_END`.
Para repetir uma entrada, respeite o cooldown de 10 s por pessoa/zona após o
último início. [Configuração][cfg], [entrada][entry], [saída][exit],
[faixa][banner], [cliente][client], [snapshot][alarm].

### 3:00–4:00 · Operação inativa (nova execução)

**Diga:** “Neste protótipo, não há chave no dashboard. Vou reiniciar em modo
inativo. A pessoa continua sendo detectada, mas a regra de zona não gera
alerta.”

**Faça e mostre:** encerre a execução ativa com Ctrl+C e, no mesmo terminal,
inicie sem a flag `--operation-active`:

   ```bash
   python -m munck_safety.app --config config/poc-demo-local.json \
     --evidence-dir "$DEMO/inativa"
   ```

Recarregue a página e reconecte o curl; confirme **✅ Online**, a imagem e
a caixa da pessoa. Mantenha-a dentro de N2. O dashboard mantém os contornos e a
detecção, sem faixa vermelha, sem novos eventos de zona e sem snapshot.
A API pode registrar `SYSTEM_READY` e `HEARTBEAT`, mas não `OPERATION_START`
nem `OPERATION_END` nesta execução. Não há indicação visual de “operação
inativa”; o estado é demonstrado pelo comando de partida e pelo contraste nas
mesmas posições. [Inicialização e parada][startup], [regra inativa][operation],
[laço de detecção][loop], [cliente][client].

## Como ler a evidência e os limites da tela

- SSE em `/events/stream`: o nome de transporte dos registros é
  `event: event`; o tipo de negócio está em `data.kind`. Ao vivo, o JSON traz
  `ts` (UTC), `kind`, `severity`, `camera_id`, `track_id`, `zone_id` e
  `message`, **sem** `id` e `snapshot`. Na conexão, até 200 registros
  persistidos chegam com `is_replay: true`; um `INTRUSION_START` de replay
  não dispara a faixa (embora possa marcar a borda de uma câmera já na tela).
  Conecte antes da entrada para não depender do replay. [Publicação][publish],
  [transporte e replay][sse], [cliente][client].
- `GET /api/events` lista os mesmos tipos em `items`, com `id` e
  `snapshot` (nome de arquivo ou `null`), sem `is_replay`. Use a API e abra
  o JPEG para comprovar a evidência; não conte com um link no dashboard nem
  trate um nome isolado como prova de gravação (este SHA não verifica o
  retorno de `cv2.imwrite`). [Rotas][routes], [consulta][store],
  [gravação do JPEG][jpeg].
- Não há faixa de N1, cores distintas por zona no MJPEG ou faixa que acompanha
  a ocupação em N2. Na saída, mostre o evento em vez de esperar que a faixa
  reaja. A parada do processo não chama o setter de operação: ele poderia
  emitir `OPERATION_END` se fosse chamado com `False` após `True`, mas não
  há botão ou rota para isso no dashboard integrado. Não confundir
  **Reconhecer** com desativar a operação. O cartão **Câmeras Online** nesta
  versão conta câmeras reconhecidas com frames já disponíveis, não comprova
  que continuam transmitindo. A legenda “Aguardando frames…” pode permanecer
  visível mesmo quando a imagem já chegou. [Vídeo anotado][mjpeg], [faixa][banner],
  [cartão da câmera][client],
  [rotas][routes], [operação][operation], [parada][stop], [contadores][stats].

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
     WAL. Confirme que `pgrep -f munck_safety.app` não retorna nada.
  2. Confirme que não restam `events.db-wal` nem `events.db-shm` em `$DEMO/*/`;
     se existirem, há processo com o banco aberto ou houve parada anormal:
     confira o processo antes de apagar.
  3. Apague a pasta da rodada: `rm -rf -- "$DEMO"` (banco, sidecars, JPGs e
     JSONL).
  4. Apague os `events.csv` baixados e qualquer captura, cópia ou gravação feita
     durante a demonstração.
  5. Guarde o clipe passado em `--source` fora de `$DEMO`; a limpeza do app
     nunca o toca. Mantenha ou apague conforme a autorização de uso.

## Verificação na main

SHA: `f4d3b8a14703170a42cb0bb3a244fc6acfe2f6c7`.

**Ensaio executado:** aplicação e modelo `yolo11n.pt` reais, em CPU, sem mocks
ou injeção de eventos. Como não havia webcam no ambiente, a única fonte foi
um MJPEG local a 8 fps, com o recorte de uma pessoa da foto de exemplo
`bus.jpg` da Ultralytics deslocado em frente à câmera simulada. Os polígonos
foram ajustados a esse quadro, preservando os IDs e as regras. Não equivale
a validar vídeo de campo, webcam física ou áudio.

| Passo | Observado no ensaio |
| --- | --- |
| Fora, ativa | `cam_0` apareceu no resumo; antes da entrada, somente `OPERATION_START`, `SYSTEM_READY` e `HEARTBEAT`, sem evento de zona. |
| N1 | SSE ao vivo + API: `ATTENTION_START` / `WARNING`, ID 1; sem JPEG de N1. |
| N2 | SSE ao vivo + API: `INTRUSION_START` / `CRITICAL`, mesmo ID; faixa vermelha, borda e contador 1 vistos no navegador. O único snapshot retornou HTTP 200 e `image/jpeg`. |
| Saída | SSE ao vivo + API: `INTRUSION_END`, depois `ATTENTION_END`, ambos `INFO`; sem novos JPEGs. No navegador após as duas saídas, a faixa já tinha sumido e o contador continuava em 1. |
| Inativa | Nova execução, pessoa enquadrada em N2 e rastreada no navegador, sem faixa e com contador 0. SSE + API: apenas `SYSTEM_READY` e `HEARTBEAT`; nenhum JPEG. A parada da execução ativa não registrou `OPERATION_END`. |

**Limite observado com arquivo:** a leitura direta do MP4 com a mesma
trajetória chegou a `video_finished` sem registrar as transições de zona.
Para o ensaio acima foi necessário cadenciar a fonte. A contagem exata de
frames, o cooldown, o comportamento do botão **Reconhecer** e as regras de
exibição no replay foram conferidos no código, não medidos separadamente no
ensaio. [Captura][capture], [entrada][entry], [saída][exit], [faixa][banner],
[cliente][client].

[cfg]: ../config/1camera_two_zones.json#L20-L87
[geo]: ../src/munck_safety/rules/engine.py#L238-L241
[foot]: ../src/munck_safety/models.py#L69-L97
[startup]: ../src/munck_safety/app.py#L50-L186
[detector]: ../src/munck_safety/detector/person_detector.py#L78-L121
[mjpeg]: ../src/munck_safety/app.py#L268-L290
[client]: ../src/munck_safety/dashboard/server.py#L115-L180
[routes]: ../src/munck_safety/dashboard/server.py#L318-L361
[capture]: ../src/munck_safety/camera/capture.py#L72-L128
[generator]: ../scripts/generate_test_videos.py#L7-L56
[operation]: ../src/munck_safety/rules/engine.py#L67-L135
[health]: ../src/munck_safety/utils/health.py#L88-L95
[entry]: ../src/munck_safety/rules/engine.py#L137-L177
[exit]: ../src/munck_safety/rules/engine.py#L179-L214
[banner]: ../src/munck_safety/dashboard/server.py#L182-L195
[styles]: ../src/munck_safety/dashboard/server.py#L54-L78
[alarm]: ../src/munck_safety/alarm/manager.py#L22-L57
[jpeg]: ../src/munck_safety/alarm/manager.py#L106-L120
[loop]: ../src/munck_safety/app.py#L197-L218
[publish]: ../src/munck_safety/app.py#L99-L119
[sse]: ../src/munck_safety/dashboard/server.py#L390-L424
[store]: ../src/munck_safety/dashboard/store.py#L105-L151
[stop]: ../src/munck_safety/app.py#L235-L265
[stats]: ../src/munck_safety/dashboard/server.py#L197-L218
