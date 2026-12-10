# 🏗️ MUNCK Safety System

> **POC local de demonstração de monitoramento de zonas de risco em operações com Caminhão Munck**
> Dois níveis de alerta | YOLO11n + ByteTrack | Dashboard local em tempo real | Demo com 4 câmeras simuladas (Blender)

**Esta é uma prova de conceito para demonstração local.** Não é um sistema pronto
para campo, não tem validação operacional nem certificação de segurança e não
deve ser usado como proteção de pessoas. Use o dashboard integrado em
[127.0.0.1:8080](http://127.0.0.1:8080/). **Não inicie o legado
`web_server.py`**: ele roda separadamente na porta 5000, sem autenticação.
O padrão é `127.0.0.1:5000`; `MUNCK_WEB_HOST=0.0.0.0` o expõe em todas
as interfaces.

## 📊 Status Atual

| Componente | Status | Detalhes |
|-----------|--------|----------|
| **Detecção de pessoas** | ✅ IMPLEMENTADO | YOLO11n + ByteTrack, confirmação temporal + histerese |
| **Dois níveis de alerta** | ✅ IMPLEMENTADO | ATTENTION (N1) + CRITICAL (N2) |
| **Dashboard** | ✅ IMPLEMENTADO | MJPEG, SSE, SQLite; escuta só em loopback |
| **Controles da demo** | ✅ IMPLEMENTADO | Faixas N1/N2, reconhecimento visual e alternância local da operação com opt-in |
| **Retenção de evidências** | ✅ IMPLEMENTADO | Eventos, snapshots e JSONL descartados após `retention_days` |
| **Demo com 4 câmeras** | ✅ ENSAIO APROVADO | Apresentação local aprovada pelo QA em `0e6ea1e`, com o perfil `config/blender_4cameras.json` e os MP4s fora do Git |
| **EPI (PPE)** | 🧪 EXPERIMENTAL | Código presente; desabilitado por padrão, sem modelo no repositório |
| **Jetson Orin Nano** | 📋 A VALIDAR | Sem resultados de desempenho em hardware nem pipeline TensorRT dedicado |
| **CI** | ✅ ATIVO | GitHub Actions: pytest com cobertura mínima de 81%, Ruff e pip-audit |
| **Benchmark sintético** | ✅ IMPLEMENTADO | Cena Blender, gabarito, replay determinístico em CPU e métricas; vídeos completos do benchmark e resultados finais ainda não publicados |

## 🎯 Arquitetura de Zonas

O sistema avalia **polígonos estáticos independentes** por câmera. As zonas
podem se sobrepor, como neste exemplo, mas não precisam ser concêntricas;
um mesmo track pode disparar alertas nos dois níveis.

Na simulação aprovada por Israel, a zona de atenção (N1) é um círculo de
16 m de raio a partir do centro do caminhão, e a zona de perigo (N2) vai
até 5 m das bordas do chassi. O app usa polígonos na imagem e não calcula
distâncias em metros. Veja [a modelagem e seus limites](docs/MUNCK-MODEL.md).

```
┌──────────────────────────────────────┐
│   ZONA N1 — ATENÇÃO (level: attention)│  → ATTENTION_START + som se disponível
│   ┌──────────────────────────┐       │  → registro em log
│   │  ZONA N2 — PERIGO        │       │
│   │  (level: critical)       │       │  → INTRUSION_START + som
│   │                          │       │  → snapshot (se ativo) + registro crítico
│   └──────────────────────────┘       │
└──────────────────────────────────────┘
```

O código atual não calcula raio nem ângulo da lança. O centro inferior da
caixa da pessoa precisa estar estritamente dentro do polígono; a borda não
conta. Por padrão são 3 quadros processados para confirmar a entrada, 5 sem
o track na zona para confirmar a saída e 10 s de cooldown por zona e track.

## 🏃 Início rápido

### 1. Demo auxiliar (1 câmera simulada, CPU)

Em Linux x86_64 com Python 3.12 e [uv 0.13.10](https://docs.astral.sh/uv/getting-started/installation/),
execute na raiz do clone:

```bash
bash scripts/setup_demo.sh
SDL_AUDIODRIVER=dummy .venv/bin/munck-safety --config config/demo.json --operation-active
```

Abra [127.0.0.1:8080](http://127.0.0.1:8080/) para ver a câmera simulada;
o clipe repete até você parar o app com Ctrl+C. `scripts/setup_demo.sh`
cria a `.venv` a partir de `uv.lock` (`uv sync --locked`),
roda `pip check` e baixa o peso `yolo11n.pt` e um clipe de amostra para `videos/`,
conferindo o SHA-256 de cada arquivo contra `scripts/demo-assets.txt`. Detalhes em
[docs/INSTALL-DEMO.md](docs/INSTALL-DEMO.md).

### 2. Demo com 4 câmeras (vídeos do Blender)

Os quatro MP4 do Blender **não estão no Git** e não são baixados pelo
instalador. Obtenha os originais com a equipe, coloque-os em `videos/blender/`
com os nomes do manifesto e só inicie o app se a verificação listar os quatro
arquivos como `OK`:

```bash
bash scripts/setup_demo.sh   # instala a .venv e baixa os ativos da demo de uma câmera
sha256sum --check scripts/blender-4cameras-checksums.txt &&
  PYTHONPATH=src .venv/bin/python -m munck_safety.app --config config/blender_4cameras.json \
    --evidence-dir "artifacts/demo-blender-$(date +%s)" --operation-active
```

O manifesto `scripts/blender-4cameras-checksums.txt` lista `cam_frente_esq.mp4`,
`cam_frente_dir.mp4`, `cam_tras_esq.mp4` e `cam_tras_dir.mp4`. A configuração
tem uma zona N1 e uma N2 por câmera, snapshots ligados e EPI desligado.
O exemplo usa uma pasta de evidências por rodada; sem `--evidence-dir`, o
perfil usa `artifacts/blender_4cameras/`. O perfil já habilita o controle
de operação e repete cada MP4 ao terminar, sem sincronizar os reinícios.
Encerre com Ctrl+C. Veja o [roteiro da demonstração](docs/ROTEIRO_DEMO_POC.md).

O QA ensaiou esse perfil em Chromium, conferindo o loop dos quatro vídeos,
o histórico com evidências JPG e a pausa e retomada da operação. A aprovação
cobre a apresentação nominal com vídeos sintéticos, não os outros perfis.

### Editar zonas N1/N2 no dashboard

O editor e o JPEG bruto ficam desativados por padrão. Para permitir calibração,
defina `"zone_editor_enabled": true` no objeto `dashboard` do perfil. Se precisar
pausar pelo dashboard, habilite também `"allow_operation_toggle": true`.

Pause a operação antes de editar. No cartão da câmera, escolha **Editar zonas**,
selecione N1 (atenção) ou N2 (perigo) e ajuste os vértices na imagem congelada,
ou clique em **Redesenhar**. Compare as áreas atual e proposta (percentual da
imagem, não metros quadrados), confira o aviso de redução e confirme a mudança
antes de clicar em **Salvar zona**. O novo contorno vale imediatamente; reative
a operação para retomar os alertas. Cada mudança salva gera um evento
`ZONE_CALIBRATION` no SQLite com câmera, zona, vértices e áreas antes/depois.
O registro é gravado antes da troca do arquivo e indica se a alteração foi
aplicada, não aplicada ou ficou com resultado pendente.

As alterações ficam na pasta de evidências, separadas por perfil e por câmera.
Use o mesmo `--config` e a mesma pasta de evidências para reutilizá-las após
reiniciar. Uma pasta nova começa com os polígonos originais do perfil, sem
alterar o JSON da instalação nem a calibração das outras câmeras. Trocar a fonte
de uma câmera (inclusive por `--source`) não reaproveita sua calibração anterior.

### 3. Câmera real com dois níveis (1 câmera)

```bash
.venv/bin/munck-safety --config config/1camera_two_zones.json --operation-active
```

### Opções do app

Use `munck-safety` ou `python -m munck_safety.app` no ambiente instalado.

| Opção | Efeito |
|---|---|
| `--config ARQUIVO` | Carrega o JSON; padrão: `config/example.json`. |
| `--source FONTE` | Troca a fonte da primeira câmera: índice, arquivo ou URL RTSP. |
| `--operation-active` | Inicia com as regras de zona ativas. Sem a opção, inicia com a operação inativa; captura e saúde continuam, mas não há alertas de zona nem avaliação de EPI na zona enquanto estiver inativa. |
| `--evidence-dir PASTA` | Redireciona JSONL, snapshots e SQLite (`events.db`); remove espaços nas extremidades e rejeita valor vazio. |
| `--show-preview` | Mostra detecções e zonas em uma janela OpenCV; requer o ambiente separado com GUI. |

## 🔒 Dashboard só em loopback

O dashboard não tem autenticação nem TLS. Com `dashboard.enabled` verdadeiro,
`dashboard.host` precisa ser `127.0.0.1`, outro endereço IPv4 de loopback ou
`localhost`; qualquer outro valor (por exemplo `0.0.0.0`) é recusado ao carregar
a configuração. Não exponha a porta por proxy ou túnel.

Endpoints: `/`, `/api/events`, `/api/summary`, `/api/export.csv`,
`/snapshots/<arquivo>`, `/camera/<id>/stream` (MJPEG) e `/events/stream` (SSE).
`/snapshots/` serve apenas JPEGs da pasta `snapshots/` que estão registrados em
um evento.

O painel separa operação, disponibilidade do modelo, conexão SSE e estado
do vídeo. Uma câmera pode ficar indisponível na tela se o JPEG parar de
atualizar, mesmo com captura ativa. Alertas associados a câmera indisponível
aparecem como **Último estado conhecido** quando não há alerta ao vivo na
faixa. Entre alertas ao vivo, N2 (vermelho) tem prioridade sobre N1 (âmbar).
**Reconhecer** oculta o nível exibido no navegador, sem encerrar o alerta
nem desativar a operação.

**Limitação conhecida:** quando o SSE desconecta, a faixa e os cartões
indicam a perda da conexão. O contador **CÂMERAS ONLINE**, porém, mantém o
último valor sem sinalizar que está desatualizado. Não o use para avaliar
a disponibilidade das câmeras durante a desconexão.

Quando `dashboard.allow_operation_toggle` é `true`, a página pode ativar
ou desativar as regras via `POST /api/operation`; esse controle local está
habilitado em `config/demo.json` e `config/blender_4cameras.json` e
desligado por padrão. Não controla o Munck, a captura nem a inferência de pessoas.

## 🗂️ Evidências e retenção

- `alarm.artifacts_dir` guarda `events.jsonl` e os JPGs em `snapshots/`;
  `dashboard.db_path` define o SQLite separadamente. `--evidence-dir`
  reúne os três na mesma pasta. No POSIX, a pasta de evidências, `snapshots/` e
  a pasta do SQLite devem pertencer ao usuário efetivo e ter modo `0700`.
  Na partida, pastas do próprio usuário sem escrita para grupo/outros (por
  exemplo, `0755`) são ajustadas para `0700`. Pastas graváveis por grupo/outros
  ou de outro dono são recusadas. Durante a execução, qualquer acesso para
  grupo/outros também é recusado. Nenhuma dessas pastas pode ser
  um link ou uma junção. Os ancestrais devem pertencer ao usuário ou ao root e
  não permitir escrita por grupo/outros, exceto em diretórios com sticky bit
  (como `/tmp`), onde as entradas do caminho também devem ter dono confiável.
- Esta POC local confia no usuário que a executa e no administrador do sistema:
  outros processos com o mesmo UID ou privilégios de administrador ficam fora
  desse isolamento. No Windows, use uma pasta com ACL restrita a esse usuário;
  a aplicação não valida ACLs. SQLite roda no processo da aplicação, sem worker.
- Snapshots são gravados em `INTRUSION_START` (N2) e `MODEL_UNAVAILABLE`, quando há frame e
  `alarm.save_snapshots` está ligado. O JPG de registro usa qualidade 70 e no máximo
  640 px no lado maior, sem ampliar a imagem nem alterar o frame de detecção.
  JPGs legados na raiz da pasta são movidos para `snapshots/` na partida.
- `dashboard.retention_days` (padrão 30, mínimo 1) vale para eventos do SQLite,
  snapshots e linhas do JSONL, com um único instante de corte por ciclo. JPGs
  vinculados ficam enquanto houver evento vigente; só JPGs órfãos vencem pela
  data de modificação. O descarte roda na partida e depois a cada hora; as
  leituras do dashboard já ignoram eventos vencidos mesmo antes do descarte.
- `artifacts/` e `videos/` estão no `.gitignore`.

## ⚙️ Configuração de Zonas

Cada zona no JSON define seu nível de risco (`critical` se omitido) e ao
menos três vértices com coordenadas normalizadas de 0 a 1. Exemplo de
entrada para a lista `zones`:

```json
{
  "zone_id": "zona_atencao",
  "camera_id": "cam_0",
  "label": "Área de Operação",
  "level": "attention",
  "points": [{"x": 0.1, "y": 0.9}, {"x": 0.5, "y": 0.2}, {"x": 0.9, "y": 0.9}]
}
```

IDs de câmera e de zona repetidos são recusados ao carregar a configuração.

Calibre os polígonos no ambiente GUI descrito no
[guia de instalação](docs/INSTALL-DEMO.md):
```bash
artifacts/gui-venv/bin/python scripts/calibrate_zone.py --source 0 --camera-id cam_0
```

## 🔊 Comportamento de Alarme

| Nível | Evento | Som | Snapshot | Log |
|-------|--------|-----|----------|-----|
| N1 — Atenção | `ATTENTION_START` / `ATTENTION_END` | Na entrada: tom de 600 Hz via winsound, campainha do terminal com pygame ou silêncio no fallback | ❌ | ✅ |
| N2 — Perigo | `INTRUSION_START` / `INTRUSION_END` | Na entrada: arquivo via pygame (ou campainha sem arquivo), três tons de 1000 Hz via winsound ou campainha no fallback | Entrada, se habilitado | ✅ |

## 🏗️ Arquitetura

```
Câmera (thread/câmera)
  → PersonDetector (YOLO11n + ByteTrack)
  → RulesEngine (zona ATTENTION ou CRITICAL)
  → AlarmManager (som diferenciado + snapshot + JSONL)
  → EventStore (SQLite)
  → DashboardServer (MJPEG + SSE, 127.0.0.1:8080)
```

### Estrutura do repositório

| Caminho | Conteúdo |
|---|---|
| `src/munck_safety/` | Captura, detecção, regras, evidências, dashboard integrado e replay offline |
| `config/` | Perfis JSON para as demos e fontes próprias |
| `scripts/` | Instalação, calibração, manifestos de ativos e avaliação do benchmark |
| `sim/` | Cena Blender, atores e gerador do gabarito sintético |
| `tests/` | Testes automatizados |
| `dashboard/` | Página do legado Flask, não usada pelo dashboard integrado |

## 🧪 Testes e CI

Na raiz do clone, instale as dependências de desenvolvimento e rode os checks:

```bash
uv sync --locked --python 3.12 --extra dev --no-install-project
PYTHONPATH=src .venv/bin/python -m pytest tests -q --cov=munck_safety --cov-fail-under=81
.venv/bin/ruff check .
```

Esse comando de instalação prepara os testes a partir do código-fonte.
Para instalar o executável da demo, use `scripts/setup_demo.sh`.

O workflow **Python CI** (`.github/workflows/ci.yml`) roda em push e PR para `main`
com Python 3.12: instala as dependências de `uv.lock`, gera e instala o wheel,
valida `config/demo.json` e `scripts/setup_demo.sh`, roda o pytest com
cobertura mínima de 81%, exige aprovação do Ruff e audita as dependências
com pip-audit.

O [benchmark sintético](docs/BENCHMARK.md) é separado da demonstração.
O gerador produz quatro vistas sincronizadas e um gabarito de pessoas e
eventos de zona. O replay usa o relógio do vídeo, e a avaliação compara
detecções e eventos lógicos com o gabarito, sem medir desempenho em campo.
Os vídeos completos do benchmark e as métricas finais ainda não foram publicados.

## 📁 Configs disponíveis

| Arquivo | Descrição |
|---------|-----------|
| `config/demo.json` | 1 clipe de amostra em loop, CPU, snapshots desligados e controle local da operação |
| `config/blender_4cameras.json` | 4 vídeos do Blender em loop, N1+N2 por câmera e controle local da operação |
| `config/1camera_two_zones.json` | 1 câmera, 2 zonas (N1+N2) |
| `config/1camera_real.json` | Webcam 0, uma zona crítica; confirmação em 2 quadros, confiança 0,25 |
| `config/2cameras_real.json` | Webcams 0 e 1, uma zona crítica por câmera |
| `config/example.json` | Webcams 0 a 3, uma zona de atenção por câmera; detector EPI desabilitado |
| `config/poc-single-camera.json` | POC mínima, 1 câmera + 1 zona |

## 🗺️ Roadmap até a versão final

A **apresentação** usa a demo local de 4 câmeras aprovada no ensaio do QA.
As fases 1, 3 e 4 já estão em `main`; as demais fases da **versão final**
continuam planejadas:

1. **Fechar a demo de 4 câmeras:** concluído para a apresentação nominal da POC local de demonstração.
2. **Provar os alertas (benchmark):** rodar o [benchmark sintético](docs/BENCHMARK.md) na cena Blender para medir pessoas perdidas e tempo até o alarme.
3. **Áreas de intrusão configuráveis:** concluído em `main`. O dashboard edita os polígonos N1/N2 por câmera com opt-in (`dashboard.zone_editor_enabled`), operação pausada e auditoria `ZONE_CALIBRATION`; veja [Editar zonas N1/N2 no dashboard](#editar-zonas-n1n2-no-dashboard).
4. **Logs e print leve no alerta:** concluído em `main`. A retenção usa um único corte por ciclo para SQLite, JSONL e JPGs, e o snapshot do alerta sai em JPEG compacto (até 640 px no lado maior, qualidade 70).
5. **EPI com YOLO (em paralelo):** integrar modelo YOLO treinado para capacete e colete (frente já iniciada em paralelo).
6. **Câmera IP na lança — Piloto A (após a apresentação):** 5ª câmera na ponta da lança olhando para baixo, simulada no Blender, com zona móvel ao redor da carga; raio ainda a definir com a segurança do trabalho.
7. **Ensaio final e documentação:** validação ponta a ponta da versão final e atualização da documentação.

O simulador 3D em tempo real fica para depois da apresentação. Veja o
detalhamento do que já existe em `main` versus o que está planejado em
[docs/ROADMAP.md](docs/ROADMAP.md).

## 📚 Guias

- [Instalação e pré-requisitos](docs/INSTALL-DEMO.md) · [Roteiro de quatro câmeras](docs/ROTEIRO_DEMO_POC.md) · [POC com uma câmera](docs/POC-v0.1.md)
- [Arquitetura e API](docs/ARCHITECTURE.md) · [Modelagem e calibração](docs/MUNCK-MODEL.md)
- [Plano de validação](docs/VALIDATION.md) · [Benchmark sintético](docs/BENCHMARK.md) · [Roadmap](docs/ROADMAP.md)
- [Referência do servidor legado](docs/CLOUD_DEMO.md) · [Relatório histórico da PoC](docs/MUNCK_Safety_PoC.pdf)

---

GitHub: https://github.com/IsraelSiq/munck-safety-system
