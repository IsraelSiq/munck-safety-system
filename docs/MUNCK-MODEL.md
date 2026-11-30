# Modelagem do Munck

Referência da POC local de demonstração, não uma calibração de campo.

> **Rascunho — comandos e status aguardam aceite do QA.**

## Dados disponíveis — IM-45

| Parâmetro | Valor |
|-----------|-------|
| Comprimento total | 8,50 m |
| Largura | 2,60 m |
| Altura | 3,74 m |
| Carroceria | 3,85 m × 2,35 m |
| Alcance horizontal | 21,20 m ou 16,60 m (por variante) |
| Giro | 360° |
| Ângulo da lança | −90° a +75° |

## Exemplo de instalação: quatro quadrantes

```text
              Frente
cam_frente_esq     cam_frente_dir
      ┌─────────────────────┐
      │ Munck visto de cima │
      └─────────────────────┘
cam_tras_esq       cam_tras_dir
             Traseira
```

O desenho ilustra a montagem sugerida, não uma geometria calculada pelo
software. Em `config/example.json`, cada câmera tem um polígono de atenção:
`zona_frente_esq`, `zona_frente_dir`, `zona_tras_esq` e `zona_tras_dir`.
`config/1camera_two_zones.json` mostra dois polígonos independentes na mesma
câmera, um de atenção e um crítico. Não há associação automática com raio,
alcance ou ângulo da lança. Coordenadas normalizadas `[0,1]` são relativas ao
quadro: recalibre se a posição, a lente ou o recorte mudar.

## Zonas na simulação de Israel

Atenção (N1): 16 m. Perigo (N2): 5 m das bordas do caminhão.
Na cena do [benchmark sintético](BENCHMARK.md), atenção é um **raio a
partir do centro**; perigo é uma **margem a partir do contorno
retangular do chassi**, sem incluir os estabilizadores. O gerador projeta
essa geometria nas imagens. Já `config/blender_4cameras.json` guarda
polígonos normalizados por câmera; o app não calcula nem verifica
distâncias físicas a partir desses pontos.

## Calibração de zonas

```bash
python scripts/calibrate_zone.py \
    --source 0 \
    --camera-id cam_frente_esq \
    --zone-id zona_frente_esq \
    --label "Frente esquerda" \
    --output config/zones_calibrated.json
```

Use OpenCV com suporte a GUI e uma sessão gráfica. Clique para adicionar
vértices no primeiro frame, use Backspace para remover o último, Enter para
salvar três ou mais pontos, ou Esc para cancelar. O script atualiza a lista
de saída, substituindo a entrada com o mesmo ID. Copie a entrada para
`zones` no JSON do app, preservando ou ajustando `level`: a ferramenta não
exporta esse campo e, se omitido, o app usa `critical`. `--zone-id`
tem padrão `zona_<camera-id>`, `--label` tem padrão `Zona de Atuação`
e a saída padrão é `config/zones_calibrated.json`.

## Pendências para validação física

| Item | Motivo |
|------|--------|
| Variante exata do IM-45 | Confirmar alcance (21,20 m ou 16,60 m) |
| Dimensões dos estabilizadores | Definir zona física do chassi |
| Seções da lança | Calcular envelope por ângulo |
| Posição e lente das câmeras | FOV real, sobreposição, pontos cegos |
| Margem de segurança aprovada | Validar com técnico de ST antes de usar |
| Sensor de ângulo da lança | Protocolo: CAN, Modbus, RS-485? |

## Zonas físicas e dinâmicas planejadas

```
Zona física:    chassi + cabine + carroceria + estabilizadores abertos
Zona dinâmica:  f(ângulo_lança, carga, raio) → polígono calculado em runtime
Zona EPI futura: área externa fiscalizada independentemente da operação
```

Hoje `ppe_zones` apenas atribui requisitos a polígonos existentes e a
avaliação de ocupantes depende da operação ativa.

**Importante:** nenhum valor de margem deve ser preenchido sem análise de risco
formal e validação no equipamento real. A tabela técnica não substitui o manual
do fabricante nem laudo de engenharia.
