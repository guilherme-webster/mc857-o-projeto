# 0017 - Abandono mecânico e por chuva no ponto da ocorrência

- Status: aceita
- Data: 2026-12-02
- Responsáveis: usuário (decisão de produto e escolha da alternativa); agente
  de implementação (motor 2D, testes e documentação)
- Atualiza: [ADR 0011](0011-motor-2d-posicao-continua-ultrapassagem-e-colisao.md)
  (instante do abandono no motor 2D) e a reprodutibilidade por semente das
  corridas com abandono mecânico ou por chuva

## Contexto

No motor 2D, o contato físico (`_resolve_collisions`) e a pane seca
(`_on_motion`) já tiram o carro da prova no passo em que acontecem: gravam
`retired_time_s` e o carro para onde está.

O abandono mecânico e a batida sozinho na chuva (`weather-crash`) não. O
sorteio deles roda em `on_lap_complete`, quando o carro cruza a linha, e o
abandono vale dali em diante sem `retired_time_s`. A trajetória da volta
inteira já foi registrada com o carro andando normalmente. Na reprodução, e
principalmente na visualização ao vivo, o carro condenado corre e até
ultrapassa até a linha e só então some.

Há um segundo defeito no mesmo ponto. O incidente que aciona o controle de
prova é guardado na volta em que o carro cruzou a linha. Essa volta só é
drenada quando o **primeiro** carro a completa. Para qualquer carro que não
seja o líder, o controle daquela volta já avançou e o incidente nunca é lido.
Assim, abandono mecânico ou batida na chuva de quem não lidera nunca gera
amarela, VSC ou SC.

Critérios: o carro deve parar no ponto e no instante do abandono; a
probabilidade por volta, que é o parâmetro existente (`mechanical_hazard_per_lap`
da #40 e `assumed-weather-crash-v2`), não deve mudar de significado; a
reprodutibilidade por semente deve ser preservada onde for possível; o custo
por passo do motor (≈15 s por corrida) não deve crescer.

## Alternativas consideradas

- **A. Sorteio por volta, aplicado no ponto corrente.** No cruzamento, se o
  sorteio dispara, o carro para ali mesmo, com `retired_time_s` real. É a
  menor mudança, mas todo abandono mecânico ou por chuva aconteceria na linha
  de chegada: some o "correr quebrado", mas o ponto não é realista.
- **B. Risco por passo em `integrate_field`.** Probabilidade proporcional à
  distância percorrida em cada passo de 0,05 s, como o contato. Permite o
  abandono em qualquer ponto, mas exige um sorteio por carro por passo (cerca
  de 20 × 10⁵ sorteios por corrida). Isso desloca toda a sequência da semente
  em **todas** as corridas, inclusive as sem abandono, e encarece o laço mais
  quente do motor. Também exigiria reescrever o risco por volta como taxa por
  metro.
- **A'. Sorteio por volta que agenda o ponto da falha (escolhida).** O sorteio
  continua no cruzamento da volta `n`, com o mesmo rótulo, o mesmo risco e o
  mesmo número de chamadas. Se `u < risco`, a falha ocorre na volta `n + 1`, na
  fração `u / risco` da volta. Condicionada a `u < risco`, essa fração é
  uniforme em [0, 1), então nenhum sorteio novo é necessário. Quando o carro
  alcança o ponto agendado, para ali, e `retired_time_s` é interpolado dentro
  do passo, como na pane seca.

## Decisão

Adotar A'. Ela combina:

- **realismo de B:** o abandono cai em qualquer ponto da volta, distribuído
  uniformemente; o carro para ali, não ultrapassa depois de condenado e sua
  trajetória termina no ponto;
- **reprodutibilidade de A:** a sequência de sorteios é idêntica até o
  primeiro abandono mecânico ou por chuva. Corridas sem esses abandonos
  reproduzem exatamente o resultado anterior para a mesma semente;
- **simplicidade:** nenhum sorteio novo, nenhuma mudança em `track_space.py`;
  o gatilho vive em `_on_motion`, ao lado da pane seca.

Regras complementares:

- A volta creditada não muda: o carro sorteado ao completar a volta `n` tem
  `n` voltas concluídas e aparece como `RETIRED` a partir da volta `n + 1`
  (`retired_on`), como antes. Agora `retired_at_ms` é o instante real da
  parada, não o da linha.
- O risco usa as mesmas condições de antes, avaliadas no instante do sorteio:
  a água da volta concluída e o pneu montado.
- Se o carro alcança o ponto agendado dentro da pit lane, o abandono é adiado
  para o primeiro passo de volta à pista. Evita-se um carro parado no caminho
  dos boxes, que a reprodução não representa.
- O incidente do controle de prova é registrado no instante do abandono, na
  volta da **corrida** em andamento (a próxima volta que o líder fechará).
  Ele é sempre lido, e o carro que não lidera também passa a acionar
  amarela, VSC ou SC conforme as tabelas da `docs/modelagem-heuristica.md`.
- Os parâmetros continuam com a mesma origem: `mechanical_hazard_per_lap`
  calibrado no artefato da #40 e a batida por chuva `assumed`. A regra do
  instante é heurística e é declarada em `assumptions` como
  `retirement-point-v1`.

## Consequências

- **Quebra de reprodutibilidade:** corridas e torneios salvos que tiveram
  abandono mecânico ou por chuva não se reproduzem iguais com a mesma semente.
  A partir do primeiro abandono, a trajetória muda (o carro sai antes, e os
  demais deixam de interagir com ele) e o controle de prova pode reagir onde
  antes ignorava o incidente. Corridas sem esses abandonos não mudam.
- O instante de `retirements_2d`, `finish_time_ms` no frontend e
  `total_time_ms` do abandonado no `history` passam a ser o da parada real.
  Classificação, tabela e desenho continuam usando o mesmo instante, agora
  coerente com contato e pane seca.
- A resposta do controle de prova ao abandono do líder chega uma volta depois
  da anterior, porque o incidente pertence à volta em que a falha acontece, e
  não à volta que terminou. Como os incidentes de quem não lidera deixam de
  ser perdidos, amarelas, VSC e SC por abandono mecânico ficam mais frequentes.
  A frequência medida na seção 5 da referência heurística deve ser
  remedida.
- A batida sozinho na chuva continua relatada com a causa `CONTACT` (acidente
  em pista) e com o incidente `solo_crash`.
- Limitação aceita: a pane seca segue sua regra própria. Seu incidente ainda
  usa a volta do próprio carro e pode se perder para retardatários; corrigi-lo
  fica fora deste ADR.
