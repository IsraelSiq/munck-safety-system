# POC v0.1 — Uma câmera, uma pessoa e uma zona

> POC local de demonstração com uma câmera (v0.2.0), no dashboard integrado em
> `127.0.0.1:8080`.
>
> **Rascunho — comandos e status aguardam aceite do QA.**

## Objetivo e limites

Demonstrar a regra central da Fase 1 sem conectar o sistema ao Munck: com a
operação ativa, uma pessoa detectada entrando na zona configurada gera
`INTRUSION_START`, alarme de demonstração e evidência; ao sair, gera
`INTRUSION_END`.

Esta é uma prova de conceito de **sinalização**. Não controla a máquina, não é
certificação de segurança e não deve ser usada como proteção operacional. A
detecção genérica pode falhar por oclusão, iluminação, chuva, movimento da
câmera e outros fatores. A detecção de EPI permanece desabilitada nesta POC;
validá-la exige um modelo adequado e um protocolo separado.

## Preparar a demonstração

1. Siga o [guia de instalação local](INSTALL-DEMO.md) na raiz do clone.
   Ative o ambiente instalado e faça uma cópia local do perfil:

   ```bash
   source .venv/bin/activate
   mkdir -p artifacts
   POC_CONFIG=artifacts/poc-single-camera-local.json
   cp config/poc-single-camera.json "$POC_CONFIG"
   ```

   Na cópia, ajuste `detector.model_path` para `videos/yolo11n.pt`:
   o instalador baixa o peso em `videos/`, mas o perfil original aponta
   para `yolo11n.pt` na raiz.

2. Grave ou obtenha vídeos de uso autorizado com uma câmera fixa e uma pessoa
   real. Para a sequência principal, use uma pessoa visível que começa fora da
   zona, entra nela, permanece alguns instantes e sai. A confirmação precisa
   de três frames consecutivos com inferência válida e track dentro; a
   saída, de cinco frames com inferência válida sem o track na zona.
   Deixe margem no clipe para confirmar a saída antes do EOF.
   Prepare também, se possível, vídeos separados de uma pessoa
   que permanece fora da zona e de uma pessoa na zona com a operação inativa.
   Não publique imagens sem autorização dos participantes.

   Use vídeo real controlado como evidência principal. O script
   `scripts/generate_test_videos.py` desenha retângulos e serve apenas para
   verificar visualmente o fluxo; não valida a capacidade do detector.

3. Calibre o polígono em `$POC_CONFIG` para o enquadramento
   utilizado. Os pontos são coordenadas normalizadas de 0 a 1; os valores
   incluídos são apenas um exemplo e não representam uma zona real de operação.

4. O dashboard nesta configuração escuta somente em `127.0.0.1`. Mantenha-o
   nessa interface durante a demonstração: o servidor não tem autenticação
   nem TLS e a configuração rejeita hosts fora de loopback. Não exponha a
   porta 8080 por proxy ou túnel.

Para usar a webcam definida como fonte padrão, omita `--source`: o valor `"0"`
da configuração é convertido no índice inteiro da webcam pelo capturador.

## Calibrar a zona

Prepare o [ambiente GUI separado](INSTALL-DEMO.md#preview-e-calibração-opcionais-com-interface-gráfica)
e use a ferramenta sobre a mesma fonte que será usada na POC:

```bash
artifacts/gui-venv/bin/python scripts/calibrate_zone.py --source videos/poc_entrada_saida.mp4 \
  --camera-id poc_camera --zone-id poc_zona
```

Clique para adicionar vértices, `Backspace` remove o último, `Enter` salva e
`ESC` cancela. Copie o polígono normalizado (0 a 1) para `zones` em
seu perfil local e confira que o `camera_id` coincide com o da
câmera configurada. A ferramenta não grava `level`; a zona da POC é
crítica por padrão. Refaça a calibração se o enquadramento mudar.

## Usar `--evidence-dir`

`--evidence-dir <pasta>` reúne `events.jsonl`, `events.db` e a subpasta
`snapshots/`. Espaços nas extremidades são removidos; valor vazio ou só
com espaços é rejeitado com erro de CLI (`--evidence-dir não pode ser vazio.`).
Use uma pasta por rodada para não misturar evidências.

## Executar os cenários

### Positivo: fora → dentro → fora, operação ativa

Com um vídeo controlado chamado `videos/poc_entrada_saida.mp4`:

```bash
python -m munck_safety.app \
  --config "$POC_CONFIG" \
  --source videos/poc_entrada_saida.mp4 \
  --operation-active \
  --evidence-dir artifacts/poc-entrada-saida
```

`--evidence-dir` define onde serão gravados o JSONL, os snapshots e o SQLite.
Confirme no dashboard ou no log que `INTRUSION_END` foi emitido **antes** de
interromper o processo; se o vídeo terminar antes disso, a rodada não
demonstrou o encerramento da intrusão.

Para um arquivo de vídeo local, a captura entrega todos os frames decodificados
em ordem, sem descartá-los quando a fila enche. Nesse caso, a leitura espera
espaço na fila em vez de seguir o FPS do vídeo em tempo real. Webcam e RTSP
continuam descartando o frame mais antigo quando a fila enche.

Este perfil não habilita a repetição. No fim do arquivo, a captura
registra `video_finished` e termina; o app emite `STREAM_LOST` se a
câmera estava online. O app ainda processa os frames da fila sem
recolocar a câmera online e continua servindo o dashboard. Após confirmar
os eventos esperados (ou registrar a rodada como incompleta), pressione
`Ctrl+C` para encerrar o processo.

### Negativo: pessoa fora da zona, operação ativa

Use um vídeo real em que a pessoa permaneça fora do polígono:

```bash
python -m munck_safety.app \
  --config "$POC_CONFIG" \
  --source videos/poc_fora_zona.mp4 \
  --operation-active \
  --evidence-dir artifacts/poc-fora-zona
```

Resultado esperado: nenhum `INTRUSION_START` para essa passagem.

### Negativo: pessoa na zona, operação inativa

Execute sem `--operation-active` com uma pessoa visível na zona. Neste
perfil, o controle de operação pelo dashboard está desabilitado:

```bash
python -m munck_safety.app \
  --config "$POC_CONFIG" \
  --source videos/poc_dentro_sem_operacao.mp4 \
  --evidence-dir artifacts/poc-sem-operacao
```

Resultado esperado: nenhum `INTRUSION_START`. Podem existir eventos
informativos/de saúde, que não são alarmes de intrusão.

Todos os cenários usam a mesma configuração calibrada e fornecem um diretório
de evidências diferente na linha de comando; o banco SQLite será criado como
`events.db` dentro dele. Execute uma demonstração por vez, pois todas usam a
porta 8080 para o dashboard. Não apague as evidências até confirmar que há cópia.

## Conferir e registrar evidências

- Abra `http://127.0.0.1:8080` na máquina que executa a POC e confirme os
  eventos no dashboard.
- Confira `events.jsonl`, `events.db` e os JPGs em `snapshots/` na pasta passada a
  `--evidence-dir` para cada cenário (`artifacts/poc-entrada-saida/`,
  `artifacts/poc-fora-zona/` ou `artifacts/poc-sem-operacao/`).
- No cenário positivo, procure `INTRUSION_START` e `INTRUSION_END`, além do
  snapshot JPG associado ao início da intrusão. Consulte
  `/api/events?kind=INTRUSION_START` para obter o nome em `snapshot` e abra
  `/snapshots/<nome>` no mesmo servidor. O painel de eventos não exibe os JPGs
  automaticamente.
- Registre para cada cenário: vídeo/fonte, configuração e zona usadas,
  horários, eventos esperados e observados, snapshots e qualquer falha ou
  detecção perdida.
- Faça várias passagens e teste os negativos; uma demonstração visual isolada
  não estima taxa de falsos positivos/negativos nem comprova desempenho em
  campo.

O alarme sonoro depende do dispositivo de áudio e pode degradar para um beep
de terminal. A POC não integra sirene física.

## Critérios de aceite da demonstração

- A câmera e o detector iniciam com a fonte escolhida.
- Com operação ativa, uma entrada confirmada gera `INTRUSION_START` uma vez,
  evidência e, após a saída confirmada, `INTRUSION_END`.
- A passagem inteiramente fora da zona não gera `INTRUSION_START`.
- Uma pessoa na zona com operação inativa não gera `INTRUSION_START`.
- Os eventos e snapshots podem ser conferidos no dashboard e nos arquivos
  locais.
- Falhas, perda de detecção e resultados divergentes são registrados como
  limitações/falhas da rodada, não apresentados como sucesso.

## Próximas validações

Após a POC controlada, repetir com webcam/RTSP e diferentes condições de
iluminação, oclusão e movimento de câmera. Validar quatro câmeras, hardware
Jetson, calibração física da área de risco e EPI em etapas independentes antes
de qualquer decisão de uso operacional.
