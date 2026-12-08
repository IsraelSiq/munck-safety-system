# Modelagem do Munck

Referência da POC local de demonstração, não uma calibração de campo.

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

O [benchmark sintético](BENCHMARK.md) usa as zonas aprovadas por Israel:

- **Atenção (N1):** círculo de 16 m de raio a partir do centro do caminhão.
- **Perigo (N2):** área até 5 m das bordas do chassi, sem incluir os
  estabilizadores na medição.

O gerador `sim/gerar.py` projeta nas imagens a geometria de
`sim/operacao.py`. Já `config/blender_4cameras.json` guarda polígonos
normalizados por câmera;
o app não calcula nem verifica distâncias físicas a partir desses pontos.

## Calibração de zonas

Há dois caminhos: o editor do dashboard, que ajusta polígonos N1/N2 com o
app em execução, e o script com interface gráfica do OpenCV, que gera uma
entrada para copiar no perfil JSON. Os dois trabalham em coordenadas
normalizadas do quadro e não medem distâncias físicas.

### Editor no dashboard

Defina `"zone_editor_enabled": true` no objeto `dashboard` do perfil e pause
a operação antes de editar (veja o
[README](../README.md#editar-zonas-n1n2-no-dashboard) e a
[arquitetura](ARCHITECTURE.md#editor-de-zonas-n1n2)). As áreas exibidas são
percentuais da imagem, não metros quadrados. A mudança vale imediatamente,
gera um evento `ZONE_CALIBRATION` e fica na pasta de evidências, separada
por perfil e por câmera, sem alterar o JSON da instalação.

### Script com interface gráfica

Use o [ambiente GUI separado](INSTALL-DEMO.md#preview-e-calibração-opcionais-com-interface-gráfica).

```bash
artifacts/gui-venv/bin/python scripts/calibrate_zone.py \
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
