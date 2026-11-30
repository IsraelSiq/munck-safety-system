# 🌐 Demo web local (Flask + Socket.IO)

A demo é separada do [dashboard integrado](ARCHITECTURE.md#dashboard-integrado-http).
O código em `src/munck_safety/web_server.py` serve `dashboard/index.html`,
uma página HTML/JS que conecta o Socket.IO explicitamente a
`http://localhost:5000`. O repositório não contém app React nem configuração
de deploy Vercel; a página isolada não reproduz o backend da demo.

## Executar localmente

Na raiz do repositório:

```bash
python -m pip install -e '.[web]'
python scripts/generate_test_videos.py
python -m munck_safety.web_server --simulate
```

Abra [localhost:5000](http://localhost:5000) no próprio host. A demo usa o
servidor de desenvolvimento Werkzeug, escuta em todas as interfaces e não
tem autenticação; use apenas em ambiente isolado, sem publicar a porta.
Para testar com webcam em vez de arquivos,
use `--cameras 0` (aceita uma lista de índices, como `--cameras 0 1`).
Sem essas opções, o servidor não abre fontes.

## O que a demo mostra

- Quatro slots fixos (`cam_0` a `cam_3`), alimentados por MJPEG em
  `GET /camera/<camera_id>/stream`. Com `--simulate`, o player repete os
  quatro MP4 gerados; **não** executa detecção nem regras.
- O servidor lê e acompanha `artifacts/events.jsonl` na raiz do projeto,
  aceita os nomes de campo atuais e legados e emite `new_event` por
  Socket.IO. Não consulta SQLite nem acompanha automaticamente caminhos
  alternativos como `--evidence-dir`. Sem esse arquivo, não há eventos
  de detecção para exibir. O leitor pode reler eventos que já estavam no
  arquivo ao iniciar, pois o acompanhamento começa do byte zero.
- O alarme visual reage a `INTRUSION_START` ao vivo; fecha com
  `INTRUSION_END` ou após 6 s. O histórico é reenviado ao conectar.
- `GET /api/stats` e `request_stats` → `stats_update` retornam contagens
  de câmeras com frame armazenado, intrusões lidas e tempo desde o início
  do servidor; `total_people` é fixo em zero. Não são telemetria do
  detector nem comprovação de saúde da câmera.
