# Roadmap — Munck Safety System

Escopo: POC local de demonstração, com dashboard em `127.0.0.1:8080`.

> **Rascunho — status aguardando aceite do QA.**

## Disponível no repositório (pacote v0.2.0)

- [x] POC de uma câmera com zonas por câmera, confirmação, histerese e cooldown.
- [x] Níveis de atenção e perigo, com respostas sonoras condicionadas ao backend.
- [x] Suporte a múltiplas fontes com captura independente por câmera; repetição opcional de arquivos locais.
- [x] Evidências em JSONL, snapshots e SQLite com retenção; CLI para isolar a pasta de evidências.
- [x] Dashboard integrado em loopback com MJPEG, SSE e exportação CSV; o servidor Flask legado não faz parte da POC.
- [x] Estado da operação, do modelo, da conexão e do vídeo visíveis separadamente; alertas ativos N1/N2, último estado conhecido para câmera indisponível e controle local da operação com opt-in.
- [x] Demo com dependências travadas e perfil de quatro vídeos do Blender em loop; os MP4s ficam em `videos/blender/`, fora do Git, e são conferidos pelo manifesto `scripts/blender-4cameras-checksums.txt`.
- [x] [Benchmark sintético](BENCHMARK.md) com gerador Blender, gabarito, replay determinístico e relatório. Os jobs dependem dos ativos de cada perfil; vídeos completos do benchmark e métricas finais ainda não publicados.
- [x] Monitor de EPI por zona implementado, desabilitado por padrão e dependente de pesos compatíveis.
- [x] Suíte automatizada para regras, saúde, EPI, configuração, persistência, CLI e dashboard; CI com cobertura mínima de 81%, Ruff obrigatório e auditoria de dependências.

## Da demo à versão final

Apresentar primeiro a demo de quatro câmeras em loop, sem EPI. Depois, trabalhar em
perfis separados e usar os seguintes critérios de aceite para a versão final:

1. **Quatro transmissões ao vivo.** Substituir os vídeos por fontes reais controladas
   (webcam/RTSP); confirmar quadros novos nas quatro câmeras simultaneamente e medir
   latência, FPS processado, quedas e reconexão por fonte.
2. **Zonas configuráveis por câmera.** Calibrar e salvar os polígonos em um perfil
   local; recarregá-los e confirmar a sobreposição, as entradas/saídas e as margens
   com análise de risco. O JSON é configurável hoje; edição em tempo real não foi validada.
3. **Alertas e evidência.** Provocar uma entrada/saída por câmera. Confirmar o alerta
   no dashboard e o histórico após reiniciar (SQLite e JSONL); para intrusão crítica,
   abrir o JPEG do momento do alerta e conferir câmera, horário e retenção.
4. **Capacete e colete por pessoa.** Usar o [perfil experimental de EPI](PPE.md) em
   imagens reais autorizadas. Medir acertos, falsos alertas e casos inconclusivos,
   por câmera e condição de luz, oclusão e distância, antes de ativar nas quatro fontes.
5. **Validação no hardware final.** Validar montagem e equipamento; medir consumo,
   latência e estabilidade prolongada no Jetson Orin Nano, incluindo avaliação da
   exportação TensorRT.

## Planejado, não implementado

- Zonas dinâmicas a partir da posição/ângulo da lança e da análise de risco.
- Avaliação de otimizações de rastreamento e inferência em lote.

Veja o [plano de validação](VALIDATION.md) para os cenários e as metas.
Este roadmap não é cronograma de release nem declaração de prontidão
operacional.

O [relatório da PoC de setembro de 2026](MUNCK_Safety_PoC.pdf) é um registro
histórico; suas medições, estimativas de hardware e prazos não descrevem
o estado atual do repositório.
