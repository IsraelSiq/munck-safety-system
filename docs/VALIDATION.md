# Validação — Munck Safety System

O roteiro valida a sinalização da POC local de demonstração em camadas.
Use o dashboard integrado em `127.0.0.1:8080`. Não é uma certificação nem
autoriza uso como proteção operacional.

## Nível 1 — Testes automatizados

Siga [Testes e CI no README](../README.md#-testes-e-ci) para instalar as
dependências de desenvolvimento e rodar pytest e Ruff na raiz do clone.
Para os cenários manuais abaixo, instale o app pelo
[guia local](INSTALL-DEMO.md) e use o Python da `.venv`.

A suíte roda sem câmera real ou inferência sobre vídeo. Ela cobre regras de
zona (operação inativa não gera intrusão, mas não silencia a aplicação),
ocupação, confirmação e histerese; saúde e heartbeat; EPI inconclusivo,
janela e severidade; configuração e isolamento de evidências; SQLite,
filtros/paginação, entrega de snapshots e controles locais da operação,
incluindo o encerramento de alertas ativos por nível. Não mede acurácia
nem latência em campo.

## Nível 2 — Arquivos de vídeo controlados

Prepare arquivos autorizados de pessoas reais, com enquadramento fixo e
intervalos suficientes dentro e fora da zona. Use o [roteiro da POC
com uma câmera](POC-v0.1.md) para preparar `$POC_CONFIG` com o peso
verificado, calibrar as zonas e separar as evidências. Os
MP4 gerados por `scripts/generate_test_videos.py` têm desenhos sintéticos e
não servem de dataset para o detector de pessoas.

| Cenário | Resultado de zona esperado |
|---|---|
| Pessoa fora / operação ativa | Sem início de alerta. |
| Entra e permanece em zona crítica | `INTRUSION_START` por track confirmado e snapshot, se habilitado. |
| Entra e sai de zona crítica | `INTRUSION_START` e depois `INTRUSION_END` após a histerese. |
| Entra e sai de zona de atenção | `ATTENTION_START` e depois `ATTENTION_END`, sem snapshot. |
| Duas pessoas na mesma zona | Dois inícios, se confirmados como tracks distintos. |
| Pessoa na zona / operação inativa | Sem alerta de zona; atividade de saúde ainda pode ser registrada. |
| Desativar durante alerta ativo (perfil com opt-in) | `OPERATION_END` e fim dos alertas ativos por nível; vídeo e detecção continuam. |
| Fim normal de MP4 sem loop | `video_finished` no terminal e câmera indisponível; o app emite `STREAM_LOST` se a câmera estava online. O app e o SSE continuam ativos. |
| Fim normal de MP4 em loop | `video_loop_restart` no terminal; a reprodução recomeça sem emitir evento de perda por causa da volta normal. |
| Captura ativa, publicação de JPEG interrompida | Após o timeout, o cartão fica indisponível; a imagem anterior não comprova vídeo ao vivo. Alertas pendentes dessa câmera podem aparecer como último estado conhecido. |
| Modelo de pessoas indisponível durante a operação | O painel indica operação degradada; quadros com falha de inferência não avançam as regras de zona. |
| EPI exigido ausente | Com modelo habilitado e resultado conclusivo durante operação ativa, `PPE_NON_COMPLIANT` após a janela configurada (padrão 5 s). Nenhum resultado associado não conta como violação. |
| EPI volta a atender os requisitos | `PPE_COMPLIANT` se já havia violação ativa. |

```bash
python -m munck_safety.app --config "$POC_CONFIG" \
  --source videos/cenario_02_entrada_saida.mp4 --operation-active \
  --evidence-dir artifacts/cenario-02
python -m json.tool --json-lines artifacts/cenario-02/events.jsonl
```

Para N1 e N2 na mesma rodada, use uma cópia calibrada de
`config/1camera_two_zones.json` com o host em loopback. Para EPI, configure
os pesos e os requisitos de zona conforme a [arquitetura](ARCHITECTURE.md#regras-por-zona-e-epi).

## Nível 3 — Webcam controlada

```bash
python -m munck_safety.app --config "$POC_CONFIG" \
  --source 0 --operation-active --evidence-dir artifacts/webcam
```

- [ ] Conferir o polígono e o track no MJPEG em [127.0.0.1:8080](http://127.0.0.1:8080).
- [ ] Fora da zona, não há intrusão; dentro, a POC confirma em 3 quadros processados.
- [ ] Na saída, a POC usa 5 quadros processados sem o track na zona.
- [ ] Conferir JSONL, SQLite e JPG da entrada crítica. O número de quadros não garante tempo em segundos.
- [ ] Opcionalmente testar `--show-preview` com OpenCV com GUI e sessão gráfica.

## Nível 4 — Quatro arquivos em paralelo

O QA aprovou a sequência nominal com o perfil Blender em `0e6ea1e`.
O [registro do ensaio](ROTEIRO_DEMO_POC.md#ensaio-aprovado-pelo-qa)
separa o que foi observado dos cenários de validação propostos neste guia.

Use a [demo com vídeos do Blender](../README.md#2-demo-com-4-câmeras-vídeos-do-blender)
com os quatro MP4s em loop e alternância da operação pelo painel,
ou calibre uma cópia de `config/example.json` como `config/local_4cameras.json`
e informe seus quatro vídeos em ordem (frente esquerda, frente direita,
traseira esquerda, traseira direita):

```bash
python scripts/simulate_4cameras.py --config config/local_4cameras.json \
  --videos videos/cam0.mp4 videos/cam1.mp4 videos/cam2.mp4 videos/cam3.mp4
```

O script inicia com operação ativa. A base `config/example.json` tem zonas
de atenção; use `level: "critical"` para testar intrusão e snapshot. Meça
FPS processado por fonte, latência até o alerta, CPU/RAM e independência do
estado entre câmeras. A ordem de quadros de cada arquivo local é preservada,
mas não há sincronização por timestamp entre fontes.

Para avaliar detecções e eventos contra uma referência sintética com as
quatro vistas sincronizadas, use o [benchmark](BENCHMARK.md). O replay
offline mede tempo no vídeo, não latência operacional.
Os vídeos completos do benchmark e as métricas finais ainda não foram publicados.

Para conferir a reconexão do dashboard local, pare o app mantendo a aba
aberta e reinicie-o com o mesmo perfil. Na desconexão, confira a faixa
de SSE e os cartões **Sem conexão**, sem indicação de vídeo ao vivo.
**Limitação conhecida:** o contador **CÂMERAS ONLINE** mantém o último
valor sem indicar que está desatualizado; não o use nesse intervalo. Na
reconexão, confirme que novos quadros chegam sem recarregar a página.

## Nível 5 — RTSP local e reconexão

Com MediaMTX e ffmpeg instalados separadamente, sirva vídeo autorizado e
mantenha a fonte ativa pelo tempo necessário:

```bash
mediamtx &
ffmpeg -re -stream_loop -1 -i videos/cenario_02_entrada_saida.mp4 \
  -c copy -f rtsp rtsp://127.0.0.1:8554/cam1
```

Na aplicação, use a POC calibrada com
`--source rtsp://127.0.0.1:8554/cam1 --operation-active`. Interrompa a
fonte **depois** de receber frames e depois restaure-a. Registre
`STREAM_LOST` quando a captura detectar falhas e/ou `CAMERA_OFFLINE`
quando o monitor detectar timeout de uma câmera antes online; meça o tempo
até receber novos quadros. Depois da primeira publicação, o resumo
considera online a câmera com captura online e recente e JPEG não vencido.
A imagem anterior pode permanecer no cartão offline; confirme a chegada
de novos quadros, não apenas a presença de imagem.

## Nível 6 — Hardware e campo (planejado)

Valide Jetson Orin Nano, JetPack e PyTorch compatíveis, câmeras IP, rede
PoE, armazenamento e áudio em ambiente controlado. Não há
`config/jetson.json` nem pipeline TensorRT dedicado no repositório. Comece
com uma cópia da configuração da POC para uma fonte RTSP antes de testar
quatro fontes.

| Métrica | Meta proposta, não medida |
|---|---|
| FPS processado por câmera (4 simultâneas) | ≥ 10 |
| Latência intrusão → alerta | ≤ 3 s |
| Falso positivo / hora | < 2 |
| Falso negativo / entrada intencional | < 5% |
| Tempo de reconexão | ≤ 10 s |
| Uptime no turno (8 h) | ≥ 99% |

## Cobertura de regressão

```bash
python -m pytest tests/ --cov=munck_safety.rules --cov=munck_safety.ppe --cov-report=term-missing
```
