# Benchmark sintético de intrusão

O cenário v1 é a operação simulada do Israel: 180 s, 24 FPS, quatro câmeras
sincronizadas e duas pessoas riggeadas. A zona de atenção tem raio de 16 m a
partir do centro do caminhão. A zona de perigo fica a 5 m do perímetro
retangular **do chassi**, não dos estabilizadores. O benchmark informa perdas
de detecção e tempo até o **evento lógico**, não latência do áudio, da Jetson
ou do sistema em campo.

O gerador, o replay e o cálculo de métricas estão no repositório. Os
vídeos completos do benchmark e as métricas finais ainda não foram
publicados. Os tempos e limiares deste guia são parâmetros do protocolo,
não resultados medidos. Os MP4s da
[demonstração de quatro câmeras](ROTEIRO_DEMO_POC.md) são outro conjunto,
verificado com um manifesto próprio.

## Render fora do CI

Na demonstração interativa do Blender, `USAR_HUMANOS = True` em
`sim/operacao.py` usa os atores riggeados de baixa complexidade. Mude para
`False` para usar os bonecos articulados originais nas mesmas trajetórias.
O gerador do benchmark sempre usa os atores riggeados. A cena mantém a
orientação de chegada dos atores nos pontos de passagem e deixa a carga
parada no ponto de depósito entre a soltura do gancho e a próxima coleta.
Na apresentação, reproduzir os MP4 prontos não executa o Blender.

Requisitos: Blender 4.2 LTS e FFmpeg com libx264. Executar na raiz do repo, com
um diretório de saída novo. O renderer usa Cycles CPU, 8 amostras com denoise,
640×480, 24 FPS e H.264 CRF 20. Não publique os PNG intermediários.

```bash
# 10 s; inclui entradas na zona de perigo.
blender -b --python-exit-code 1 --python sim/gerar.py -- \
  --output artifacts/bench-smoke --first 230 --frames 240

# 3 min; pode levar muitas horas em CPU.
blender -b --python-exit-code 1 --python sim/gerar.py -- \
  --output artifacts/bench-full
```

A saída contém quatro MP4, `config.json` com as zonas projetadas,
`cameras.json` (K em pixels e poses mundo↔câmera), `gt_frames.jsonl`,
`gt_events.json` e `manifest.json` com hashes SHA-256. O índice começa em zero
no primeiro quadro do clipe, independentemente do frame original do Blender.
Caixas visíveis vêm do passe de índices de objetos; caixas amodais e áreas
sem oclusão vêm da malha avaliada pela câmera. A visibilidade é a fração
visível da silhueta **dentro da imagem**. O ponto do pé é o ponto médio dos
pés animados projetado no chão; distâncias de fronteira são positivas
dentro da zona. Episódios já abertos no primeiro quadro ou ainda abertos no
último são marcados como censurados; nesse último caso, não se inventa saída.
As fontes dos atores e a licença estão em [sim/actors](../sim/actors/README.md).

## Replay e leitura do relatório

Na raiz do clone, instale com `uv sync --locked --python 3.12 --no-install-project`.
Obtenha `yolo11n.pt` a partir da
URL em [scripts/demo-assets.txt](../scripts/demo-assets.txt) e confira o
SHA-256 antes de executar. Use um diretório de replay por rodada.

```bash
dataset=artifacts/bench-smoke
weights=videos/yolo11n.pt
repo="$PWD"
.venv/bin/python scripts/evaluate_benchmark.py --dataset "$dataset" \
  --weights "$weights" --verify-only
(cd "$dataset" && PYTHONPATH="$repo/src" "$repo/.venv/bin/python" \
  -m munck_safety.bench --config config.json \
  --weights "$repo/$weights" --output "$repo/artifacts/replay-smoke")
.venv/bin/python scripts/evaluate_benchmark.py --dataset "$dataset" \
  --weights "$weights" --replay artifacts/replay-smoke --output artifacts/report-smoke
```

Como no app, os caminhos relativos dos vídeos são lidos a partir do diretório
de trabalho. Para um dataset gerado, rode o replay na pasta do próprio dataset.

O replay lê um quadro por câmera a cada passo do relógio `frame_idx / fps`
e grava `detections.jsonl` e `events.jsonl`. Os vídeos locais precisam ter
o mesmo FPS constante e a mesma contagem de quadros, além de corresponder à
resolução configurada. O replay usa CPU e YOLO11n/ByteTrack; os padrões de
CLI são `--imgsz 640` e `--threads 1`. No perfil gerado, confiança é 0,45
e IoU de NMS é 0,50. Leia `relatorio.md`, `relatorio.json` e `graficos.svg`.
A associação exige IoU ≥0,50, com desempate por proximidade dos pés.
Para M1–M2, contam entradas observadas com permanência de pelo menos 1 s e
excursão além da faixa de ±0,25 m. O tempo começa na entrada geométrica.
Um START atribuído à pessoa na faixa de tolerância antes da entrada conta
com latência de 0 s se o alarme ainda estiver ativo e o track corresponder à
mesma pessoa na entrada (IoU ≥0,50). Alarmes sem
correspondência não evitam que uma entrada conte como perdida. As quatro
câmeras se combinam por pessoa e zona, de modo que um cruzamento só conta uma
vez. Para a visão por câmera, entram na base os episódios visíveis naquela câmera. A taxa por
hora do smoke é apenas diagnóstico: 10 s não sustentam uma conclusão de campo.
No recall M6, **Pessoa por quadro (câmeras combinadas)** conta uma pessoa
uma vez por quadro quando há pelo menos uma vista elegível. Basta detectá-la
em uma dessas vistas. **Caixa por quadro e câmera (todas as câmeras)** conta
cada vista elegível separadamente, assim como os demais recortes do M6.

## CI e publicação

Empacote cada diretório de saída em um `.tar.gz` com os arquivos na raiz
(`tar -C "$dataset" -czf artifacts/bench-smoke.tar.gz .`). Publique as
duas versões como assets de uma Release do GitHub e registre o SHA-256 de
cada **arquivo compactado** em `BENCH_SMOKE_SHA256` e `BENCH_FULL_SHA256`, nas
variáveis do repositório. Se o tag/nome do asset não corresponder a
`dataset-v1/bench-smoke.tar.gz` ou `dataset-v1/bench-full.tar.gz`, configure
também `BENCH_SMOKE_URL` e `BENCH_FULL_URL`. O runner precisa conseguir
baixar esses assets sem credenciais adicionais.

O smoke roda de forma informativa nos PRs; o completo roda à noite ou
manualmente. Sem o SHA de um asset, o job aparece como ignorado, sem iniciar
um runner. O CI confere o arquivo compactado, o peso e o manifesto antes do
replay, depois publica o relatório como artefato. Não há gate de qualidade até
a revisão de uma linha de base pelo Israel.
