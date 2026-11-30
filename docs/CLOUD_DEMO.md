# Servidor web legado (Flask + Socket.IO)

Para a **POC local de demonstração**, use o
[dashboard integrado](ARCHITECTURE.md#dashboard-integrado-http) em
<http://127.0.0.1:8080/> e siga o [guia de instalação](INSTALL-DEMO.md).

**Não inicie o legado `web_server.py` para a POC.** Ele usa o servidor de
desenvolvimento Werkzeug, sem autenticação. A porta é 5000 e o bind padrão
é `127.0.0.1`. Se `MUNCK_WEB_HOST` for definido como `0.0.0.0`, escuta
em todas as interfaces em `0.0.0.0:5000`; não faça isso na demonstração.

> **Rascunho — status aguardando aceite do QA.**

O código legado em `src/munck_safety/web_server.py` serve `dashboard/index.html`,
uma página HTML/JS que conecta o Socket.IO explicitamente a
`http://localhost:5000`. O repositório não contém app React nem configuração
de deploy Vercel; a página isolada não reproduz o backend da demo.

## Comportamento do legado

- Quatro slots fixos (`cam_0` a `cam_3`), alimentados por MJPEG em
  `GET /camera/<camera_id>/stream`. Com `--simulate`, o player repete os
  quatro MP4 gerados; **não** executa detecção nem regras. A opção
  `--cameras` aponta para índices de webcams; sem ela ou `--simulate`,
  o servidor não abre fontes.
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
