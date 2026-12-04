# Modelagem heurística da corrida: referência

Este é o lugar para consultar **quais heurísticas o simulador usa, com que
valores e onde mudá-las**. O plano e o histórico das decisões estão no
[PRD](prds/modelagem-pilotos-heuristica.md); a decisão arquitetural está no
[ADR 0008](adr/0008-modelagem-heuristica-sobre-o-motor-calibrado.md).

Valores conferidos no código em 2026-10-30. A modelagem original foi integrada
na branch `67-modelagem-pilotos`, de 2026-10-03.
Combustível e reabastecimento (§6 e tabelas) conferidos em 2026-10-23, branch
`97-modelagem-combustivel`; decisão no
[ADR 0009](adr/0009-combustivel-por-massa-e-reabastecimento.md).
Se um número aqui divergir do código, **vale o código**: atualize este arquivo.

> **Nota de estado (2026-11-12, #154).** O motor por volta (`simulate_detailed_race`,
> `run_detailed_grid_simulation`, `disputes.py`, `lap_time.py`) foi removido de
> `src/`; o único motor é o 2D (`simulate_2d_race`, ADR 0011), montado por
> `run_grid_simulation`. As seções abaixo que falam em "motor detalhado" ou
> "motor por volta" descrevem o comportamento anterior e valem como registro:
> o que continua vigente no 2D está dito nas seções 6, 9 e no ADR 0014. O
> impacto da posição de largada (`grid_start`, §7.2) está arquivado em
> [`TOBEDEFINED/`](../TOBEDEFINED/README.md) (#152); a #108 pode reaproveitá-lo.
> Limitações conhecidas do 2D em §9.

## 1. Princípios

- **Heurístico, não medido.** O professor aceitou modelagem por heurísticas e o
  grupo optou por ela. Nenhum valor desta página descreve pilotos reais; os
  perfis nomeados são caracterizações fictícias.
- **Rotulado.** Todo parâmetro tem origem (`heuristic`, `assumed`,
  `calibrated`, `historical-median`), versão e justificativa, e toda resposta da
  corrida lista em `assumptions` o que foi usado.
- **Reproduzível.** Mesma semente, mesmos dados e mesmos parâmetros dão a mesma
  corrida. Toda aleatoriedade passa pelo `RandomSource` injetado.
- **Neutro por padrão.** Sem os recursos novos, o motor detalhado reproduz
  exatamente o motor calibrado da issue #40 (há teste com hashes de referência).
- **Sem zero silencioso.** Ausência vira erro explícito ou valor de reserva
  declarado, nunca zero.

### 1.1 Seeds de grid e torneio

`grid_seed` controla apenas a seleção do grid aleatório e a geração dos
atributos. `tournament_seed`, quando informada, controla as corridas: cada
etapa recebe uma seed derivada no núcleo por SHA-256 versionado
(`tournament-stage-v1`) sobre `(tournament_seed, stage_index)`. O índice começa
em zero, portanto repetir a mesma pista em etapas diferentes não reutiliza o
mesmo fluxo. A ordem automática das pistas usa a própria `tournament_seed`.

Seeds digitáveis ficam em `[0, 2**53 - 1]`, intervalo preservado exatamente
por clientes JSON que representam números como `double`. A resposta de
`POST /catalog/grid/run` registra `grid_seed`, `tournament_seed`, `stage_index`,
`race_seed` (texto decimal para também representar o fluxo legado de 256 bits)
e `race_stream_id`. Sem `tournament_seed`, permanece o comportamento anterior:
`SeededRandomSource(grid_seed).spawn("race")`. A reprodução é garantida com a
mesma versão de código, Python, parâmetros e dados, não entre versões.

## 2. Onde está cada coisa

| Tema | Código | Parâmetros (versão) |
|---|---|---|
| Atributos de piloto | `domain/driver_attributes.py`, `application/generate_attributes.py` | `ASSUMED_ATTRIBUTE_RANGES` (`assumed-driver-attributes-v4`) |
| Perfis fictícios nomeados | `configs/drivers/perfis-ficticios.json`, `adapters/driver_presets_json.py` | `fictional-driver-presets-v2` |
| Efeito dos atributos no tempo | `domain/attribute_effects.py` | `DETAILED_TYRE_MANAGEMENT` (`detailed-tyre-management-v2`) |
| Disputa de posição | `domain/disputes.py` (arquivado em `TOBEDEFINED/disputes.py`; no 2D a disputa emerge da proximidade espacial) | `DEFAULT_DISPUTE_HEURISTICS` (`dispute-pressure-v1`) |
| SC, VSC e bandeiras | `domain/race_control.py` | `HEURISTIC_RACE_CONTROL` (`heuristic-race-control-v2`) |
| Safety car, bandeira vermelha e zona amarela no 2D | `domain/safety_car.py`, `domain/red_flag.py`, `domain/yellow_flag.py` | `safety-car-assumed-v4`, `red-flag-assumed-v4`, `yellow-zone-assumed-v1` (§5.1) |
| Disputa, largada e erros de pilotagem no 2D | `domain/track_space.py`, `domain/driver_error.py` | `racecraft-assumed-v2`, `opening-pack-assumed-v1`, `passing-opportunity-revalidation-assumed-v2`, `driver-error-assumed-v2` (§6.4) |
| Chances de incidente e resposta escolhidas pelo usuário | `application/run_grid_simulation.py` (`IncidentMultipliers`, `CrashResponse`, `MechanicalResponse`, `ASSUMED_MECHANICAL_HAZARD_SCALE`) | `assumed-mechanical-scale-v1` (§5.2) |
| Reação ao clima | `domain/strategy.py` (`draw_weather_reaction_laps`, `draw_weather_hesitation`) | `heuristic-weather-reaction-v3` (§6.5) |
| Paradas | `domain/strategy.py` (`HeuristicPitStrategy`) | `DEFAULT_HEURISTIC_PIT_PARAMETERS` (`heuristic-pit-v1`) |
| Combustível por massa | `domain/fuel.py` (`FuelModelParameters`, `FuelPlan`, `fuel_lap`), `data/parameters/fuel-v1.json` | `fuel-trotman-v128-2022-2023` (coeficiente calibrado; consumo, reserva e fatores `assumed`) |
| Reabastecimento estratégico | `domain/strategy.py` (`HeuristicPitStrategy` com `FuelStatus`, `FuelStrategyTraits`, `draw_fuel_traits`) | `heuristic-fuel-strategy-v1`; `DEFAULT_FUEL_TRAIT_HEURISTICS` (`heuristic-fuel-traits-v1`) |
| Tempo de parada por carro | `domain/fuel.py` (`RefuelStopParameters`, `sample_refuel_stops`), bloco `refuel_stops` do `fuel-v1.json` | calibrado nas paradas do Trotman 2023–2024 |
| Entrada dos boxes | `domain/track_geometry.py` (`pit_entry_lap_fraction`) | geometria FastF1 (só a posição na volta) |
| Volta de referência | `application/reference_laps.py`, `data/parameters/reference-laps-v1.json` | `historical-median-fastest-laps-v1` |
| Voltas padrão por pista | `application/default_laps.py` | corrida mais recente ou `assumed-distance-rule-v1` |
| Clima e estado da pista | `domain/weather.py` (`step_weather`, `simulate_weather`), `domain/track_condition.py` (`simulate_track_conditions`, `LiveTrackCondition`) | `ASSUMED_WEATHER_PARAMETERS` (`assumed-weather-per-lap-v1`, por volta de referência de 1,5 min), `ASSUMED_TRACK_CONDITION` (`assumed-track-condition-v2`, borracha pelo tráfego no 2D), `ASSUMED_CIRCUIT_TEMPERATURES_C` (`assumed-circuit-track-temperature-v1`) |
| Tempo de volta físico | `domain/speed_dynamics.py` (`CarPhysics`, `physics_for`, `GripLapTimes`), `application/calibrate_car_physics.py` | `data/parameters/car-physics-v1.json` (`mu` e `C_L·A` estimados; demais campos `assumed`), ADR 0015 |
| Composto de largada | `application/run_grid_simulation.py` | `assumed-grid-starting-compound-v1` (MEDIUM para todos) |
| Impacto temporal do grid (**arquivado**, sem consumidor; #152) | `TOBEDEFINED/grid_start.py` (antes `domain/grid_start.py`, aplicado por `domain/race_simulation.py`) | `TOBEDEFINED/grid-start-v1.json` (antes `data/parameters/grid-start-v1.json`; `heuristic-grid-start-v1`) |
| Ligação ao grid | `application/run_grid_simulation.py` (`run_grid_simulation`; antes `run_detailed_grid_simulation`) | ritmo de reserva `ASSUMED_REFERENCE_PACE_MS_PER_KM` |
| Motor | `domain/race_simulation_2d.py` (`simulate_2d_race`); o `simulate_detailed_race` está arquivado em `TOBEDEFINED/race_simulation.py` | — |
| Física calibrada (colega, #40) | `data/parameters/model-v1.json` | `trotman-v128-2022-2023` |

## 3. Atributos de piloto

Quatro atributos, cada um sorteado com semente, de forma uniforme e
independente, numa faixa única (`ASSUMED_ATTRIBUTE_RANGES`,
`assumed-driver-attributes-v4`). Os fatores multiplicativos têm 1,0 como neutro.

| Atributo | Efeito | Faixa |
|---|---|---|
| `pace_offset_pct` | Velocidade de reta e de curva (negativo = mais rápido) | −0,60 a +0,40 |
| `tyre_management_factor` | Degradação do pneu (amortecida, ver abaixo; maior = mais desgaste) | 0,65 a 1,45 |
| `aggression` | Freada, ultrapassagem, gravidade do contato, erro de freada, aposta na chuva | 0,60 a 1,50 |
| `composure` | Velocidade de curva, erro de freada, risco de acidente na chuva | 0,85 a 1,30 |

**Arquétipo e consistência removidos (v4).** Até a v3 cada piloto sorteava
um arquétipo (`aggressive`, `balanced`, `conservative`) cujas faixas acoplavam
os atributos (o agressivo freava mais tarde, mas gastava mais pneu e errava
mais), e havia um quinto atributo, `consistency_factor`. O rótulo do arquétipo
só agia sozinho em ±1 volta no offset da parada, e a consistência só escalava
um ruído de média zero (cerca de 1 a 3 s numa corrida inteira). Ambos foram
removidos. Cada faixa da v4 é a união das três faixas da v3, então os perfis
nomeados continuam válidos. Sem o acoplamento o balanceamento muda: um piloto
pode sortear agressividade alta com boa gestão de pneu. Os números de
balanceamento abaixo (posição média e vitórias por arquétipo) foram medidos na
v3 e servem de histórico; não foram refeitos para a v4. Grids salvos antes da
v4 continuam carregando: o `archetype` e o `consistency_factor` gravados são
ignorados.

**Efeito no tempo de volta do motor 2D (issue #139).** A tabela acima descreve
o papel de cada atributo; no motor 2D, três deles também mudam o envelope físico
do carro (`physics_for`, em `domain/speed_dynamics.py`), por ganhos heurísticos
versionados em `DRIVER_PHYSICS_GAINS_VERSION` (`driver-physics-gains-v4`):

| Atributo | Atua em | Ganho | Faixa de sorteio → tempo de volta (Mônaco) |
|---|---|---|---|
| `pace_offset_pct` | velocidade de reta e de curva | 1,0 | cerca de 0,7 s/volta de ponta a ponta (Interlagos) |
| `composure` | velocidade de curva | 0,02 | cerca de 0,55 s/volta de ponta a ponta (Interlagos) |
| `aggression` | uso de aderência na freada | 0,25 | cerca de 0,6 s/volta de ponta a ponta (Interlagos) |

A v4 cortou ritmo (2,0 → 1,0) e compostura (0,04 → 0,02) pela metade: na v3
valiam 1,4 e 1,1 s por volta em Interlagos e abriam buracos de dezenas de
segundos. Os valores são de volta ideal seca; os números e medições da v3
abaixo são históricos e não foram refeitos.

**Velocidade de reta e aceleração base por piloto.** Além dos quatro
atributos, cada piloto sorteia `v_max_kmh` (334 a 342 km/h) e `a_max_ms2`
(13,7 a 14,5 m/s²), definidos sobre o carro de referência (330 km/h). O carro
da equipe (`car_pace_to_physics`) escala reta, aderência e potência pelo ritmo
da equipe; `physics_for` multiplica o `v_max_kmh` do piloto pelo mesmo fator de
reta. Um piloto com 338 km/h numa equipe a −1% chega a 341,4 km/h. Até esta
correção o `v_max_kmh` do piloto substituía a reta do carro da equipe, e o
ritmo da equipe valia só em aderência e potência, nunca na reta. O ritmo da
equipe não mexe em `a_max_ms2`, então ali o valor do piloto vale direto.

Os ganhos foram escolhidos, não medidos, para que nenhum atributo domine. Na
primeira versão (compostura 0,5 e freada 0,5) a compostura 1,30 valia −10,9% de
volta, dez vezes o ritmo, e o arquétipo conservador vencia todas as corridas
curtas.

**Ritmo independente do arquétipo (v3).** Até `assumed-driver-attributes-v2`
cada arquétipo sorteava o ritmo numa faixa própria (agressivo −0,60 a −0,20,
equilibrado −0,15 a +0,15, conservador +0,10 a +0,40): o estilo já trazia o
nível embutido. Enquanto o contato punia a agressividade isso se compensava;
com os abandonos por contato corrigidos (issue #174), o agressivo vencia 11 de
18 corridas de distância completa e o equilibrado ficava sempre por último
(posição média 7,7 de 12). Na v3 os três arquétipos sorteiam o ritmo na mesma
faixa, −0,60 a +0,40, e o arquétipo define só o estilo. A faixa é a união das
três anteriores, então os perfis nomeados continuam válidos; neles o ritmo
segue sendo o valor fixado para cada piloto. Com o ritmo fora da conta, a
compostura caiu de 0,08 para 0,04 (`driver-physics-gains-v3`): com 0,08 o
conservador vencia 14 das 18. Resultado em 18 corridas de distância completa
(Bahrein, Mônaco e Zandvoort, 4 pilotos por arquétipo, atributos sorteados):

| | agressivo | equilibrado | conservador |
|---|---|---|---|
| Posição média (de 12) | 6,9 | 6,5 | 6,1 |
| Vitórias (de 18) | 5 | 5 | 8 |
| Paradas por carro | 1,59 | 1,42 | 1,29 |

**Sem ruído de ritmo por volta.** Da issue #139 até esta versão cada carro
sorteava, uma vez por volta, um desvio de ritmo com o resíduo calibrado de
`model-v1.json` (`lap_noise_ms`, 253,7 ms), primeiro escalado pelo
`consistency_factor` e depois igual para todos (`lap_pace_noise_2d`). Ele foi
removido do motor 2D, junto com a fatia "variação" do painel: somava só 1 a
3 s numa corrida inteira, de média zero. `lap_noise_ms` continua no artefato
calibrado, mas o motor não o usa. Corridas salvas antes disso ainda trazem a
fatia `noise`; o painel a soma ao transitório.

**Pneu: sem multiplicador.** A degradação de `model-v1.json` não foi escalada.
Em distância completa o pneu já pesa 2,4% a 2,6% do tempo de volta no fim do
stint em Mônaco e no Bahrein (0,85% em Zandvoort, de severidade 0,3), com uma a
duas paradas. Multiplicar a degradação por 2,5 levou a três paradas em Mônaco e
a quase seis no Bahrein.

**Features fracas reforçadas (issue #139).** Dois efeitos existiam no motor 2D
mas quase não se faziam sentir. Ambos continuam heurísticos:

- *Gestão de pneu do piloto:* a elasticidade de `tyre_management_factor` subiu
  de 0,4 para 0,7 (ver "Gestão de pneus amortecida" abaixo). No Bahrein, com
  três carros iguais, o piloto de fator 0,65 terminou 18 a 28 s à frente do
  neutro e 26 a 50 s à frente do de fator 1,45, quase sempre por fazer uma
  parada a menos.
- *Parada nos boxes:* cada parada sorteia um desvio do tempo de serviço
  (2,5 s nominais) com `stop_sigma_ms` (1726 ms) e `stop_skew` (0,70) de
  `fuel-v1.json`, multiplicado pela execução de box da equipe, num fluxo
  próprio por piloto (`pit-stop:<piloto>`) e com piso de metade do nominal.
  Com esses valores a mediana fica em 2,5 s, a média em ~3,5 s, 10% das
  paradas passam de 6,3 s e 1% de 9,3 s. A dispersão foi medida na duração
  total do pit lane das paradas reais; aplicá-la só ao serviço e escalá-la
  pelo fator fictício da equipe é hipótese, declarada em `assumptions` como
  `pit_stop_variation_2d` (`pit-stop-variation-2d-v1`). Sem o artefato de
  combustível o serviço fica no nominal. A diferença média entre equipes
  continua pequena (fatores de 0,90 a 1,12), como na F1 real.

**Precedência de origem por campo:** `manual` (PATCH) > `preset` (perfil
nomeado) > `generated` (sorteio).

**Gestão de pneus amortecida.** A degradação usa
`1 + 0,7 × (tyre_management_factor − 1)`, ou seja, 0,755× a 1,315× em vez de
0,65× a 1,45× (`detailed-tyre-management-v2`). A v1 usava 0,4 (0,86× a 1,18×),
dimensionada para o motor por volta, em que o fator integral levava os
agressivos a 2,4 paradas contra 1,1 dos conservadores. No motor 2D, 0,4 deixava
o atributo quase sem efeito; com 1,0 o conservador passava a fazer menos de
uma parada por corrida. No 2D o fator entra pelo desgaste acumulado do carro
(`management_factor` em `usage_2d`), que é o que a estratégia de parada lê.

**Perfis nomeados.** 24 pilotos do grid de 2024 em
`configs/drivers/perfis-ficticios.json` (`fictional-driver-presets-v2`, sem
arquétipo), com alguns valores fixados e uma frase de caracterização; os campos
que o perfil não fixa mantêm o valor sorteado. Para mudar um piloto, edite o
JSON: valores fora da faixa de sorteio são rejeitados.

O `POST /catalog/grid` em modo `random` sorteia pilotos de toda a história
(desde 1950); os perfis nomeados entram num grid `manual` com os pares de 2024
ou no modo `race`, que reproduz a largada de uma corrida histórica
(`race_id`, por exemplo uma etapa de 2024). Pilotos sem perfil nomeado recebem
atributos sorteados na faixa única. A resposta do grid traz, para quem tem campo
de origem `preset`, a caracterização do perfil, e no topo o aviso de que os
perfis são fictícios; a tela "Pilotos e grid" do Arcade mostra ambos.

## 4. Disputa de posição (slides da #40)

Quando um carro alcança o da frente durante a volta:

```
proximidade = 1 − intervalo_no_inicio_da_volta / 1500 ms        (0 a 1)
P = (vantagem_ms / 1400 ms) × proximidade × aggression_atacante
    × consistency_factor_atacante^(−0,25)   (atributo removido na v4)
R = dificuldade_do_circuito × composure_defensor × 33/7
p(passar) = P / (P + R) × fator_de_ultrapassagem (amarela, relargada)
```

- `33/7` faz um carro 0,5 s mais rápido passar com 13,16% por volta em pista de
  dificuldade 0,5, a mesma chance da fórmula calibrada do colega.
- Sem vantagem de ritmo, p = 0. A dificuldade vem de `model-v1.json` por
  circuito (Mônaco 0,95; Spa 0,32).
- Quem não passa fica preso atrás, com espaçamento mínimo de 700 ms.
- **Contato:** 0,35% por disputa × média da agressividade do par × fator de
  contato. Havendo contato, sorteia-se 50/50 qual dos dois abandona.
- **Bandeira azul:** um carro com volta a menos cede sem disputa nem contato; o
  líder mantém o próprio tempo e o retardatário termina atrás dele.

## 5. Safety car, VSC e bandeiras

**Incidentes:** contato em disputa, acidente individual (0,005% por carro por
volta; ×3 na primeira volta, ×2 na relargada, ×0,25 neutralizado) e abandono
mecânico (risco calibrado do colega × confiabilidade da equipe).

| Incidente | Resposta |
|---|---|
| Batida (contato ou acidente individual) | 10% grave → vermelha; nas demais: SC 33%, VSC 17%, amarela 50% |
| Abandono mecânico | Nenhuma intervenção 65%, amarela 25%, VSC 10% |

| Estado | Duração | Efeito |
|---|---|---|
| Amarela | 1 volta | Ultrapassagem ×0,5, perda de 300 ms. É global porque o motor não tem setores |
| VSC | 1–3 voltas | Tempo de volta ×1,4, sem disputa, intervalos preservados, parada custa 70% |
| SC | 3–5 voltas | Tempo de volta ×1,6, sem disputa, pelotão comprimido ao fim de cada volta, parada custa 50% |
| Relargada | 1 volta | Ultrapassagem ×1,35, contato ×1,5 |
| Vermelha | 1 volta | Ordem congelada, troca de pneu grátis, relargada com o pelotão agrupado |

Um incidente durante uma neutralização só a substitui se pedir resposta mais
grave, ou estende a atual.

A tabela acima é o controle de prova; no motor 2D o efeito em pista é o da
§5.1, e não o fator de tempo de volta ou a perda fixa. Toque ou impacto sem
abandono **não** é incidente: não gera bandeira nem safety car.

**Instante do abandono no motor 2D** (`retirement-point-v1`,
[ADR 0017](adr/0017-abandono-no-ponto-da-ocorrencia.md)): o sorteio da volta `n`
de abandono mecânico ou batida na chuva agenda a falha na volta `n + 1`, na
fração `u / risco`. O carro para nesse ponto (adiado se estiver nos boxes), o
incidente entra na volta da corrida em andamento e o evento vai para
`retirement_log`.

A medição abaixo é anterior ao ADR 0017: no 2D, incidentes de quem não liderava
se perdiam e agora contam, então SC/VSC devem ser mais frequentes. Falta
remedir.

**Frequência medida** (`scripts/race_control_frequency.py`, 3 sementes × 200
corridas de 58 voltas): 0,60–0,70 SC+VSC e 0,09–0,10 vermelha por corrida.
Referência real de 2024: ~0,6 SC/VSC e vermelha em 3 de 18 corridas. A vermelha
fica abaixo de 1 a cada 6 porque o grupo manteve o teto de 10% das batidas.

**Simplificações:** fora do 2D a amarela não é por setor; não há bandeira
laranja.

### 5.1 Neutralizações no motor 2D

Valores `assumed`; o controle de prova decide *se* e *quando*, estes módulos
decidem como os carros se comportam.

**Zona amarela** (`yellow-zone-assumed-v1`): trecho de 250 m antes a 100 m
depois do incidente. Dentro dela o carro anda a 70% do ritmo normal, chega já
reduzido (frenagem de 15 m/s²), não anda mais que quem está a menos de 12 m e
não comete erro de pilotagem. Fora da zona a corrida segue normal.

**VSC:** sem vácuo e sem erro de pilotagem. A menos de 12 m do carro da frente,
em qualquer faixa, o de trás anda no máximo a 97% da velocidade dele. Trocas de
ordem por parada nos boxes continuam possíveis.

**Safety car** (`safety-car-assumed-v4`): é um carro em pista, que não entra na
classificação.

| Item | Valor |
|---|---|
| Fator de tempo de volta: busca do líder / liderando / quem alcança a fila | 4,00 / 2,00 / 1,40 |
| Distância para passar a guiar o líder | 200 m, só se o líder conseguir frear atrás (15 m/s²) |
| Intervalo na fila | 0,5 s (mínimo 8 m); fila formada com 45 m |
| Desdobramento de retardatários | autorizado com a fila formada, a 1,25 × o ritmo de busca |

O ritmo do safety car acompanha as condições da pista (pneu e água do líder),
então na chuva forte ele fica mais lento. A janela sorteada (3–5 voltas) é o
mínimo anunciado: formar a fila, desdobrar e voltar aos boxes podem alongar o
período.

Ao voltar aos boxes, o safety car usa a mesma faixa dos pilotos que vão parar.
Nos últimos 400 m antes da entrada (`approach_distance_m`), ele encosta no
lado dos boxes, na mesma fração da largura útil (`pit_side_lateral_m`), e na
saída segue desse lado por 120 m (`exit_merge_distance_m`) antes de voltar ao
eixo. A velocidade lateral segue a regra dos carros. A série `safety_car_2d`
ganhou um quarto campo, o lateral em metros, e o frontend desenha por ele. Antes,
o safety car ficava no eixo e saltava para o caminho dos boxes. A faixa só
afeta o desenho, porque o safety car não entra na exclusão de corpos. Corridas
salvas sem esse campo continuam sendo desenhadas no eixo.

**Bandeira vermelha** (`red-flag-assumed-v4`): os carros vêm devagar
(fator 1,60) e param em fila no pit lane; suspensão de 60 s com troca de pneus
livre; retardatários dão uma volta e recuperam no máximo uma; saem na mesma
ordem para uma volta de formação atrás do safety car; param no grid e fazem
largada parada. Nada é teleportado. A suspensão real costuma ser bem maior.

**Quebra sob SC/VSC** (`neutralized-mechanical-assumed-v1`): só 25% das quebras
sorteadas em ritmo pleno se confirmam enquanto o pelotão está neutralizado.

### 5.2 Incidentes ajustáveis na configuração da corrida

- **Chances:** multiplicadores de 0 a 10 (1 mantém o risco do motor) para
  batida entre carros, rodada na chuva e quebra mecânica.
- **Escala de quebra** (`assumed-mechanical-scale-v1`): o risco calibrado no
  histórico é multiplicado por 0,5, porque o período usado tem mais abandonos
  que a F1 atual. Cerca de uma quebra por corrida com 20 carros.
- **Pós-acidente:** percentuais de vermelha, SC, VSC e amarela, somando 100.
- **Pós-quebra:** os mesmos, mais "sem bandeira", somando 100.

As escolhas do usuário entram na versão dos parâmetros
(`+user-crash-response`, `+user-mechanical-response`) e não são calibração.

## 6. Paradas

No 2D, o [ADR 0014](adr/0014-consumo-e-desgaste-por-movimento.md) integra
combustível e desgaste por movimento. A estratégia recebe o desgaste
equivalente acumulado, separado da idade real. Não há segunda queima nem
desgaste adicional ao fechar a volta. Os fatores de consumo SC/VSC da tabela
abaixo continuam exclusivos do motor por volta; no 2D o esforço menor produz
a economia. Fórmulas e limites em [consumo-desgaste-dinamicos.md](consumo-desgaste-dinamicos.md).

A primeira troca obrigatória no 2D usa um orçamento de desgaste, com preferência
individual semeada de ±2 voltas equivalentes (`spatial-pit-planning-v3`). Assim,
o grid não precisa inteiro aguardar o último prazo comum para usar o segundo
composto. O prazo de segurança permanece, e decisões coincidentes continuam
possíveis. O motor por volta conserva sua política anterior.

Na v2 (`compound_choice="cost"`), o composto da parada no 2D é o de menor
custo no horizonte da decisão, e não mais o primeiro cuja vida típica cobre o
restante. O custo soma ritmo e degradação do jogo novo e, por volta além da
vida típica, `pit_loss_ms / vida`: cada volta a
mais consome uma fração de uma parada futura. O degrau antigo mudava a conta
de todos na mesma volta: com 22 voltas pela frente o MEDIUM passava a cobrir o
resto, o ganho de parar saltava uns 6 s e pilotos com HARD de idades
diferentes entravam juntos nos boxes (em Interlagos, quatro na volta 49). Com
o custo, o ganho cresce aos poucos e cada carro para quando o próprio pneu
fica caro. Em Interlagos, para um carro de ritmo de desgaste 1, o MEDIUM passa
a ser escolhido com até 28 voltas pela frente e o SOFT com até 16; no ritmo do
próprio carro (v3), o limite do MEDIUM vai de 20 voltas, para quem gasta mais
pneu, a 37, para quem poupa. Ainda há um pico do ganho quando o restante
é igual à vida típica do composto escolhido; pilotos que só cruzam a margem
nesse pico ainda podem parar juntos.

Na v3, a estratégia do 2D recebe gestão de pneus 1,0 e `tyre_wear_rate` igual
à gestão do piloto. O desgaste equivalente que ela lê já vem multiplicado pela
gestão (ADR 0014), e a v2 a aplicava de novo na degradação: um piloto agressivo
decidia como se o pneu gastasse até 1,3 vez mais do que gastava na pista e
fazia a primeira parada por volta da volta 12 em Interlagos, com cerca de
metade da vida do MEDIUM; quem poupa pneu fazia o contrário e esticava o stint
além da vida. Agora a gestão entra só no ritmo com que o desgaste avança nas
voltas que a estratégia projeta, do jogo atual e do novo, e na conta das
voltas além da vida típica. Cada carro para com o pneu perto da vida típica no
próprio ritmo: em Interlagos, o MEDIUM sai com 18 a 21 voltas de desgaste, na
volta 17 para quem gasta 1,3, na 19 para o neutro e na 26 para quem gasta 0,8.

No motor 2D, o [ADR 0012](adr/0012-percurso-espacial-de-pit-lane.md) substitui
a perda diluída por um percurso físico hipotético dos boxes. O carro entra
na próxima passagem pela entrada, percorre a polilinha a até 80 km/h, para
2,5 s no ponto de serviço e aguarda folga para retornar. Limite, serviço e
folga são injetáveis em `PitLaneParameters` e declarados como `assumed` no
resultado. A extensão em metros vem da escala do mock, não de uma medição
oficial da pit lane. `pit_loss_ms` só orienta a estratégia nesse modo: o
relógio cobra o deslocamento e o serviço, sem somar outra perda nem aplicar
desconto artificial de SC/VSC. Com combustível e `refuelling_allowed`, a
estratégia 2D também recebe a massa e a queima nominal por volta. No ponto de
serviço, pneus e combustível são tratados simultaneamente: a duração é o
máximo entre o serviço de pneus e a massa solicitada dividida pela vazão
assumida, limitada à capacidade disponível na chegada. Há marcha lenta durante
o serviço. A trajetória registra a variação de massa e o evento informa massa
inicial, massa adicionada e instante de conclusão. Uma troca gratuita sob
bandeira vermelha não abastece. Sem o modelo de pneus e parâmetros de boxes,
não há paradas no 2D.

### 6.1 Afastamento dos boxes da linha de centro (`spatial-pit-lane-v2`)

A fixture de pit lane (mock de 2025) põe o traçado dos boxes sobre a linha de
centro da pista. Na v2, os pontos internos dos boxes são afastados do eixo para
um lado (`PitLaneParameters.lateral_side`, +1 esquerda e -1 direita, no sentido
da volta). A distância do afastamento é a meia-largura da pista
(`track_space_2d.width_m / 2`, 12 m por padrão) mais `lateral_clearance_m` (6 m).
Entrada e saída ficam sobre a pista, nas mesmas projeções da v1, então a ligação
com a pista não muda. O afastamento é aplicado em `build_pit_lane` e declarado
como `assumed` no resultado (`pit_lane_2d` e `assumptions`).

- **Valores escolhidos, não medidos:** a folga de 6 m e o lado de referência
  são ponto de partida. Não há medição dos boxes reais.
- **Ligação com a pista:** a entrada e a saída continuam no eixo, então o trecho
  entre a pista e o primeiro ponto afastado é uma reta diagonal no motor. O
  frontend desenha a curva de ligação por cima dessa geometria.
- **Corridas salvas:** o `pit_lane_2d` é gravado no arquivo. Corridas salvas
  antes da v2 mantêm o traçado sobre a linha de centro e não são recalculadas.
- **Apresentação:** a tela da corrida desenha o traçado dos boxes exatamente como
  o motor o exporta, sem ajuste visual. A faixa da pista tem largura física com
  piso de 14 px.
- **Limitação conhecida:** em algumas pistas o traçado dos boxes fica sobre outro
  trecho da pista ou cruza o asfalto (Mônaco é o caso mais visível). A causa está
  na geometria de origem (fixture mock) e no afastamento pela tangente local, que
  não resolve retas próximas. Corrigir exige geometria real por pista ou um
  método que escolha o lado livre da pista. Fica para depois.
- **Escala:** o deslocamento usa a mesma escala da pista (`perimeter/lap_length`),
  então os metros que o motor cobra na pit lane mudam um pouco, junto com o tempo
  de percurso dos boxes.

### 6.2 Aproximação da entrada dos boxes (`spatial-pit-lane-v3`)

Na v2, o carro só buscava o lado dos boxes nos últimos 60 m antes da entrada e
parava em `0.75 * usable_m`. A cerca de 200 km/h, 60 m equivalem a menos de 1 s,
então o carro trocava de faixa no último instante. A v3 declara dois parâmetros
em `PitLaneParameters`:

- `approach_distance_m = 400`: distância antes da entrada em que o carro passa a
  buscar o lado dos boxes. A velocidade lateral vem de
  `speed-proportional-lane-change-assumed-v2` (§6.3).
- `approach_lateral_fraction = 1.0`: o carro encosta na borda útil do lado dos
  boxes (`usable_m`), em vez de parar em 75% dela.

- `exit_merge_distance_m = 120`: depois de sair dos boxes, o carro segue colado
  do lado dos boxes por esse trecho, sem disputar posição, e só então volta a
  escolher a faixa. É o espelho da aproximação; na v2 ele ia direto ao centro.

Os três valores são escolhidos, não medidos (`assumed`). Todos aparecem em
`assumptions`, e `pit_lane_2d` exporta `approach_lateral_fraction` para o
frontend ancorar o caminho do carro nos boxes nesse lateral. Corridas salvas
antes da v3 não trazem o campo, e o frontend usa 0.75 para elas.

- **Reprodutibilidade:** a v3 muda a trajetória da aproximação e da saída dos
  boxes. Como ultrapassagens e contatos emergem da proximidade espacial, essa
  mudança altera a ordem dos sorteios seguintes: com a mesma semente, uma
  corrida nova não reproduz, ponto a ponto, uma rodada feita antes da v3. A
  reexecução de um torneio salvo antes da v3 (que reenvia o `setup`) também
  deixa de reproduzir a corrida gravada. As corridas salvas em si não mudam: o
  `pit_lane_2d` e a trajetória ficam no arquivo e são reabertos como estavam.
- **Trecho colado na saída:** durante os 120 m de `exit_merge_distance_m` o
  carro não consulta a decisão de faixa, então não desvia de um carro mais
  lento à frente na mesma faixa. É uma simplificação assumida do retorno.

### 6.3 Movimento lateral, largada e ritmo nos boxes (motor 2D)

Valores escolhidos, não medidos (`assumed`), declarados em `assumptions`
(`motor-2d-v9`). Mudam a reprodução por semente.

- **Velocidade lateral** (`speed-proportional-lane-change-assumed-v2`):
  10% da velocidade do carro, entre 0,5 e 6 m/s. Fora de uma
  ultrapassagem, a volta à linha é limitada a 1,5 m/s. O lado do ataque é
  escolhido no início da manobra e mantido até o fim.
- **Largada** (`driver-lines-assumed-v1`): cada carro segue reto na faixa do
  grid até um ponto entre 150 e 350 m depois da linha, próprio do piloto.
- **Linha do piloto:** em pista livre, o alvo lateral oscila em torno do centro
  com amplitude de 35% de `usable_m` e comprimento de onda entre 600 e 1300 m.
  Fase e comprimento vêm do identificador do piloto, sem consumir sorteios. Sob
  neutralização o pelotão volta ao centro.
- **Fila nos boxes:** o carro barrado após avançar parte do passo registra a
  velocidade média do passo, e não zero.

### 6.4 Largada, disputa e erros no motor 2D

Valores escolhidos, não medidos (`assumed`). Mudam a reprodução por semente.

**Largada** (`opening-pack-assumed-v1`): nos primeiros 1500 m a velocidade
lateral é limitada a 2 m/s e quem segue antecipa a frenagem a 10 m/s².

**Disputa** (`racecraft-assumed-v2`):

- Fora da abertura, a antecipação de frenagem atrás de outro carro usa
  25 m/s², com folga de 1 m. Um valor menor fazia o seguidor perder tempo em
  toda curva e o líder escapava sozinho.
- **Vácuo** (resume também a asa móvel): +5% nas retas, com um carro até 60 m à
  frente e a menos de 4 m de lado. Não vale sob SC, VSC ou vermelha.
- Um carro contido por outro nunca fica mais lento que quem o bloqueia.
- **Tentativa de ultrapassagem**
  (`passing-opportunity-revalidation-assumed-v2`): começa com 10 m livres na
  faixa de ataque; é abandonada com o alvo a mais de 60 m, ou longe dele e
  abaixo de 99% da sua velocidade.

**Erro de pilotagem** (`driver-error-assumed-v2`): é o que permite colisões,
já que sem erro todo piloto para a tempo.

- Avaliado numa freada disputada: folga de até 12 m, até 4 m de lado e teto
  120 m adiante abaixo de 75% do atual; nova avaliação só 400 m depois.
- Chance = 1% (v1: 2,5%) × (agressividade / compostura)² × risco (água × slider de
  batida).
- Quem erra fica 3 + 12·u² m/s acima do carro da frente por até 2,5 s. Toque,
  impacto ou abandono saem do detector de contato.
- Não há erro nos primeiros 500 m, na zona amarela, sob SC, VSC ou vermelha.

**Ritmo nos boxes:** cada piloto tem um `pit_pace` em [0, 1], sorteado pela
semente da corrida em um fluxo próprio (`pit-lane-pace:<piloto>`), que dá a
velocidade de cruzeiro entre ~66 e ~76 km/h na entrada. Não usa `hash()` do
Python: a mesma semente reproduz a corrida depois de reiniciar o backend.

### 6.5 Reação ao clima (`heuristic-weather-reaction-v4`)

A troca por clima acontece quando o pneu atual deixa de ser o melhor para a
água e a perda com ele, em `min(8, voltas restantes)` voltas, supera a perda de
box (× fator do SC/VSC × viés do piloto). Se todos fizessem essa conta com a
mesma água, trocariam juntos: com a água subindo ~9% por volta (chuva fraca em
COTA), oito carros pararam com 62%. Por isso cada piloto reage num ponto
diferente, ancorado na agressividade. Seja `posição` onde a agressividade cai
na faixa de sorteio (0 em 0,60, 1 em 1,50; valores editados fora dela ficam
nas pontas):

- **Hesitação**, em fração de água: `0,20 × posição + 0,08 × u`, com `u`
  uniforme em `[0; 1)`. O piloto enxerga a água deslocada por ela (para menos
  quando a pista molha, para mais quando seca) para escolher a classe de pneu
  **e** para calcular a perda que paga a parada. O máximo, 0,28, ainda deixa o
  mais agressivo trocar com a pista saturada.
- **Atraso de reação**, em voltas, contado depois que a troca passa a
  compensar: `floor(3 × posição + u)`. O mais cauteloso nunca espera, o mais
  agressivo espera 3 voltas e os do meio caem entre as duas voltas inteiras
  mais próximas.
- **Sem parada dupla:** numa parada adiável (troca por clima ou oportunidade
  sob SC/VSC, §6.6), se o companheiro de equipe já foi chamado e ainda não
  saiu do pit lane, o carro espera e a estratégia decide de novo na volta
  seguinte. Paradas por pneu gasto ou regra obrigatória não esperam.

Histórico: a v1 usava o arquétipo; a v2 sorteava a hesitação com ruído de
0,30 e a agressividade movendo só ±0,05 (os mais agressivos às vezes trocavam
primeiro); a v3 ancorou a hesitação na agressividade, mas ela só valia para a
classe de pneu e o custo, na água real, ainda juntava o pelotão.

Medido com 20 carros:

| Cenário | Antes da hesitação | v4 |
|---|---|---|
| Interlagos, chuva forte desde a volta 2 (3–6 sementes): máximo no pit lane ao mesmo tempo | 9,0 | 4,7 |
| COTA, 40 voltas, chuva fraca desde a volta 3 (4 sementes): trocas por volta, no máximo | — (8 na corrida real) | 5 |
| COTA: voltas em que as trocas se espalham | — (6 na corrida real) | 7 a 9 |
| COTA: correlação de postos entre agressividade e volta da troca | ~0 | 0,73 a 0,96 |

Troca grátis (bandeira vermelha) não espera nem hesita. As demais regras de
parada continuam valendo durante a espera.

### 6.6 Regras de decisão da parada

`HeuristicPitStrategy` decide no início de cada volta:

1. **Regra econômica:** para se o custo de continuar no jogo atual até o fim
   superar o custo de um jogo novo + perda de boxes (× fator do SC/VSC) +
   margem de 1,5 s.
2. **Oportunista:** sob SC ou VSC, para se restar menos que uma fração da
   vida típica do pneu. A fração é sorteada por piloto, uniforme em
   `[0; 0,50]` (média 0,25, o valor único de antes), uma vez por corrida
   (`heuristic-sc-opportunism-v1`, declarada em `assumptions`). Com 0,25 para
   todos, um VSC com pneus de idades parecidas levava os 20 carros ao box na
   mesma volta (COTA, volta 51). A parada é adiável: a regra de não parar os
   dois carros da equipe juntos (§6.5) vale aqui. Nas idades daquela corrida,
   a estimativa é de ~15 dos 20 parando, divididos em duas voltas pela regra
   da equipe; com pneus muito além da vida típica, quase todos ainda param.
3. **Sem parada nas últimas 3 voltas**, salvo pneu muito além da vida típica.
4. **Dois compostos** em pista seca: força a parada antes da janela final.
5. **Variação por piloto** de ±2 voltas, sorteada fora da estratégia.

Composto inicial: MEDIUM para todos (hipótese). Próximo composto: no motor por
volta, o mais macio cuja vida típica cobre o restante da corrida; no 2D, o de
menor custo no horizonte, com as voltas além da vida típica cobradas como
fração de parada (seção 6).

### Com reabastecimento ligado (combustível por massa)

As regras detalhadas a seguir descrevem o planejador por volta. No 2D, a
estratégia usa a queima nominal como estimativa, embora o consumo real seja
contínuo e limitado pela vazão de 2025 (ADR 0014). A carga inicial permanece
a do cenário, sem planejamento por piloto; os traços de combustível usam o
padrão neutro e estratégias explícitas não recebem uma parada de segurança.
A estimativa pode falhar e resultar em pane seca; não é uma previsão calibrada.

Quando a corrida usa o modelo de massa (`fuel-v1.json`) com
`refuelling_allowed`, toda parada troca pneus **e** reabastece, e a mesma
`HeuristicPitStrategy` decide as duas coisas juntas. A cada volta o piloto
conhece a massa a bordo, a queima da volta, quanto cada kg custa e a perda
média da sua parada:

1. **Tanque cobre o fim:** valem só as regras de pneus acima; uma parada, se
   houver, não abastece.
2. **Limite físico:** se não chegaria à próxima entrada dos boxes com a sua
   folga, para agora. A posição da entrada vem da geometria (89–99,6% da
   volta), e a volta de entrada só queima até ela.
3. **Regra econômica:** compara parar agora com parar na última volta
   possível. Cada cenário soma, até o fim, o desgaste do pneu atual, o peso do
   combustível, a parada (perda do carro × fator do SC/VSC, mais o tempo de
   abastecer além da troca de pneus) e um plano do resto da corrida. Para se
   agora for mais barato pela margem de 1,5 s. Sob SC/VSC a parada fica mais
   barata e tende a ser antecipada, sem regra separada.
4. **Plano do resto (`_plan_rest`):** escolhe entre o mínimo de stints que o
   tanque permite e até duas paradas a mais, com stints quase iguais; daí
   saem o composto e quanto abastecer. A carga de largada é a do primeiro
   stint desse mesmo plano.
5. **Rede de segurança do motor:** estratégias que não olham o combustível
   são chamadas aos boxes antes de não alcançarem a entrada; enchem para
   terminar e repetem o composto.

Preferências por piloto (`FuelStrategyTraits`), sorteadas no fluxo
`strategy:fuel:<piloto>` a partir de `aggression`, com z₁, z₂, z₃ normais
padrão (`heuristic-fuel-traits-v1`):

| Preferência | Fórmula | Faixa | Efeito |
|---|---|---|---|
| `margin_laps` | 0,5 − 0,5 × (agressividade − 1) + 0,2 × z₁ | 0,2 a 1,5 volta | Folga ao chegar aos boxes; maior = para antes |
| `stop_cost_bias` | 1 − 0,5 × (agressividade − 1) + 0,15 × z₂ | 0,5 a 1,5 | Peso das paradas futuras; menor = carro leve e mais paradas |
| `stint_shift` | −0,2 × (agressividade − 1) + 0,12 × z₃ | −30% a +30% | Encurta (undercut) ou alonga (overcut) o próximo stint |

Parâmetros do combustível (`fuel-v1.json`):

| Parâmetro | Valor | Origem |
|---|---|---|
| Fração do tempo de volta por km de combustível | 1,271 × 10⁻⁴ (≈ 33 ms/kg numa volta de 90 s) | calibrado (Trotman 2022–2023) |
| Carga máxima | 110 kg | regulamento 2022–2025 |
| Consumo em bandeira verde | 0,3443 kg/km (105 kg em 305 km) | assumido |
| Reserva na bandeirada | 1,0 kg (amostra de 1 L da FIA) | assumido |
| Queima relativa sob VSC / SC / vermelha | 0,6 / 0,5 / 0,5 | assumido |
| Vazão do reabastecimento | 9 kg/s (~12 L/s) | assumido |
| Troca de pneus parada | 2,5 s (já contida na perda medida) | assumido |
| Lift-and-coast (só com reabastecimento desligado) | até 8% da queima, 1,5 s por kg economizado | assumido |
| Tempo de parada por equipe | perda do circuito + deslocamento × 0,754; variação σ 1,73 s, assimetria 0,697 | calibrado (paradas Trotman 2023–2024) |

### Pista molhada: pneus de chuva (#120)

Código em `domain/wet_tyres.py` (`ASSUMED_WET_TYRES`,
`assumed-wet-tyres-v1`); decisão em `HeuristicPitStrategy._weather_switch`.

- **Aderência por composto.** Cada classe de pneu tem uma curva de aderência
  contra a água (slick 1,00 → 0,40; intermediário 0,93 → 0,58 com pico 0,81 na
  água 0,3; chuva 0,86 → 0,69). O carro paga a aderência da pista (ADR 0015)
  vezes a do seu pneu dividida pela do melhor composto para aquela água: com o
  pneu certo, nada a mais; slick em pista saturada tem 58% da aderência do
  pneu de chuva. Cruzamentos que emergem: slick → intermediário com água
  ~0,07; intermediário → chuva com ~0,4.
- **Decisão.** A cada volta o muro vê a água prevista para a volta que começa
  (radar). Se o pneu montado não é o melhor, a perda por volta
  (`volta de referência × (aderência relativa ** -0,6 − 1)`) vezes 8 voltas
  (ou o que resta) é comparada com a perda de boxes, barateada por SC/VSC e
  multiplicada pelo **viés do piloto** (`draw_weather_switch_bias`: 1 +
  0,6 × (agressividade − 1) + 0,2 × ruído, entre 0,5 e 2,0; o agressivo aposta
  mais tempo no pneu atual). Troca gratuita sob vermelha sempre vai para o
  pneu certo. Paradas por desgaste ou combustível com pista molhada montam o
  pneu de chuva indicado; com pneu de chuva montado não há parada por
  desgaste.
- **Regra de dois compostos** suspensa para todo o pelotão quando qualquer
  carro usou intermediário ou chuva. Uma troca solicitada só conta após o
  serviço nos boxes; uma troca gratuita conta quando realizada.
- **Largada.** MEDIUM no seco; se a água prevista ao fim da volta 1 pede pneu
  de chuva, todos largam com ele.
- **Desgaste.** Intermediário (20 ms/volta, vida 30) e chuva (15 ms/volta, vida
  35) são hipóteses no código (`ASSUMED_WET_COMPOUNDS`), fora do artefato
  calibrado da #40. Abaixo de água 0,1 superaquecem: desgaste até 4× (inter) e
  7× (chuva) com a pista seca.
- **Risco.** Acidente individual × (1 + 2 × água ÷ compostura) × (1 + 8 ×
  (1 − aderência relativa)); contato em disputa × (1 + água). A compostura do
  piloto serve como habilidade na chuva. Com 20 carros e 8 sementes em Mônaco,
  40 voltas: 1,6 abandonos por corrida no seco, 1,8 com chuva forte (voltas
  8-18) e 2,1 com garoa longa; paradas por carro sobem de 0,9 para 1,9.
- **No 2D** valem a mesma aderência, o mesmo desgaste e a mesma decisão. O
  contato espacial depende da água desde 2026-11-23: a chance de um impacto
  real virar abandono é multiplicada por (1 + água); toque leve continua sem
  consequência. A batida sozinho na chuva usa a base 0,00025 por volta
  (`assumed-weather-crash-v4`): com a pista saturada dá ~0,75 abandono por 1000
  voltas de carro. É uma escolha para reduzir abandonos, abaixo do acréscimo
  de ~1,35 das corridas molhadas de 2004–2024 no Trotman
  (`scripts/analyze_wet_incidents.py`) que a v3 (0,00045) reproduzia.
- **Temperatura dos pneus (2D, para avaliação):** janela de temperatura do
  asfalto por slick e aquecimento do jogo novo após a parada
  (`domain/tyre_temperature.py`, `assumed-tyre-temperature-v1`; valores e
  medições em `docs/modelagem-clima.md`). Hipóteses sem proveniência; a
  análise de 2024 (`docs/analise-pneus-2024.md`) não recomendava uma
  penalidade universal de aquecimento, então o efeito sai em campo próprio
  (`tyre_temperature_ms`) e pode ser desligado (`tyre_temperature=None`).

## 7. Volta de referência por circuito

`data/parameters/reference-laps-v1.json`: por corrida, a mediana das voltas
mais rápidas de cada piloto; por circuito, a mediana entre as corridas de 2022
a 2024. Exemplos: Mônaco 77,2 s; Spa 110,5 s; Monza 85,9 s. É histórico, não
heurístico, mas só fixa a escala de tempo da pista: não descreve pilotos.

Ordem de uso: tabela → comprimento da pista × 17.000 ms/km (reserva) → 90 s
(sem pista). A origem usada aparece em `assumptions`.

### 7.1 Voltas padrão da interface

O catálogo usa o máximo de voltas completadas na corrida mais recente do
circuito (`latest_observed_race`). Sem observação disponível, a regra
`assumed-distance-rule-v1` escolhe o menor inteiro de voltas cuja distância
excede 305 km, ou 260 km para o circuito Trotman `circuit:6` (Mônaco). Essa
origem é exposta como `assumed_distance_rule`; não é um valor calibrado.

Uma corrida recente encurtada por bandeira vermelha continua sendo a observação
escolhida. No fallback, o comprimento aproximado da geometria FastF1 também
pode deslocar o resultado em uma ou duas voltas.

### 7.2 Impacto da posição de largada (#108)

> **Arquivado em 2026-11-12 (#152).** `grid_start.py`, o adaptador
> `grid_start_parameters_json.py` e `grid-start-v1.json` estão em
> [`TOBEDEFINED/`](../TOBEDEFINED/README.md), sem consumidor desde a remoção do
> motor por volta; o 2D larga em filas de dois por física. O texto abaixo
> descreve o comportamento do motor por volta.

O coeficiente `grid_penalty_ms_per_position = 782,4 ms` continua sendo o valor
**calibrado** de `model-v1.json`. O motor detalhado multiplica esse coeficiente
uma única vez pelo fator **heurístico** 0,10 de `grid-start-v1.json`: o efeito
usado é 78,24 ms por posição (P20 começa 1.486,56 ms atrás da pole). A resposta
publica os três valores em `assumptions`; fator 1,0 reproduz os tempos e os
sorteios anteriores. O motor 2D não recebe a penalidade temporal: mantém o
grid escalonado (cada posição 10 m atrás da anterior, lados alternados), como
no grid real da F1. Filas lado a lado foram testadas e descartadas: geravam
contato artificial na largada (34 abandonos em 15 corridas de 2 voltas, contra
0 no escalonado).

Análise reproduzível:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python \
  scripts/analyze_grid_start_sensitivity.py --races-per-track 40
```

Protocolo `grid-start-sensitivity-v1`: mesmas sementes (`1082026` em diante)
para cada fator; Spa (44 voltas), Interlagos (71) e Mônaco (78); três grids
sintéticos fixos de 20 carros (ritmo na ordem, top 5 misturado e P8 mais rápido).
São 360 corridas por fator. A média de P8 usa as 120 corridas do terceiro grid,
em que ele é exatamente 500 ms/volta mais rápido que a pole. “Ganha/igual/perde”
compara posição de largada e posição final para os 7.200 carros, inclusive
abandonos. É sensibilidade de uma hipótese, não calibração histórica.

| Fator | ms/posição | Vitória da pole | P8 médio final | Ganha | Igual | Perde |
|---:|---:|---:|---:|---:|---:|---:|
| 1,000 | 782,40 | 73,89% | 7,74 | 56,61% | 30,85% | 12,54% |
| 0,750 | 586,80 | 71,11% | 7,31 | 57,15% | 29,38% | 13,47% |
| 0,500 | 391,20 | 66,94% | 7,30 | 55,33% | 25,08% | 19,58% |
| 0,350 | 273,84 | 67,22% | 6,93 | 53,24% | 20,96% | 25,81% |
| 0,250 | 195,60 | 59,44% | 6,45 | 52,24% | 18,33% | 29,43% |
| 0,150 | 117,36 | 55,56% | 7,27 | 51,74% | 14,97% | 33,29% |
| **0,100** | **78,24** | **50,83%** | **5,86** | **50,54%** | **14,64%** | **34,82%** |
| 0,075 | 58,68 | 53,33% | 5,81 | 50,72% | 13,72% | 35,56% |
| 0,050 | 39,12 | 51,39% | 6,28 | 50,82% | 12,79% | 36,39% |
| 0,025 | 19,56 | 46,67% | 5,86 | 50,68% | 12,42% | 36,90% |
| 0,015 | 11,74 | 43,33% | 5,96 | 51,00% | 11,46% | 37,54% |
| 0,000 | 0,00 | 46,39% | 5,33 | 50,13% | 11,60% | 38,28% |

O alvo hipotético inicial era a pole vencer 40–45%. A tabela mostra que ele só
é atingido praticamente zerando a penalidade: com 360 corridas por fator, o erro
padrão é de cerca de 2,6 p.p., e os fatores de 0 a 0,10 ficam no mesmo patamar
(43–53%). O fator 0,10 foi escolhido pelo usuário em 2026-10-30 por manter um
efeito de largada perceptível (P20 a ~1,5 s) e já tirar a pole de 74% para ~51%;
a vantagem restante vem do modelo de ultrapassagem, tratado na issue #110. A
não monotonicidade é esperada: mudanças de ordem alteram disputas, contatos e
neutralizações apesar das sementes pareadas. O resultado caracteriza este
protocolo sintético e não transforma o fator em coeficiente calibrado.

## 8. Como reajustar

| Quero mudar... | Onde |
|---|---|
| Um piloto específico | `configs/drivers/perfis-ficticios.json` |
| As faixas de sorteio dos atributos | `ASSUMED_ATTRIBUTE_RANGES` em `domain/driver_attributes.py` |
| O efeito da chuva no tempo de volta | `ASSUMED_WEATHER_EFFECT.wet_penalty_pct_max` em `domain/weather.py` |
| Quanto pesa a gestão de pneus | `DETAILED_TYRE_MANAGEMENT.elasticity` em `domain/attribute_effects.py` |
| Dificuldade de ultrapassar | `resistance_scale` em `domain/disputes.py`, ou a dificuldade por circuito no `model-v1.json` |
| Frequência de SC/VSC/vermelha | `RaceControlParameters` em `domain/race_control.py`; depois meça com `scripts/race_control_frequency.py` |
| Quando os carros param | `HeuristicPitParameters` em `domain/strategy.py` |
| Se os carros podem reabastecer | `scenario.refuelling_allowed` no `fuel-v1.json` (ou `--no-refuelling` em `scripts/calibrate_fuel.py`) |
| Consumo, reserva, vazão e troca de pneus | bloco `assumed` do `fuel-v1.json` (padrões em `FuelModelParameters`, `domain/fuel.py`) |
| Como os pilotos tratam o combustível | `FuelTraitHeuristics` em `domain/strategy.py` |
| O efeito do combustível no tempo de volta | `scripts/calibrate_fuel.py --database ... --seasons 2022 2023 --validate-seasons 2024 2025` |
| Tempos de volta das pistas | `scripts/build_reference_laps.py --database ... --seasons ...` |
| Impacto temporal da posição de largada (arquivado) | `grid_start_penalty_factor` em `TOBEDEFINED/grid-start-v1.json`; depois rode `scripts/analyze_grid_start_sensitivity.py` |

Ao mudar um valor: incremente o `parameter_version`, atualize o `rationale` e
esta página, e rode a suíte. Testes que dependem de valores exatos usam os
próprios parâmetros, não números fixos.

## 9. Limitações conhecidas

- **A pole ainda vence muito.** Depois da atenuação da #108 (fator 0,10), venceu
  ~51% da amostra sintética (§7.2); mesmo sem penalidade venceria ~46%. A causa
  restante é a ultrapassagem (bloqueio, disputas, `resistance_scale`), a revisar
  na issue #110. Nada disso é calibração histórica.
- Fora do 2D, a ultrapassagem é decidida por volta, não em um ponto da pista.
- **Líder ainda se destaca no 2D** (medição de 2026-12-03, Interlagos seco,
  carros idênticos, sem controle de prova): intervalo médio entre P1 e P2 de
  0,2 s na volta 1, 0,9 s na volta 5 e 4,4 s na volta 10. Com atributos
  diferentes, ar livre e ritmo próprio ampliam a vantagem.
- **Sem linha de corrida:** a agressividade não muda o traçado das curvas.
- **Reabastecimento não é o regulamento atual.** Fica ligado por padrão como
  regra do cenário (ADR 0009): corridas de distância real têm 2–3 paradas
  combinadas, como em 2009. `refuelling_allowed = false` volta à regra 2010+
  (lift-and-coast e pane seca).
- **Estratégia de reabastecimento sem validação histórica.** O Trotman só
  registra paradas a partir de 2011; a era 1994–2009 não foi confrontada.
- **Consumo igual por km em todos os traçados.** O consumo real depende do
  tempo em aceleração plena (Monza gasta mais por km que Mônaco); aqui só a
  extensão da volta muda a queima.
- **Mônaco para pouco.** A perda de boxes calibrada (41,9 s) está
  contaminada por corridas atípicas, então a estratégia prefere uma parada.
- **Deslocamento por equipe fraco em 2025.** Previu as paradas de 2025 pior
  que tratar todas as equipes iguais (131 contra 118 ms).
- Contato não tem culpado nem dano parcial; o carro abandona ou segue.
- **Limitações conhecidas do motor 2D** (registradas em 2026-11-12, sem decisão
  tomada): não reabastece nem faz lift-and-coast, e todos largam com a mesma
  carga de combustível; a assumption de gestão de pneus não é declarada em
  `assumptions`; abandono sem disputa vira `mechanical`; em `speed_breakdown`
  a troca de pneu aparece defasada uma volta em relação à parada.
- **Clima só no tempo de volta.** Água e borracha viram um fator de
  aderência (`domain/track_condition.py`, ADR 0015) que o motor físico
  converte em tempo pela geometria: pista saturada custa ~27% em Mônaco e
  ~19% em Monza com o pneu certo. Pneus de chuva, troca por clima e risco na
  chuva estão na seção 6 (#120). A temperatura do asfalto evolui, acelera a
  secagem e, no 2D, define a janela de temperatura dos slicks e o
  aquecimento após a troca (#120, para avaliação; o desgaste extra acima da
  janela multiplica o desgaste por movimento da #104). O contato espacial do
  2D depende da água.
- **Volta física com erro de ~4,7% por pista.** O carro de referência
  (`car-physics-v1.json`) reproduz a mediana das voltas de referência, mas
  Zandvoort (curvas inclinadas) e Losail saem ~11-12% lentas e Monza (chicanes
  que 240 pontos não resolvem) ~7% rápida.
- **Consequência de contato no 2D é assumida.** A versão
  `spatial-contact-severity-assumed-v3` exige encontro dos corpos projetados e
  avalia cada episódio uma vez. Até 2 m/s de aproximação normal relativa há
  apenas toque; o risco de abandono cresce com a gravidade. Desde a
  `spatial-contact-severity-assumed-v3` o impacto sobrevivido (`impact`, antes
  `damage`) não deixa dano: até a v2 ele cortava até 15% da velocidade máxima
  do carro (fatia "dano" do painel). A margem de
  planejamento não causa abandono. Parâmetros, eventos e limitações estão em
  [contato e reprodução espacial](contato-e-reproducao-espacial.md); os limiares
  não foram calibrados contra acidentes reais. Resultados não são invariantes
  ao passo de integração.
- **Composto de largada fixo e médio quase sem volta.** Todos largam de MEDIUM
  no seco (hipótese; com chuva na volta 1, o pneu de chuva indicado). Enquanto a regra de dois compostos não foi cumprida, o médio fica
  fora da escolha; depois, no motor por volta, vence o mais macio cuja vida
  típica (macio 14, médio 22, duro 37 voltas) cobre o restante. Por isso as
  paradas vão quase sempre para HARD, ou para SOFT nas últimas 14 voltas. No
  2D vence o de menor custo, que pode passar algumas voltas da vida típica.
- **Severidade de pneu por circuito pouco confiável.** `tyre_severity` vem de
  `scripts/calibrate_model.py` (regressão por circuito dividida pela do campo,
  encolhida para 1,0 com peso `n/(n+1500)` e cortada em 0,30–2,50). Zandvoort
  bate no piso (0,30) apesar de 87 paradas observadas; Spa e Bahrein batem no
  teto. Efeito observado em 2026-10-16: em Zandvoort ninguém para por desgaste
  (a parada vira obrigação da regra de dois compostos, perto do fim); em Suzuka
  (2,46) os carros fazem 3–4 paradas. `observed_stops` não entra na
  calibração. Revisão a combinar com a #40.
- A interface Arcade lê trajetórias no modo 2D, inclusive o caminho dos boxes
  e o serviço parado. Para corridas por volta ou antigas, mantém a interpolação
  de `history`, com paradas diluídas na volta. O safety car é
  desenhado quando o resultado traz `safety_car_2d`.
