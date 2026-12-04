# Modelo climático

A issue #69 introduz uma evolução determinística da umidade relativa do ar e
da água superficial por volta em `src/f1_simulator/domain/weather.py`. A seção
[Integração atual](#integração-atual) descreve como ela chega à interface, à
API e ao tempo de volta; o restante deste texto descreve o modelo em si.
Os três valores de entrada (`dry`, `light_rain`, `heavy_rain`) são **intensidades
de chuva prescritas**, não estados da pista. Portanto, uma volta sem chuva
pode começar e terminar com pista molhada.

O estado inicial é anterior à volta 1. Cada saída contém o estado **ao fim**
da volta correspondente. Para cada volta, o modelo aproxima a umidade de um
alvo da intensidade de chuva e depois atualiza a água:

```text
umidade_nova = umidade_atual + resposta * (umidade_alvo - umidade_atual)
evaporacao = evaporacao_por_volta * (1 - umidade_nova / 100)
agua_nova = limitar(agua_atual + aporte_chuva - drenagem - evaporacao, 0, 1)
```

A umidade usa porcentagem de 0 a 100. A água usa um **índice adimensional** de
0 (seca) a 1 (saturada), não milímetros nem um coeficiente de atrito. A
drenagem e a evaporação agem também durante a chuva. Como a unidade temporal
é uma volta, e não minutos, pistas e voltas de duração diferente ainda não
têm secagem comparável. Não há sorteio; os mesmos dados dão a mesma saída.

Os valores padrão de `ASSUMED_WEATHER_PARAMETERS` são hipóteses ilustrativas,
versionadas como `assumed-weather-per-lap-v1` e **não calibradas**. O FastF1
fornece `rainfall` booleano: dele não se pode inferir chuva leve/intensa nem
aderência. O modelo não lê fatos históricos, não estima parâmetros a partir
deles e não determina composto de pneu, atrito ou penalidade de tempo. Essas
integrações ficam para outra etapa, com mapeamento explícito dos rótulos da UI
e parâmetros próprios para os efeitos nos carros.

Verificação isolada: `uv run python -m unittest tests.test_weather`.

## Integração atual

Atualizado em 2026-11-06 (issue #119, ADR 0015).

- **Interface:** a tela de configuração da etapa pinta o clima por volta com os
  rótulos "Seco", "Chuva leve" e "Chuva intensa".
  `frontend/arcade/race_launcher.py` os envia como faixas contíguas `dry`,
  `light_rain` e `heavy_rain`. A regra de torneio "Seco em todas" força pista
  seca em todas as etapas. A tela da corrida mostra a condição da volta do líder.
- **API:** `POST /catalog/grid/run` recebe `setup.weather` (faixas
  `from_lap`/`to_lap`/`rain`). Voltas não cobertas são secas
  (`expand_segments`), e as faixas voltam ecoadas em `setup.weather`. O
  resultado traz `track_conditions`, um registro por volta com chuva, umidade,
  água, temperatura do asfalto, borracha e fator de aderência.
- **Tempo:** os fluxos de água valem por "volta de referência" de 1,5 min
  (`WeatherParameters.reference_lap_minutes`); cada volta real acumula e seca
  na proporção da sua duração (a volta de referência histórica do circuito).
  Sem duração informada, `simulate_weather` mantém o comportamento original por
  volta.
- **Estado da pista** (`domain/track_condition.py`): a cada volta, a
  temperatura do asfalto acelera a evaporação; a água evolui; a temperatura se
  aproxima da temperatura seca do circuito ou até 12 °C abaixo dela
  (saturada); a borracha cresce com o pelotão e a chuva a lava. Tudo vira um
  **fator de aderência** = água × borracha. A água descreve a aderência com o
  pneu adequado: 0,81 com água 0,3 (intermediário) e 0,69 saturada (pneu de
  chuva). Parâmetros `assumed-track-condition-v2`.
- **Motor 2D** (atualizado em 2026-11-23, issue #119; o motor por volta foi
  arquivado e não recebe estas mudanças): a pista avança a cada tick
  (`LiveTrackCondition`). A água e a temperatura evoluem pelo tempo simulado;
  a borracha, pela distância que os carros percorrem **na pista**: 20 voltas
  de carro (`traffic_reference_cars`, o grid cheio) valem uma volta do pelotão
  e recuperam 8 % do que falta. A pit lane não conta, nem o que um carro anda
  depois da bandeirada (na pane seca, só a parte do passo que o carro andou);
  um grid menor ou com abandonos emborracha menos. A lavagem pela água é
  composta: uma volta de referência saturada remove exatamente 30 % da
  camada, qualquer que seja o passo (antes ~26 % com ticks de 0,2 s). O
  cronograma de chuva segue a volta do **líder**.
- **Temperatura por circuito** (do PR #185): o asfalto seco tende a
  28 °C (`circuit:3`), 32 °C (`circuit:1`), 35 °C (`circuit:6`), 27 °C
  (`circuit:13`), 36 °C (`circuit:14`) ou 42 °C (`circuit:69`); os demais
  usam 35 °C. Valores escolhidos, não medidos
  (`assumed-circuit-track-temperature-v1`); as premissas da corrida informam
  a versão e se o circuito caiu no valor padrão (`temperature_fallback`). Em
  pista seca a temperatura não muda o ritmo: só a secagem e o resfriamento
  sob chuva.
- **Tempo de volta:** o fator multiplica o `mu` do carro no motor físico; cada
  carro paga o tempo que a própria física perde naquela pista (pista de curvas
  lentas perde mais). Sai como `weather_ms` na decomposição do motor detalhado
  e entra no `speed_scale` do 2D. O efeito linear antigo (+40% com pista
  saturada, `weather_penalty_ms`) foi removido.
- **Pneus e corrida (#120):** intermediário e chuva com aderência por água,
  troca por clima com viés por piloto, regra de dois compostos suspensa,
  largada com pneu de chuva se a volta 1 estiver molhada, superaquecimento em
  pista secando e mais acidentes e contatos com água e pneu errado
  (`domain/wet_tyres.py`; valores em `docs/modelagem-heuristica.md`, seção 6).
  A tela da corrida mostra a água e a temperatura do asfalto da volta do líder.
- **Contato no 2D (#120, 2026-11-23):** com água na pista, a chance de um
  impacto real virar abandono é multiplicada por `1 + água`
  (`contact_multiplier`), o mesmo "contato × (1 + água)" do motor arquivado.
  Toque leve continua sem consequência e o dano não muda; em pista seca o
  resultado é idêntico ao anterior.
- **Batida sozinho na chuva no 2D (#120, 2026-11-30):** base 0,00045 por volta
  (`assumed-weather-crash-v2`; a v1 usava 0,0008). No Trotman 2004–2024
  (`scripts/analyze_wet_incidents.py`; corrida molhada inferida pelo ritmo das
  voltas mais rápidas, ≥ 7 % mais lento que o normal do circuito), as batidas
  sozinho passam de 0,63 para ~1,9–2,1 por 1000 voltas de carro e as colisões
  de 0,83 para 1,8 (×2,2). O motor não tem batida sozinho no seco, então a
  chuva acrescenta só a diferença: 1,35 por 1000 voltas com a pista saturada,
  pneu certo e piloto neutro, ~1,9 dos 20 carros em 71 voltas de chuva forte
  (antes ~3,4). O ×2 do contato já bate com o ×2,2 das colisões. Essas
  batidas aparecem na classificação com a causa `CONTACT`.
- **Temperatura dos pneus no 2D (#120, 2026-11-23, para avaliação):**
  `domain/tyre_temperature.py` (`assumed-tyre-temperature-v1`). Janela de
  temperatura do asfalto por slick — SOFT 20–38 °C, MEDIUM 25–45 °C, HARD
  30–55 °C; fora dela, 0,2 % de aderência por grau (teto 3 %) e, acima, 3 % a
  mais de desgaste por grau (teto 1,5×). Um jogo novo montado nos boxes sai
  com 3 % menos aderência, que cai com a distância (1,5 km) e cresce 3 % por
  grau de asfalto abaixo de 35 °C (a chuva esfria a pista); a largada não
  paga, por causa da volta de apresentação. O MEDIUM cobre todas as
  temperaturas da tabela de circuitos, então a largada padrão não muda. O
  tempo entra na fatia do pneu e sai também em separado em `speed_breakdown`:
  `tyre_temperature_ms` (custo por volta no instante),
  `tyre_temperature_fraction` (parte da fatia do pneu) e
  `tyre_temperature_lost_ms` (tempo perdido na volta). O painel de
  decomposição do frontend mostra só a fatia do pneu somada.
  Medido em 25 voltas com 20 carros: a 27–28 °C só o aquecimento atua
  (~0,35–0,4 s por troca); a 42 °C o SOFT fica acima da janela e a fatia do
  pneu vai de 0,14 % para 0,41 % em média (máx. 1,05 %), ~5,8 s por carro.
- **Fora da integração:** o controle de prova não reage diretamente à chuva
  (só aos incidentes).
