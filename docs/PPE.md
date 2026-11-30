# Piloto de EPI: capacete e colete

Este perfil experimental verifica EPI **por pessoa rastreada** dentro de uma zona
configurada, durante operação ativa. Use `config/ppe_example.json` separadamente:
dashboard em `127.0.0.1:8081`, evidências em `artifacts/ppe/`. A demo de quatro
câmeras continua em `127.0.0.1:8080`, com EPI desativado e sem mudanças nos vídeos,
no manifesto ou no perfil Blender.

## Dataset e treino

[Ultralytics Construction-PPE Dataset](https://docs.ultralytics.com/datasets/detect/construction-ppe),
equipe Ultralytics, novembro de 2026, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
São 800 imagens de treino e 200 de validação, uma mistura de imagens coletadas
e geradas. O treino filtra as anotações para `helmet`, `vest`, `no_helmet` e
`no_vest`, preservando os IDs originais 0, 2, 6 e 11. Imagens de evidência
derivadas desse dataset são anotadas com previsões do modelo.

Da raiz do repositório, em um ambiente com as dependências do projeto:

```bash
mkdir -p models "$HOME/ppe-training"
curl -fL https://github.com/ultralytics/assets/releases/download/v0.0.0/construction-ppe.zip \
  -o "$HOME/ppe-training/construction-ppe.zip"
curl -fL https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.pt \
  -o models/yolo11n.pt
echo "e5817aa9c73f33e525d76ca6bc6af4e4eac9dcea9bcfef1cfd1a71c09fbc1232  $HOME/ppe-training/construction-ppe.zip" | sha256sum -c -
echo "0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1  models/yolo11n.pt" | sha256sum -c -
.venv/bin/python scripts/train_ppe.py "$HOME/ppe-training/construction-ppe.zip"
```

O script usa YOLO11n pré-treinado, CPU, 8 épocas, resolução de entrada 384,
batch 8 e semente 42. O Ultralytics descompacta o dataset no diretório
configurado em `datasets_dir` e o script salva `weights/best.pt` e
`metrics.json` na pasta de execução sob `models/ppe-runs/`.

Para usar os pesos já treinados, coloque-os em `models/yolo11n-ppe.pt` e
confira `sha256sum -c scripts/ppe-model-checksums.txt`. Para usar o seu treino,
copie o `best.pt` da execução desejada para o mesmo caminho. O manifesto
identifica o artefato avaliado neste piloto e não autentica novos treinos:
ambientes diferentes podem produzir métricas e checksums diferentes. Pesos e
dataset não vão no Git. O CC BY 4.0 é do dataset; consulte a
[licença da Ultralytics](https://www.ultralytics.com/license) antes de distribuir
ou integrar os pesos e o software em um produto.

## Executar o piloto

```bash
PYTHONPATH=src .venv/bin/python -m munck_safety.app \
  --config config/ppe_example.json --operation-active
```

Use a webcam padrão ou passe `--source /caminho/para/teste.mp4`. Para outra
câmera ou zona, ajuste uma cópia do perfil: `zones[].points` contém os
vértices normalizados, e `ppe_zones[].required_ppe` indica os itens exigidos
por zona. Use um vídeo autorizado, com a zona calibrada para o enquadramento.
O limiar experimental do detector é 0,40 e a janela de confirmação padrão é 5 s.

As classes `no_helmet` e `no_vest` indicam evidência de ausência. Caixas
sem pessoa associada, ausência de previsão ou sinais contraditórios não
contam como violação. O evento `PPE_NON_COMPLIANT` vai para o histórico
(SQLite/JSONL), não dispara sirene e não gera snapshot de intrusão. Ao
ver todos os EPIs exigidos, o monitor encerra a violação com `PPE_COMPLIANT`;
sair da zona também encerra o evento, sem afirmar que havia equipamentos.

## Resultado de referência

Validação do melhor peso em 200 imagens e 943 caixas do split oficial (CPU,
Ultralytics 8.4.222, PyTorch 2.15.0, imagem 384). AP mede a detecção de
caixas, não a precisão dos alertas por pessoa ao longo de um vídeo.

| Classe | Caixas | Recall | AP50 | AP50–95 |
| --- | ---: | ---: | ---: | ---: |
| Capacete (`helmet`) | 294 | 0,639 | 0,690 | 0,499 |
| Colete (`vest`) | 340 | 0,832 | 0,872 | 0,634 |
| Sem capacete (`no_helmet`) | 179 | 0,397 | 0,452 | 0,262 |
| Sem colete (`no_vest`) | 130 | 0,554 | 0,627 | 0,400 |
| **Média** | **943** | **0,606** | **0,660** | **0,449** |

O recall reportado pelo val é do ponto de operação selecionado pelo Ultralytics,
não uma estimativa a 0,40 no sistema. Em particular, a classe sem capacete já
mostra risco importante de omissões no próprio dataset. Não há conjunto de teste
independente, teste com quatro câmeras reais ou validação em campo. Distância,
oclusão e associação entre pessoas próximas podem alterar o resultado. O
[roadmap](ROADMAP.md) descreve o próximo passo de validação; o protótipo não
substitui inspeção humana nem procedimentos de segurança.

Um teste da aplicação com MP4 feito a partir de uma imagem de validação
confirmou o alerta de ausência dos dois EPIs e o registro em SQLite e JSONL.
Esse teste não valida movimento, reconexão nem latência de câmera real.
