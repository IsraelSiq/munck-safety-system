# Roadmap — Munck Safety System

Escopo atual: **POC local de demonstração**, com dashboard em `127.0.0.1:8080`.
Este documento separa o que já existe na branch `main` do que está planejado até
a versão final.

> **Rascunho — a demo de 4 câmeras ainda tem correções de quedas intermitentes em andamento e aguarda o ensaio e aceite do QA.**

## Marcos de entrega

- **Apresentação:** sai com a demo local de 4 câmeras assim que as quedas intermitentes das câmeras forem corrigidas e o ensaio do QA for aprovado.
- **Versão final:** entregue após a apresentação, incorporando validação por benchmark, áreas de intrusão configuráveis no dashboard, retenção/limpeza de logs com print leve no alerta, detecção de EPI via YOLO e o piloto da câmera na lança.
- **Fora da apresentação:** o piloto da câmera na lança (Piloto A) e o simulador 3D em tempo real ficam para depois da apresentação.

## O que `main` já faz vs. planejado para a versão final

| Característica da versão final | Já existe em `main` (POC v0.2.0) | Planejado / em andamento |
|---|---|---|
| **Dashboard em tempo real (4 câmeras)** | Dashboard integrado em loopback (`127.0.0.1:8080`) com MJPEG, SSE, SQLite e perfil `config/blender_4cameras.json` (MP4s do Blender fora do Git, conferidos por `scripts/blender-4cameras-checksums.txt`). | Corrigir quedas intermitentes das câmeras e concluir o ensaio/aceite do QA para liberar a apresentação. |
| **Confirmação de geração de alertas** | Regras N1/N2 (`ATTENTION_START`/`END`, `INTRUSION_START`/`END`), faixas no dashboard e pipeline do [benchmark sintético](BENCHMARK.md) (gerador Blender, gabarito, replay determinístico e avaliação). Vídeos completos e métricas finais ainda não publicados. | Executar o benchmark na cena Blender para comprovar pessoas perdidas e tempo até o alarme (evento lógico) e definir a linha de base. |
| **Áreas de intrusão configuráveis** | Polígonos normalizados editados manualmente em JSON ou calibrados via script GUI separado (`scripts/calibrate_zone.py`). | Permitir desenhar e editar as áreas de intrusão diretamente pelo dashboard. |
| **Logs, retenção/limpeza e print leve no alerta** | Registro em `events.jsonl` e SQLite com descarte por `retention_days`; snapshots JPG gravados em `INTRUSION_START` (N2) quando `save_snapshots` está ativo, na resolução original do frame. | Consolidar retenção e limpeza de logs/evidências e gerar um print leve de registro no alerta (qualidade compacta voltada a registro, sem exigir resolução máxima). |
| **Detecção de EPI (YOLO)** | `PPEDetector` e `PPEMonitor` implementados e cobertos por testes unitários, desabilitados por padrão e sem modelo treinado no repositório. | **Em paralelo:** integrar modelo YOLO treinado para capacete e colete e validar a detecção no pipeline. |
| **Câmera IP na lança (zona móvel na carga)** | Apenas polígonos estáticos por câmera; o app não calcula raio nem posição/ângulo da lança. | **Decisão tomada — Piloto A (após a apresentação):** 5ª câmera IP na ponta da lança olhando para baixo, simulada no Blender, com zona de intrusão móvel ao redor da carga. O raio da zona será definido com a segurança do trabalho. |
| **Simulador 3D em tempo real** | Cena Blender offline (`sim/operacao.py` / `sim/gerar.py`); a demo reproduz MP4s pré-renderizados. | Fica para depois da apresentação. |

## Fases até a versão final

1. **Fechar a demo de 4 câmeras (apresentação):** estabilizar as quedas intermitentes das câmeras e concluir o ensaio do QA. A apresentação sai com esta entrega.
2. **Provar os alertas com benchmark sintético:** rodar o [benchmark na cena Blender](BENCHMARK.md) para medir pessoas perdidas e tempo até o alarme e revisar a linha de base.
3. **Áreas de intrusão configuráveis no dashboard:** habilitar desenho e edição dos polígonos de intrusão diretamente na interface web, sem depender de edição manual de JSON.
4. **Retenção/limpeza de logs e print leve de registro no alerta:** consolidar a política de retenção e limpeza de evidências e salvar um print leve como registro no momento do alerta.
5. **EPI com modelo YOLO (em paralelo):** treinar/integrar modelo YOLO para capacete e colete — frente já iniciada em paralelo — e validar no pipeline com operação ativa.
6. **Piloto A — câmera IP na ponta da lança (após a apresentação):** incluir a 5ª câmera olhando para baixo simulada no Blender, gerando uma zona de intrusão móvel em volta da carga (região de maior risco de acidentes fatais), com raio a definir junto à segurança do trabalho.
7. **Ensaio final e documentação:** validação ponta a ponta da versão final e atualização completa da documentação do repositório.

> O simulador 3D em tempo real permanece fora do escopo da apresentação e entra apenas após essa entrega.

## Disponível em `main` (pacote v0.2.0)

- [x] POC de uma câmera com zonas por câmera, confirmação, histerese e cooldown.
- [x] Níveis de atenção (N1) e perigo (N2), com respostas sonoras condicionadas ao backend.
- [x] Suporte a múltiplas fontes com captura independente por câmera; repetição opcional de arquivos locais.
- [x] Evidências em JSONL, snapshots e SQLite com retenção por `retention_days`; CLI para isolar a pasta de evidências (`--evidence-dir`).
- [x] Dashboard integrado em loopback com MJPEG, SSE e exportação CSV; o servidor Flask legado não faz parte da POC.
- [x] Estado da operação, do modelo, da conexão e do vídeo visíveis separadamente; alertas ativos N1/N2, último estado conhecido para câmera indisponível e controle local da operação com opt-in.
- [x] Demo com dependências travadas e perfil de quatro vídeos do Blender em loop (`config/blender_4cameras.json`); os MP4s ficam em `videos/blender/`, fora do Git, e são conferidos por `scripts/blender-4cameras-checksums.txt`.
- [x] [Benchmark sintético](BENCHMARK.md) com gerador Blender, gabarito, replay determinístico e relatório. Vídeos completos do benchmark e métricas finais ainda não publicados.
- [x] Monitor de EPI por zona implementado, desabilitado por padrão e dependente de pesos compatíveis.
- [x] Suíte automatizada para regras, saúde, EPI, configuração, persistência, CLI e dashboard; CI com cobertura mínima de 81%, Ruff obrigatório e auditoria de dependências.

## A validar para uso em hardware e campo

- [ ] Repetir a POC com vídeos reais, webcam e RTSP controlados.
- [ ] Medir desempenho e confiabilidade de quatro fontes simultâneas, inclusive quedas e reconexão.
- [ ] Avaliar a eficácia do modelo de EPI (capacete e colete) em cenários controlados.
- [ ] Validar o equipamento, a montagem, os polígonos, o raio da zona móvel na carga e as margens com análise de risco formal e segurança do trabalho.
- [ ] Validar Jetson Orin Nano, exportação TensorRT, consumo, latência e estabilidade em teste prolongado.
- [ ] Avaliar otimizações futuras de rastreamento e inferência em lote.

Veja o [plano de validação](VALIDATION.md) para os cenários e as metas.
Este roadmap não é cronograma de release nem declaração de prontidão
operacional.

O [relatório da PoC de setembro de 2026](MUNCK_Safety_PoC.pdf) é um registro
histórico; suas medições, estimativas de hardware e prazos não descrevem
o estado atual do repositório.
