# RESPOSTAS - ICEIBank

- [Sprint 4 - Containers + Transações distribuídas (2PC) + Nuvem local](#sprint-4---containers--transações-distribuídas-2pc--nuvem-local)
- [Sprint 3 - App Flutter + Eleição de líder (Bully) + Offline-first](#sprint-3---app-flutter--eleição-de-líder-bully--offline-first)
- [Sprint 2 - Mensageria (Pub/Sub) + Relógio vetorial](#sprint-2---mensageria-pubsub--relógio-vetorial)
- [Sprint 1 - REST/MVC + Relógio de Lamport](#sprint-1---restmvc--relógio-de-lamport)

---

# Sprint 4 - Containers + Transações distribuídas (2PC) + Nuvem local

**Aluna:** Lara Carvalho
**Backend:** Python (FastAPI), o mesmo dos Sprints 1-3. Chamadas entre agências
com `httpx`. Persistência em arquivo JSON com gravação atômica.
**Containers:** Docker + `docker compose` (3 agências + LocalStack).
**Nuvem local:** LocalStack (SNS, SQS, Lambda, S3, DynamoDB) via `boto3`.

## Nota de transparência - uso de IA (Sprint 4)

Usei o **Claude (Anthropic)** como apoio para adaptar o 2PC do roteiro (Node)
para Python, escrever os testes de falha, o `Dockerfile`/`docker-compose.yml`,
o código de nuvem (Lambda e criação dos recursos) e organizar esta
documentação. Os testes de falha (`agencia/testes_falhas.py`) rodam contra 3
agências reais em processos separados. Também validei com o Docker Desktop
(Docker 29, Compose v5) e o LocalStack 4 reais: o `docker compose up --build`,
o healthcheck, o reinício automático de um container derrubado por uma queda
injetada, a Lambda executando dentro do LocalStack e o `testes_outbox.py`.
Cada trecho entregue é passível de explicação e defesa
por mim.

## O que mudou em relação ao Sprint 3

| Peça | Sprint 3 | Sprint 4 |
|---|---|---|
| Transferência entre agências | débito local + crédito por mensagem no RabbitMQ (dinheiro some se cair no meio) | **2PC**: débito e crédito acontecem os dois ou nenhum |
| Papel da líder do Bully | só informativa | **coordenadora** de cada transferência entre agências |
| Estado da agência | memória (reiniciar zerava as contas) | **disco**, gravação atômica (`estado-agencia-N.json`) |
| Saldo | `saldo` | + `saldoReservado` e `saldoDisponivel` (reservas do 2PC) |
| Rotas internas (Bully) | JWT de escopo `interno`, mesmo segredo dos usuários | **segredo próprio** entre agências (`X-Segredo-Agencia`) |
| Execução | 3 processos `uvicorn` | 3 **containers** com volumes e `restart: unless-stopped` |
| RabbitMQ | obrigatório | opcional (`MENSAGERIA=0` por padrão no compose) |
| Nuvem | - | comprovante de cada transferência via SNS → SQS → Lambda → S3 + DynamoDB |

Arquivos principais: `agencia/src/services/dois_pc.py` (o protocolo),
`agencia/src/persistencia.py`, `agencia/src/estado.py`,
`agencia/src/services/falhas.py`, `agencia/src/services/nuvem.py`,
`agencia/testes_falhas.py`, `agencia/estado_transacoes.py`,
`docker-compose.yml`, `agencia/Dockerfile` e `nuvem/`.

## Decisões de design

### Persistência atômica

O estado inteiro da agência (contas, transações como participante e como
coordenadora, operações offline já sincronizadas e o outbox) fica em
`<DATA_DIR>/estado-agencia-N.json`. Cada mudança regrava o arquivo assim:
escreve um temporário na mesma pasta, `fsync`, `os.replace` (rename atômico) e
`fsync` da pasta. Uma queda no meio deixa só um `.tmp` órfão; quem lê vê a
versão antiga inteira ou a nova inteira, nunca metade. Toda alteração acontece
dentro de `trava_contas` e é gravada **antes** de responder. Regravar tudo a
cada mudança é a simplificação didática que o roteiro permite; um banco real
usaria write-ahead log.

### O protocolo (2PC)

1. O cliente chama `POST /transferencias` na agência da conta de origem, como
   antes. Se o destino é da mesma agência, a transferência continua local
   (débito + crédito sob a mesma trava e uma única gravação atômica).
2. Se cruza agências, a agência de entrada **não debita nada**: ela pede à
   líder atual (`bully.lider_atual()`) que coordene (`POST /2pc/coordenar`).
   Sem líder (eleição em andamento) → 503.
3. A coordenadora grava a transação como `INICIADA` (com a lista de
   participantes) e pede, em paralelo, o voto das duas agências
   (`POST /2pc/preparar`), com prazo de `PRAZO_VOTO_S` (2 s).
4. O participante valida (a conta é minha e existe? no débito, o **saldo
   disponível** cobre o valor?), **reserva** o valor, grava a promessa
   (`PREPARADA`, voto SIM) em disco e só então responde SIM. Quem não pode
   responde NÃO e já marca a transação como `ABORTADA`.
5. COMMIT só se os dois votaram SIM; qualquer NÃO ou falta de resposta no
   prazo → ABORT. A coordenadora **grava a decisão** - esse é o ponto de
   commit - e só depois manda `POST /2pc/decidir` a cada participante.
6. COMMIT: o participante aplica o débito ou o crédito e libera a reserva.
   ABORT: só libera a reserva. Quem não confirmou recebe a decisão de novo a
   cada `INTERVALO_REENTREGA_S` (3 s) até confirmar; aí a transação fica
   `ENCERRADA` na coordenadora.
7. Resposta ao cliente: **200 `CONFIRMADA`** ou **422 `ABORTADA`** (com o
   motivo em `detail`, que o frontend e o app já exibem). Se a coordenadora
   cair no meio, a agência de entrada responde **504 `INCERTA`** com o
   `idTransacao`.

**Reservas em vez de débito antecipado.** Debitar na fase 1 exigiria
"estornar" no ABORT, e alguém poderia ver ou gastar um saldo que talvez volte.
Com reserva, o saldo só muda no COMMIT, e o dinheiro prometido fica
indisponível para saques, transferências locais e outros 2PC
(`saldoDisponivel = saldo - reservas`). O cenário 15 dos testes dispara 10
transferências concorrentes da mesma conta, e só as que cabem são confirmadas.

**Coordenadora também participante.** Se a líder for dona de uma das contas,
ela fala consigo mesma pela mesma rota HTTP. O protocolo é um só, e a trava
nunca fica presa durante chamadas de rede (a coordenadora só segura
`trava_contas` para ler e gravar o próprio estado).

**Idempotência.** Tudo é identificado pelo `idTransacao`:
- `PREPARAR` repetido devolve o mesmo voto, sem reservar de novo;
- `DECIDIR` repetido devolve "já aplicado";
- `ABORT` de uma transação desconhecida responde ok (nada a desfazer);
- `POST /transferencias` aceita `idTransacao` opcional: reenviar a mesma
  transferência devolve o resultado já decidido (`"repetida": true`) em vez de
  transferir de novo. É o que o cliente deve fazer depois de um 504.

### Recuperação

- **Coordenadora - aborto presumido.** O conjunto de transações "em
  andamento" vive só em memória. Depois de um reinício ele está vazio, e a
  thread de recuperação aborta toda transação `INICIADA` sem decisão gravada.
  Isso é seguro porque nenhum participante pode ter recebido COMMIT sem a
  decisão estar no disco. Transações já decididas e não encerradas voltam a
  ser reentregues. Se alguém perguntar sobre uma transação que a coordenadora
  não conhece, a resposta também é ABORT.
- **Participante - consulta à coordenadora.** Uma promessa `PREPARADA` há
  mais de `INTERVALO_DUVIDA_S` (3 s) está "em dúvida": o participante pergunta
  `GET /2pc/transacoes/<id>/decisao` à **coordenadora daquela transação**
  (gravada no registro), não à líder atual. Só ela sabe se gravou COMMIT. Se
  ela estiver fora do ar, a reserva continua presa: esse é o bloqueio do 2PC
  (cenário 11).
- **A nova líder não resolve transações antigas.** Se a coordenadora cai, o
  Bully elege outra líder para as *próximas* transferências, mas as que estavam
  em andamento só se resolvem quando a antiga volta (ver o cenário 11: a líder
  passa a ser a 1, e a dúvida continua).

### Segredo entre agências

As rotas `/bully/eleicao`, `/bully/coordenador` e `/2pc/*` (menos a consulta
`GET /2pc/transacoes`) exigem o cabeçalho `X-Segredo-Agencia` com o valor de
`SEGREDO_INTERNO`, igual nas 3 agências e **diferente** do `JWT_SEGREDO`.
Sem o cabeçalho → 401; com o valor errado → 403; comparação em tempo constante.
No Sprint 3 as mensagens internas eram JWT assinados com o mesmo segredo dos
usuários. Agora, vazar o segredo dos tokens de usuário não permite forjar
votos, decisões ou anúncios de coordenador, e um JWT de usuário válido não abre
rota interna nenhuma (cenário 7).

### Injeção de falhas

`src/services/falhas.py` define 6 pontos exatos do protocolo. Um ponto armado
(`FALHA_2PC=<ponto>` na subida, ou `POST /2pc/falhas {"ponto": ...}` com o
segredo) derruba o processo com `os._exit(1)`, sem `finally` nem resposta,
como um `kill -9`:

| Ponto | Onde cai | O que se observa |
|---|---|---|
| `coord-antes-decidir` | coordenadora, com os votos na mão, antes de gravar a decisão | participantes em dúvida → aborto presumido na volta |
| `coord-apos-decidir` | coordenadora, depois de gravar COMMIT, antes de avisar | **bloqueio**: reservas presas até ela voltar e reentregar |
| `coord-durante-fase2` | coordenadora, depois de avisar só o 1º participante | estado intermediário: origem debitada, destino ainda não creditado |
| `part-antes-votar` | participante, ao receber PREPARAR | coordenadora não recebe voto → ABORT |
| `part-apos-votar` | participante, depois de gravar SIM, antes de responder | ABORT; o participante volta em dúvida e consulta |
| `part-antes-aplicar` | participante, ao receber COMMIT | reentrega/consulta na volta; aplica **uma** vez só |

No `docker compose`, a política `restart: unless-stopped` sobe o container de
novo sozinha depois da queda (código de saída 1).

### Containers

- Uma imagem (`agencia/Dockerfile`, `python:3.12-slim` + `uv sync --frozen`)
  para as 3 agências; muda só `AGENCIA_ID`/`PORTA`.
- Cada agência tem um **volume nomeado** (`dados-agencia-N:/dados`, com
  `DATA_DIR=/dados`): o estado sobrevive a `docker compose down`/`up` e à
  recriação do container.
- As agências se acham pelo nome do serviço na rede do compose
  (`AGENCIA_URLS=http://agencia-0:4000,...`) e publicam as mesmas portas
  4000-4002 no host, então o frontend e o app continuam funcionando sem
  mudança.
- `HEALTHCHECK` usa o `GET /saude` (público), que mostra a líder, quantas
  promessas estão em dúvida e quantos comprovantes estão pendentes no outbox.
- As agências **não** dependem do LocalStack (`depends_on`) de propósito: o
  2PC não pode parar porque a nuvem está fora.

### Nuvem local (LocalStack)

```
coordenadora --(COMMIT gravado)--> SNS iceibank-transferencias
                                      '--> SQS iceibank-comprovantes (entrega raw)
                                              '--> Lambda iceibank-comprovante
                                                      |--> S3 iceibank-comprovantes/comprovantes/<id>.json
                                                      '--> DynamoDB iceibank-comprovantes (chave idTransacao)
```

- Só a coordenadora publica, e só transações **confirmadas** (ABORT não gera
  comprovante).
- `nuvem/criar_recursos.py` cria tudo de forma idempotente (no compose, o
  serviço `nuvem-setup` roda isso sozinho).
- A Lambda é **idempotente**: `put_item` com
  `attribute_not_exists(idTransacao)`, e o objeto no S3 tem nome
  determinístico. A SQS entrega "pelo menos uma vez" e o outbox pode
  republicar, então um evento duplicado tem que ser inofensivo. Ela devolve
  `batchItemFailures` para a SQS reentregar só o que falhou.
- `nuvem/ver_comprovantes.py` lista a tabela, o bucket e a fila.

## Funcionalidade adicional (seção 2.1) - Padrão outbox para os comprovantes

**Problema.** "Gravar a decisão COMMIT" (disco local) e "publicar no SNS"
(rede) são escritas em dois sistemas diferentes, e não dá para fazer as duas de
forma atômica. Se a coordenadora cair entre elas, a transferência aconteceu e o
comprovante nunca é emitido. Na ordem inversa (publicar e depois gravar), sairia
comprovante de uma transferência que pode acabar abortada.

**Solução.** A publicação vira um **dado**. Em `dois_pc._decidir`, dentro da
mesma trava e antes do mesmo `estado.salvar()` que grava o COMMIT, o evento é
acrescentado à lista `outbox` do estado. Ou os dois ficam no disco, ou nenhum.
Uma thread (`nuvem.publicar_outbox`, no laço de recuperação a cada ~1 s e logo
após cada COMMIT) publica os pendentes, em ordem, e marca cada um como
`publicado` (com `messageId`, tentativas e último erro). Se o SNS estiver fora,
o evento espera e é publicado quando ele voltar.

**Garantia: pelo menos uma vez.** Se a agência cair depois de publicar e antes
de marcar, o evento sai de novo na volta. A Lambda idempotente transforma isso
em "efeito exatamente uma vez" no S3/DynamoDB.

**Como ver.** `OUTBOX=0` volta à publicação direta (sem garantia), para
comparar. `agencia/testes_outbox.py` (precisa de LocalStack ou moto) roda os
três cenários:

| Cenário | Resultado |
|---|---|
| A - `OUTBOX=0`, coordenadora grava COMMIT e cai antes de publicar | comprovante **perdido** |
| B - `OUTBOX=1`, mesma queda | publicado quando a coordenadora volta; entrada marcada como publicada |
| C - `OUTBOX=1`, tópico SNS indisponível | evento pendente com erro registrado; publicado quando o tópico passa a existir |

O outbox aparece em `GET /2pc/transacoes` (campo `outbox`), no
`estado_transacoes.py` e em `GET /saude` (`outboxPendentes`). Print em
`evidencias/sprint4/funcionalidade-adicional.png`.

## Comportamento observado nos testes

`uv run python testes_falhas.py --repeticoes 3` (3 agências reais, portas
4100-4102, cada rodada do zero): **51 verificações × 3 rodadas, 0 falhas.**
Resumo dos 16 cenários:

| # | Cenário | Observado |
|---|---|---|
| 1 | `kill -9` na agência 0 e reinício | contas voltam do disco com os mesmos saldos |
| 2 | 0 → 1, coordenadora = líder 2 (terceira) | 200 `CONFIRMADA`; 900 / 1100; os dois participantes `CONFIRMADA` |
| 3 | 2 → 3, líder também participante | 200; 800 / 1200 |
| 4 | saldo insuficiente | 422 com o motivo; nada mudou, nada reservado |
| 5 | destino inexistente | 422 "conta 7 nao encontrada"; reserva da origem liberada |
| 6 | mesmo `idTransacao` duas vezes | 2ª resposta `repetida: true`; debitado uma vez só |
| 7 | rotas internas | sem segredo 401, segredo errado 403, JWT de usuário 401, Bully 401 |
| 8 | agência 1 parada | 422 `SEM_RESPOSTA`; quando ela volta, o ABORT é reentregue e a transação encerra |
| 9 | `part-antes-votar` | 422; a agência 1 volta sem registro da transação |
| 10 | `part-apos-votar` | 422; a agência 1 volta com a promessa SIM gravada e a resolve para ABORT |
| 11 | `coord-antes-decidir` | cliente recebe 504; participantes `PREPARADA`, R$ 100 reservados, saque recusado; a líder vira a 1 e a dúvida **continua**; a 2 volta → aborto presumido, reservas liberadas; reenviar o `idTransacao` → 422 |
| 12 | `coord-apos-decidir` | enquanto a 2 está fora nada é aplicado (bloqueio); quando ela volta, COMMIT nos dois lados |
| 13 | `coord-durante-fase2` | origem `CONFIRMADA`, destino `PREPARADA` (débito sem crédito, temporário); quando ela volta, destino creditado |
| 14 | `part-antes-aplicar` no destino | cliente recebe 200 com `participantesSemConfirmacao: [1]`; na volta, crédito aplicado **uma** vez |
| 15 | 10 transferências simultâneas de R$ 300 com R$ 1000 | 3 confirmadas, saldo final 100, nunca negativo |
| 16 | invariante | total = 6000,00 (conservado), nada em dúvida, nada reservado, tudo `ENCERRADA` |

Containers e nuvem, com `docker compose up --build -d` (Docker 29 + LocalStack 4):

- as 3 agências e o LocalStack ficam `healthy`; o `nuvem-setup` cria bucket,
  tabela, tópico, fila, assinatura, papel, Lambda e gatilho;
- duas transferências confirmadas viraram 2 comprovantes no S3 e no DynamoDB,
  emitidos pela Lambda rodando **dentro do LocalStack**; a abortada não gerou
  nenhum;
- queda injetada (`coord-apos-decidir`) na agência 2: o container morreu com
  código 1, o Docker o subiu de novo sozinho (`RestartCount` 0 → 1), o COMMIT
  foi reentregue e o outbox publicou o comprovante da transação da queda;
- `testes_outbox.py` contra o LocalStack: 7 verificações ok.

Antes disso, o mesmo código de nuvem tinha sido exercitado contra o emulador
`moto`. Reprocessar as mesmas mensagens no handler da Lambda deu `DUPLICADO`
(idempotência).

## Questões das Partes A a F

> **Observação:** o texto que tive em mãos do roteiro do Sprint 4 foi o das
> seções 1 e 2. Delas vêm o enunciado da Pergunta 3 da Parte A, o da Parte F
> (coordenadora caindo entre decidir e publicar) e o bloqueio da Parte D. As
> outras perguntas abaixo seguem os temas que a seção 2 atribui a cada parte
> e são respondidas com o que foi implementado e observado nos testes.

### Parte A - Persistência em disco

**Pergunta 1 - Por que gravar com arquivo temporário + `fsync` + rename, e
não escrever direto no `estado-agencia-N.json`?**

Escrever direto trunca o arquivo e o reescreve aos poucos. Uma queda no meio
(o `os._exit(1)` dos testes, ou um `kill -9` do Docker) deixaria um JSON pela
metade, e na volta a agência não conseguiria ler nem o estado antigo. Em
`persistencia.gravar_json_atomico` o conteúdo novo vai para um temporário na
**mesma pasta**, o `fsync` garante que ele está no disco, e o `os.replace`
troca os nomes de forma atômica (no mesmo sistema de arquivos, o rename é
tudo ou nada). O `fsync` da pasta garante que o próprio rename sobreviva a uma
queda de energia. Resultado: quem lê vê a versão antiga inteira ou a nova
inteira. No pior caso sobra um `.tmp` órfão, que é ignorado.

**Pergunta 2 - Por que o participante grava a promessa antes de responder
SIM, e a coordenadora grava a decisão antes de avisar?**

Porque uma resposta é uma promessa para outro processo, e promessa que não
sobrevive a uma queda não vale nada. Se o participante respondesse SIM e caísse
antes de gravar, ele voltaria sem a reserva e poderia deixar o dinheiro ser
sacado. Aí um COMMIT depois não teria como ser cumprido. Do lado da
coordenadora, gravar a decisão antes de avisar é o que define o **ponto de
commit**: se ela cair antes de gravar, ninguém recebeu COMMIT e abortar é
seguro (aborto presumido). Se cair depois, a decisão está no disco e é
reentregue na volta. O cenário 10 (`part-apos-votar`) mostra a agência
voltando com a promessa SIM gravada e resolvendo a dúvida. O cenário 12
(`coord-apos-decidir`) mostra o COMMIT sendo reentregue.

**Pergunta 3 - O relógio vetorial reinicia em zero quando a agência
reinicia. Que problema isso causa?**

O vetor não está no `estado-agencia-N.json`. Depois de um reinício, a agência
volta a carimbar eventos com `[0,0,0]` + incrementos, então:
- carimbos novos podem ser **menores ou concorrentes** a carimbos antigos dela
  mesma que causalmente vieram antes. A relação "aconteceu antes" entre
  eventos de encarnações diferentes deixa de ser confiável (o
  `mesclar_logs.py` já separava execuções pelo `INICIO_PROCESSO` por isso);
- a **versão das contas** (o vetor da última escrita, Sprint 3) foi
  persistida, mas o relógio não. Uma operação offline com `vetorBase` igual à
  versão salva continua aplicando (`IGUAIS`). Já escritas novas ganham vetores
  que podem ser concorrentes à versão antiga, e a sincronização pode responder
  409 por "conflito" que não é concorrência de verdade;
- as outras agências não percebem nada: na próxima mensagem recebida, o
  máximo posição a posição "puxa" o vetor da reiniciada para cima nas
  posições delas, mas a posição própria dela recomeça baixa.

Correção: persistir o vetor junto com o estado (na mesma gravação atômica) e,
na volta, continuar dele. Seria um campo a mais em `salvar()`/`_carregar()`.
Para continuar seguro mesmo que a última gravação se perca, dá para reservar
"blocos" (gravar `vetor[i] + 1000` e só regravar ao esgotar o bloco). Neste
sprint isso é a limitação conhecida declarada no roteiro.

### Parte B - Containers, volumes e reinício automático

**Pergunta 1 - O que acontece com as contas em `docker compose down` e em
`docker compose down -v`?**

Com `down`, os containers são removidos, mas os volumes nomeados
(`dados-agencia-0..2`) ficam. No próximo `up`, cada agência lê o
`/dados/estado-agencia-N.json` e volta com as mesmas contas, reservas e
transações. O estado está no volume, não no container, e a cena de
persistência do vídeo mostra isso com `docker compose kill` + `start`. Com
`down -v` os volumes também são apagados e as agências começam vazias. Foi
assim que os scripts de demonstração partiram do zero.

**Pergunta 2 - O `restart: unless-stopped` é suficiente para tolerar quedas?**

Não sozinho. Ele só garante que o **processo** volte: o Docker viu o código
de saída 1 da queda injetada e subiu o container de novo (`RestartCount`
0 → 1). O que torna isso útil é o que a agência faz ao voltar: carrega o
estado do volume e roda a recuperação do 2PC (reentrega decisões, aborta
`INICIADA` sem decisão, consulta a coordenadora sobre promessas em dúvida) e
o outbox. Sem persistência, reiniciar rápido só traria de volta uma agência
sem memória. O reinício também não resolve o bloqueio: enquanto a
coordenadora está fora, os participantes continuam esperando.

**Pergunta 3 - Por que o healthcheck usa `/saude` e por que as agências não
dependem do LocalStack?**

O `/saude` é público (não precisa de JWT nem segredo) e responde a partir do
próprio processo, então indica que a API subiu e carregou o estado. Ele
também mostra a líder, as promessas em dúvida e o outbox pendente, o que ajuda
no diagnóstico. As agências não têm `depends_on` no LocalStack de propósito:
a nuvem só emite comprovantes, e o 2PC não pode parar porque ela está fora.
Com o outbox, um comprovante que não pôde ser publicado fica pendente e sai
quando o SNS voltar (cenário C do `testes_outbox.py`).

### Parte C - O protocolo 2PC

**Pergunta 1 - Por que reservar o valor na votação em vez de debitar?**

Debitar na fase 1 exigiria "estornar" no ABORT, e nesse meio tempo o saldo
mostraria um débito que talvez não aconteça. Com a reserva, o saldo só muda no
COMMIT, e o valor prometido sai do `saldoDisponivel` (`saldo - reservas`),
que é o que saques, transferências locais e outros 2PC consultam. Assim o
mesmo dinheiro não é prometido duas vezes: no cenário 15, 10 transferências
simultâneas de R$ 300 de uma conta com R$ 1000 resultaram em 3 confirmadas e
saldo final 100, nunca negativo. Na cena de bloqueio do vídeo, um saque de
R$ 980 de uma conta com R$ 1000 e R$ 50 reservados é recusado.

**Pergunta 2 - Qual é o ponto de commit da transação?**

O momento em que a coordenadora grava a decisão COMMIT no disco
(`dois_pc._decidir` + `estado.salvar()`). Antes disso a transação ainda pode
abortar, e é isso que o aborto presumido faz se ela cair. Depois disso ela
**vai** acontecer nos dois lados, mesmo que alguém caia, porque a decisão é
reentregue até cada participante confirmar. A resposta 200 ao cliente vem
depois desse ponto.

**Pergunta 3 - Por que cada operação precisa ser idempotente?**

Porque a recuperação funciona por repetição: a coordenadora reentrega a
decisão a cada 3 s até ser confirmada, o participante pergunta de novo, e o
cliente pode reenviar a transferência depois de um 504. Tudo é identificado
pelo `idTransacao`: `PREPARAR` repetido devolve o mesmo voto sem reservar de
novo, `DECIDIR` repetido responde "já aplicado", e `POST /transferencias` com
o mesmo id devolve o resultado já decidido (`repetida: true`). O cenário 6
(mesmo id duas vezes, débito uma vez só) e o 14 (crédito aplicado **uma** vez
depois da queda em `part-antes-aplicar`) provam isso.

### Parte D - Falhas, recuperação e o bloqueio do 2PC

**Pergunta 1 - Por que o aborto presumido é seguro?**

Porque a coordenadora só avisa COMMIT depois de gravá-lo. Se, ao reiniciar,
ela encontra uma transação `INICIADA` sem decisão gravada, é garantido que
nenhum participante recebeu COMMIT, e abortar não contradiz ninguém. Pelo
mesmo motivo, uma pergunta sobre uma transação que ela não conhece recebe
ABORT. No cenário 11 (`coord-antes-decidir`) os participantes ficaram em
dúvida com R$ 100 reservados. Quando a agência 2 voltou, abortou a transação,
as reservas foram liberadas e o reenvio do `idTransacao` devolveu 422.

**Pergunta 2 - Por que o participante em dúvida pergunta à coordenadora
daquela transação, e não à líder atual?**

Só quem coordenou sabe se gravou COMMIT. Se a líder mudou (o Bully elegeu a
agência 1 quando a 2 caiu), a nova líder não tem registro da transação, e pela
regra do aborto presumido responderia ABORT. Isso estaria errado no cenário 12,
em que a antiga coordenadora tinha gravado COMMIT. Por isso a coordenadora
fica gravada na promessa do participante e a consulta vai sempre para ela.

**Pergunta 3 - O bloqueio do 2PC.**

No cenário 11, com a coordenadora caída depois dos votos SIM, as duas agências
ficam com a promessa `PREPARADA` e não podem decidir sozinhas. Abortar por
conta própria seria errado se a coordenadora tivesse gravado COMMIT (cenário
12), e confirmar seria errado se ela fosse abortar. O dinheiro fica reservado
(o saque é recusado), e nem a nova líder pode ajudar, porque ela não sabe o
que a antiga gravou. O cliente recebe 504 `INCERTA` com o `idTransacao`.
Resolver exigiria um protocolo não bloqueante (3PC, ou consenso tipo
Paxos/Raft replicando a decisão), fora do escopo do sprint. A cena
"bloqueio" do vídeo e o print `2pc-bloqueio.png` mostram esse estado, e a
cena "recuperação" mostra a saída quando a agência 2 volta.

### Parte E - Segredo entre agências e visibilidade das transações

**Pergunta 1 - Por que as rotas internas usam um segredo próprio e não o JWT
dos usuários?**

No Sprint 3 as mensagens do Bully eram JWT assinados com o mesmo
`JWT_SEGREDO` dos usuários. Quem obtivesse esse segredo conseguiria forjar
eleições e, agora, votos e decisões do 2PC, ou seja, mover dinheiro. Com o
`SEGREDO_INTERNO` separado, no cabeçalho `X-Segredo-Agencia`, um usuário com
token válido não abre nenhuma rota interna (cenário 7: sem segredo 401,
segredo errado 403, JWT de usuário 401). A comparação usa
`hmac.compare_digest`, em tempo constante.

**Pergunta 2 - Que limitações esse segredo compartilhado tem?**

Ele trafega em HTTP puro, então quem escuta a rede o captura. Em produção
seria preciso TLS (ou mTLS, com um certificado por agência). Por ser o mesmo
nas 3 agências, ele não identifica **qual** agência mandou a mensagem: o
`X-Agencia-Origem` é só informativo. Ele também não impede replay de uma
mensagem capturada (a idempotência por `idTransacao` limita o estrago, mas
não é autenticação). A rotação exige trocar o valor em todas as agências ao
mesmo tempo. No compose ele vem de variável de ambiente com um valor padrão
de desenvolvimento, que deve ser trocado.

**Pergunta 3 - Como o `estado_transacoes.py` ajuda a entender o que está
acontecendo?**

Ele consulta `GET /2pc/transacoes` de cada agência e mostra, lado a lado, as
contas (com saldo reservado), as transações como coordenadora (decisão e quem
ainda não confirmou), as promessas como participante (papel, voto, estado e
coordenadora, marcando `<-- EM DUVIDA`) e o outbox. Uma agência fora do ar
aparece como tal. No fim ele soma o total em contas e as promessas em dúvida.
Com `--vigiar` ele atualiza sozinho, o que permite ver em tempo real o
bloqueio aparecer e sumir quando a coordenadora volta.

### Parte F - Nuvem local com LocalStack

**Pergunta 1 - Por que SNS → SQS → Lambda, e não a agência chamando a
Lambda direto?**

O desacoplamento. A coordenadora só publica um evento no tópico e segue: não
espera o comprovante ser gerado, nem precisa saber quem consome. A fila guarda
as mensagens se a Lambda estiver lenta ou falhar, e reentrega só as que
falharam (`batchItemFailures`). O tópico permite acrescentar outros
consumidores (por exemplo, notificação ao cliente) sem mudar as agências.
Chamar a Lambda direto amarraria a transferência à disponibilidade e à
latência dela.

**Pergunta 2 - Por que a Lambda precisa ser idempotente?**

Porque a entrega é "pelo menos uma vez" em dois lugares: a SQS pode entregar
de novo, e o outbox republica se a agência cair entre publicar e marcar como
publicado. A Lambda grava no DynamoDB com `attribute_not_exists(idTransacao)`
e usa um nome determinístico no S3 (`comprovantes/<id>.json`), então
processar o mesmo evento duas vezes dá `DUPLICADO` e não gera comprovante
repetido.

**Pergunta 3 - E se a coordenadora cair entre decidir e publicar o
comprovante?**

Sem cuidado extra, o comprovante se perde: o COMMIT está no disco, os
participantes vão aplicá-lo na recuperação, mas ninguém volta a publicar o
evento. Isso foi reproduzido no cenário A do `testes_outbox.py` (`OUTBOX=0` +
queda em `coord-apos-decidir`). A solução implementada é o **padrão outbox**
(funcionalidade adicional acima): o evento é gravado na mesma escrita atômica
da decisão e publicado depois por uma thread que sobrevive a reinícios. O preço
é a entrega "pelo menos uma vez", absorvida pela Lambda idempotente.

---

# Sprint 3 - App Flutter + Eleição de líder (Bully) + Offline-first

**Aluna:** Lara Carvalho
**Backend:** Python (FastAPI), o mesmo dos Sprints 1-2. Chamadas entre agências
com `httpx` (timeout de 1 s).
**App:** Flutter 3.50 (`http`, `shared_preferences`, `connectivity_plus`).

## Nota de transparência - uso de IA (Sprint 3)

Usei o **Claude (Anthropic)** como apoio para adaptar o algoritmo de Bully e o
endpoint de sincronização do roteiro (Node) para Python, estruturar o app
Flutter, revisar o código e organizar esta documentação. Rodei tudo contra as
minhas agências reais, e cada trecho entregue é passível de explicação e defesa
por mim.

## O que mudou em relação ao Sprint 2

| Peça | Sprint 2 | Sprint 3 |
|---|---|---|
| Coordenação entre agências | nenhuma, todas iguais | uma **líder** eleita pelo Bully (maior ID vivo) |
| Falha de uma agência | percebida só por quem tenta falar com ela | **heartbeat** detecta a queda da líder e reelege sozinho |
| Conta | `{id, nomeAluno, saldo}` | + `vetor`: a **versão** da conta (carimbo da última escrita) |
| Cliente | frontend web (sempre online) | + app Flutter **offline-first** com fila local |
| Escopo `interno` do JWT | sem uso (o crédito virou mensagem) | volta a ser usado nas mensagens de eleição |

Arquivos principais: `agencia/src/services/bully.py`,
`agencia/src/services/heartbeat.py`,
`agencia/src/controllers/sincronizacao_controller.py`,
`agencia/historico_lideranca.py` e o app em `app/lib/`
(`servicos/estado_app.dart`, `servicos/monitor_lideranca.dart`).

## Decisões de design

### Parte A - Eleição (Bully)

- **Rotas mantidas como no roteiro:** `POST /bully/eleicao`
  (`{origemId, vetor}`), `POST /bully/coordenador` (`{liderId, vetor}`) e
  `GET /bully/lider`. Toda mensagem leva o vetor e aplica a regra 3 do relógio
  vetorial ao chegar (`ao_receber`). Por isso o `historico_lideranca.py`
  consegue provar que cada anúncio vem causalmente antes do reconhecimento.
- **As duas rotas POST exigem JWT de escopo `interno`**
  (`requer_token_interno`). Um token de usuário recebe 403, então um cliente
  comum não consegue se declarar coordenador. `GET /bully/lider` é aberta: o
  heartbeat e o painel do app a consultam sem login.
- **Convocação em paralelo:** a ELEIÇÃO vai para todas as agências de ID maior
  ao mesmo tempo (uma thread por destino). Uma rodada leva no máximo ~1 timeout
  (1 s), e não 1 s por agência morta.
- **Responder já e eleger depois:** quem recebe ELEIÇÃO responde
  `{"ok": true}` na hora e dispara a própria eleição numa thread. Se esperasse
  a própria eleição terminar, estouraria o timeout de 1 s de quem perguntou, e
  essa agência se declararia líder por engano.
- **Ceder com prazo:** quem recebeu OK espera o COORDENADOR por até 3 s. Se
  ele não chegar (a maior caiu no meio da eleição), recomeça.
- **COORDENADOR de alguém com ID menor é recusado**
  (`COORDENADOR_RECUSADO`) e a agência convoca a própria eleição, que vence. É
  o que faz a agência 2, ao voltar de uma queda, retomar a liderança da 1.
- **Concorrência:** `_lider_atual` e `_em_eleicao` são lidos e escritos pela
  thread do heartbeat, pelas threads de eleição e pelo threadpool do FastAPI.
  Todo acesso passa por um `threading.Lock`, e uma flag impede duas eleições
  simultâneas na mesma agência. É o mesmo cuidado que o relógio já tinha.

### Parte B - Heartbeat

- Thread daemon por agência: a cada **2 s** consulta `GET /bully/lider` da
  líder (timeout de 1 s). Depois de **2 falhas seguidas** registra
  `LIDER_INALCANCAVEL` e convoca a eleição. A líder não vigia a si mesma.
- Tolerar 2 falhas evita trocar de líder por causa de um pacote perdido. O
  custo é o tempo de detecção: pior caso ≈ 2 × 2 + 1 = 5 s. Os dois valores
  são configuráveis (`HEARTBEAT_INTERVALO`, `HEARTBEAT_FALHAS`).
- `esquecer_lider()` só apaga a líder se ela ainda for a mesma que o heartbeat
  estava vigiando. Se um COORDENADOR novo chegou enquanto o heartbeat esperava
  o timeout, ele não é desfeito.

### Parte C - `historico_lideranca.py`

Equivalente Python do `historico-lideranca.js`, como o `mesclar_logs.py` foi
para o `mesclar-logs.js`. Reconstrói os **mandatos** (quem, de quando até
quando, por que terminou), mede o **tempo sem líder** de cada failover e casa
cada `LIDER_ELEITO` com o primeiro `NOVO_LIDER` de cada outra agência,
conferindo `comparar(...) == "ANTES"`. Também detecta quando a líder
**reiniciou**: a posição dela no vetor volta para trás, porque o relógio vive
em memória.

### Parte E - Sincronização offline-first (backend)

- **Versão da conta:** toda escrita (criar, depositar, sacar, débito/crédito
  de transferência, crédito remoto, desfazer) grava `conta["vetor"]` com o
  carimbo do evento, e todas as respostas de conta devolvem esse vetor.
- **`POST /sync/operacoes`** recebe uma operação por vez, com `vetorBase`, a
  versão que o app conhecia, e compara com `comparar()`, a mesma função pura do
  `mesclar_logs.py`:
  - `IGUAIS` → ninguém mexeu na conta desde que o app a viu → aplica (200);
  - `ANTES` → há escritas no servidor que **não estão no passado causal** da
    operação offline, e a operação também não está no passado delas: são
    **concorrentes** → 409 (saque) ou mesclagem (depósito, ver funcionalidade
    adicional);
  - `DEPOIS`/`CONCORRENTES` → o app conhece uma versão que o servidor não tem
    (a agência reiniciou e o relógio voltou a zero) → 409.
- **O 409 explica o conflito:** devolve a relação, os dois vetores, a conta
  atual e as **escritas concorrentes**: os eventos do log da conta cujo vetor
  não é `<=` ao `vetorBase`.
- **Idempotência:** o resultado fica guardado por `idOperacao`. Se a resposta
  se perder e o app reenviar, vem `JA_APLICADA` sem aplicar de novo.
- **Trava de contas:** "ler versão → comparar → aplicar" precisa ser atômico
  contra o threadpool do FastAPI e a thread do consumidor RabbitMQ (um crédito
  remoto no meio mudaria a versão). Para isso entrou uma `RLock`
  (`estado.trava_contas`), usada também pelas rotas antigas de conta e
  transferência.

### Parte F - App offline-first

- **Armazenamento local:** `shared_preferences` com JSON (contas, fila,
  histórico). O volume é pequeno e funciona igual em Android, iOS, web e
  macOS, sem esquema nem migração (o sqflite não roda na web sem adaptação).
- **Quando a operação vai para a fila:** depósito/saque tenta a rota de sempre
  (`/contas/{id}/depositar|sacar`). Se der `SemConexao` (timeout, conexão
  recusada, modo offline simulado), vira uma `OperacaoPendente` com
  `vetorBase = conta.vetor` e `idOperacao` UUID. Se a conta **já tem algo na
  fila**, a nova operação entra na fila mesmo online, para não passar na frente
  das anteriores.
- **UI otimista:** saldo exibido = saldo confirmado + efeito das pendentes. A
  tela mostra as duas partes ("Confirmado no servidor: ... · pendente: ...").
  Operação em conflito ou rejeitada sai da conta: é o **rollback** do
  otimismo. Um saque offline maior que o saldo otimista é barrado já no app.
- **Sincronização automática:** `connectivity_plus` avisa quando a rede do
  aparelho volta, mas isso não garante que a **agência** esteja no ar. Por isso
  há também uma tentativa real (`GET /bully/lider`) a cada 4 s enquanto houver
  fila ou o app estiver offline. A fila vai **em ordem**. Depois que uma
  operação é aplicada, as seguintes da mesma conta que tinham a mesma base
  passam a usar a versão nova, porque vêm causalmente depois dela.
- **409 visível:** a operação fica `conflito`, as demais da conta ficam
  bloqueadas atrás dela, aparece uma faixa vermelha em todas as abas e um
  cartão na aba *Sincronização* com motivo, relação vetorial, versão do app ×
  versão do servidor, saldo do servidor e escritas concorrentes. O usuário
  escolhe **Reaplicar sobre o saldo atual** (rebaseia para a versão do servidor
  e reenvia) ou **Descartar**.
- **Sessão expirada no meio da sincronização:** a fila não é perdida. O app
  volta para o login e, depois de entrar, continua de onde parou.
- **Transferência e criação de conta exigem conexão.** A transferência tira
  dinheiro para outra agência via RabbitMQ, e não há como "desfazer" do lado do
  app se ela for recusada depois. Prometer na tela um saldo que talvez não se
  confirme seria pior do que avisar que precisa de rede.

### App - fluxo bancário e painel de liderança

- O app reaproveita a API que já existia, sem mudanças. A agência é escolhida
  por `id % 3`, como no frontend web, e o login tenta as agências 0, 1 e 2 em
  ordem, então funciona mesmo com uma fora do ar.
- O painel consulta `GET /bully/lider` das 3 agências **em paralelo a cada
  2 s** e classifica o cluster em *estável*, *líder sem resposta* (as outras
  ainda a reconhecem, antes do heartbeat delas perceber), *eleição em
  andamento* ou *fora do ar*. As transições viram um histórico ("FAILOVER:
  Agencia 2 -> Agencia 1", "Agencia 2 (ID maior) assumiu..."). A líder aparece
  também na barra superior de todas as abas.

---

## Funcionalidade adicional (seção 2.1) - Mesclagem automática de depósitos offline concorrentes

**O que faz:** em `POST /sync/operacoes`, quando o `vetorBase` do app ficou
para trás (relação `ANTES`) e a operação é um **depósito**, o servidor aplica o
depósito sobre a versão atual em vez de responder 409. A resposta é
`200 {"status": "MESCLADA", "vetorServidorAntes": ..., "escritasConcorrentes": [...]}`,
e o log registra `SYNC_MESCLADA`. O app mostra a operação como `MESCLADA` no
histórico, com quantas escritas concorrentes foram mescladas, e um aviso
amarelo. Saques continuam indo para o 409. `MESCLAR_DEPOSITOS=0` desliga a
mesclagem.

**Por que é seguro:** somar um valor positivo é **comutativo** (a ordem entre
o depósito offline e as escritas concorrentes não muda o saldo final) e
**nunca invalida** o que as escritas concorrentes produziram. Um saque
concorrente que já tinha sido aprovado continua válido com mais dinheiro na
conta. É o mesmo princípio de um contador CRDT. O saque não tem essa
propriedade: ele foi aprovado pelo usuário em cima de um saldo que mudou, e
pode deixar de caber.

**Por que escolhi:** sem ela, qualquer escrita concorrente gerava conflito,
inclusive um crédito de transferência que chegou pela fila enquanto o usuário
estava offline. O usuário teria de decidir sobre casos em que só existe uma
resposta correta. A detecção vetorial continua igual: o servidor **sabe** que
houve concorrência e registra isso. O que muda é que ele só pede decisão
humana quando ela é necessária.

**Observado no teste** (`app/test/integracao_test.dart`, "deposito offline
concorrente e mesclado", e com `curl`): conta com saldo 100 e versão
`[6, 5, 9]`; saque de 30 pela API (versão `[7, 5, 9]`); depósito offline de
50 com `vetorBase [6, 5, 9]` → `MESCLADA`, relação `ANTES`, escrita
concorrente `SAQUE [7, 5, 9]`, saldo final 120 e versão `[8, 5, 9]`. O saque
offline de 20 com a mesma base logo depois → **409**.

**Evidência:** `evidencias/sprint3/funcionalidade-adicional.png`.

---

## Comportamento observado nos testes

Medições das minhas execuções locais, que servem de base para as questões:

- **Tempestade inicial:** com as 3 agências subindo ao mesmo tempo, as três
  convocaram eleição (`ELEICAO_INICIADA`). A 0 consultou `[1, 2]` e cedeu, a
  1 consultou `[2]` e cedeu, e a 2 não tinha ninguém acima e se elegeu com
  vetor `[0, 0, 2]`. As 0 e 1 registraram `NOVO_LIDER {lider: 2}` com vetores
  `[3, 0, 2]` e `[1, 3, 2]`, ambos `ANTES` do anúncio. Convergência em menos
  de 1 s depois da subida.
- **Failover:** derrubei a 2 às 22:50:37. A 1 registrou `LIDER_INALCANCAVEL`
  às 22:50:40.950 (2 falhas seguidas) e se elegeu às 22:50:40.957. A agência 0
  viu a líder 1 a partir de 22:50:41. Foram **~4 s entre a queda e a nova
  líder**, dentro do pior caso de 5 s.
- **Retomada:** ao religar a 2, ela convocou eleição, não teve ninguém acima e
  anunciou `LIDER_ELEITO` com vetor `[0, 0, 2]` (relógio zerado no reinício).
  As outras aceitaram. O `historico_lideranca.py` mostra os mandatos
  `2 → 1 → 2` e marca o fim do primeiro como "queda detectada pelo heartbeat
  da agencia 1" e o do segundo como "agencia 2 (ID maior) assumiu".
- **App durante o failover** (teste de integração, que derruba a líder de
  verdade): `20:02:39 Agencia 2 parou de responder` →
  `Lider 2 nao responde - aguardando o heartbeat` →
  `20:02:41 FAILOVER: Agencia 2 -> Agencia 1` →
  `20:02:42 Agencia 2 (ID maior) assumiu a lideranca no lugar da 1`.
- **Conflito:** conta com 100 e versão `[6, 5, 9]`; saque offline de 10
  aplicado (`IGUAIS`, versão `[7, 5, 9]`), transferência de 5 pela API
  (`[8, 5, 9]`). Um depósito offline com a base antiga `[6, 5, 9]`, com
  mesclagem desligada, voltou **409**, relação `ANTES`, listando o saque e a
  transferência como escritas concorrentes. Uma base "do futuro" `[99, 0, 0]`
  voltou 409 com relação `CONCORRENTES`.

---

## Questões das seções 5.5, 6.4, 7.3, 8.3, 9.6 e 10.3

> **Observação:** a página da tarefa "Sprint 3" no Canvas começa na seção 11
> (adaptação para Java/Python), checklist e critérios. O texto das seções 1 a
> 10, onde ficam as perguntas de cada parte, não estava disponível para mim.
> Por isso, abaixo está a análise de cada parte, organizada pelos temas
> centrais de cada seção e sempre com referência ao comportamento observado no
> código e nos prints de `evidencias/sprint3/`. Se as perguntas forem
> publicadas, respondo a elas diretamente.

## Parte A - Eleição de líder / Bully (seção 5.5)

**1. Convergência para o maior ID e a "tempestade" inicial**

Cada agência só **cede** para alguém de ID maior que respondeu ao seu
ELEIÇÃO. A de maior ID viva não tem ninguém acima para consultar, então nunca
recebe um OK. Ela é a única que chega ao passo "ninguém respondeu → sou a
líder". As menores, ou cedem (recebem OK), ou, se tiverem se declarado por
engano, têm o anúncio **recusado** pela maior (`COORDENADOR_RECUSADO`), que
convoca a própria eleição e vence. Não importa quantas eleições comecem ao
mesmo tempo: todas terminam no mesmo vencedor.

No meu teste (`evidencias/sprint3/eleicao-convergencia.png`), as 3 subiram em
paralelo e as 3 convocaram eleição (`ELEICAO_INICIADA`):

- a Agência 0 consultou `[1, 2]`, as duas responderam e ela cedeu
  (`ELEICAO_CEDIDA {'responderam': [1, 2]}`);
- a Agência 1 consultou `[2]` e cedeu;
- a Agência 2 consultou `[]` (não há ninguém acima), se elegeu com
  `LIDER_ELEITO [0, 0, 2]` e notificou `[0, 1]`.

As 3 responderam `GET /bully/lider` com `"liderAtual": 2` em menos de 1 s.
A Agência 2 ainda recebeu as eleições "atrasadas" da 0 e da 1
(`ELEICAO_RECEBIDA`) depois de já ser líder. Isso é normal no Bully e não muda
o resultado.

**2. Custo em número de mensagens**

No pior caso, quando quem detecta a falha é a agência de **menor** ID, o Bully
gera O(n²) mensagens. A agência 0 manda ELEIÇÃO para n-1 agências, cada uma
das que responderam convoca a sua eleição para as acima dela, e assim por
diante, somando os OKs e os COORDENADOR no final. Com 3 agências isso é
irrelevante: na tempestade do print foram 3 ELEIÇÃO, 3 OK e 2 COORDENADOR.
Com centenas de nós, cada queda da líder dispararia uma rajada de mensagens.
Algoritmos como o de anel ou eleições baseadas em quórum (Raft) reduzem esse
custo. Na minha implementação, as consultas de uma rodada vão **em paralelo**
(uma thread por destino). Isso não reduz o número de mensagens, mas faz a
rodada durar ~1 timeout em vez de 1 timeout por agência morta.

**3. Líder lenta (não morta) e o timeout de 1 s**

Ela é tratada como morta: a próxima abaixo dela se elege. Quando a lenta voltar
a responder, ela recebe o COORDENADOR de alguém com ID menor, recusa
(`COORDENADOR_RECUSADO`) e convoca a própria eleição, que vence. O resultado é
uma **troca de líder a mais**, e por um instante duas agências podem se achar
líder. O Bully assume um sistema **síncrono** (tempo de resposta limitado), e o
timeout é justamente essa suposição: se ela for violada, o algoritmo continua
convergindo, mas com instabilidade. Por isso o timeout não pode ser pequeno
demais. Responder ao ELEIÇÃO **na hora**, sem esperar a minha própria eleição
terminar, também foi necessário para não estourar o timeout de quem perguntou
(ver "Decisões de design").

---

## Parte B - Detecção de falha / heartbeat (seção 6.4)

**1. Tempo de detecção da queda e do failover**

No print `evidencias/sprint3/failover-heartbeat.png`, derrubei a Agência 2 às
20:24:17. A Agência 0 ainda via a líder 2 às 20:24:18 e 20:24:19, e às
20:24:20 já via a **líder 1**: **~3 s entre a queda e a nova líder, sem
nenhum comando manual**. O `historico_lideranca.py` mostra a detecção
(`LIDER_INALCANCAVEL`) às 23:24:20.750 UTC e a eleição da 1 às 23:24:20.759: a
eleição em si leva milissegundos. Quase todo o tempo é **detecção**.

O tempo depende de três parâmetros: o intervalo do heartbeat (2 s), quantas
falhas seguidas são toleradas (2) e o timeout de cada consulta (1 s). Pior
caso ≈ 2 × 2 + 1 = 5 s. Diminuir esses valores acelera o failover, mas aumenta
o tráfego e o risco de **falso positivo**: trocar de líder porque um pacote
atrasou.

**2. Timeout não prova queda: falso positivo e partição de rede**

Não prova. Num sistema assíncrono, uma agência lenta e uma agência morta são
indistinguíveis por quem está de fora. Se a rede se partisse em {0, 1} e {2},
o lado {0, 1} elegeria a 1 enquanto a 2 continuaria se achando líder: duas
líderes ao mesmo tempo (*split brain*). O Bully não resolve isso. Quando a
partição se desfaz, a 2 "valenta" de novo e tudo converge, mas durante a
partição as duas líderes coexistem. A solução clássica é exigir **quórum**:
só é líder quem tem o apoio da maioria (2 de 3), como no Raft ou no Paxos. Aí o
lado minoritário {2} não conseguiria se manter líder.

**3. Quem vigia quem**

Cada agência que **não** é líder vigia a líder de forma independente. No
print, a 0 e a 1 registraram `LIDER_INALCANCAVEL` cada uma por conta própria.
Isso é redundância: basta uma perceber a queda. Como as duas convocaram
eleição, o próprio Bully resolveu: a 0 recebeu OK da 1 e cedeu. A líder não
vigia a si mesma porque, se ela cair, não há "ela" para perceber. Ela também
não vigia as outras, porque a queda de uma agência que não é líder não muda a
liderança. As contas dessa agência ficam indisponíveis, mas isso é
particionamento, não consenso.

---

## Parte C - Histórico de lideranças (seção 7.3)

**1. O que o relógio vetorial prova no histórico (e a hora de parede não)**

A hora de parede só serve para **ordenar a exibição e medir durações**. Ela
vem do relógio físico de cada processo e não prova que um evento causou o
outro. O vetor prova: para cada `LIDER_ELEITO` o script acha o `NOVO_LIDER`
correspondente em cada outra agência e confere `comparar(...) == "ANTES"`. No
print `evidencias/sprint3/historico-lideranca.png`, os 5 reconhecimentos deram
`relacao=ANTES (OK, causal)`. Por exemplo,
`LIDER_ELEITO [0, 0, 2]` (agência 2) → `NOVO_LIDER [3, 0, 2]` (agência 0): o
vetor de quem reconheceu é ≥ ao do anúncio em todas as posições. Isso é a
regra 3 do relógio vetorial aplicada à mensagem COORDENADOR.

**2. "0.01 s sem líder" não é o tempo real de indisponibilidade**

Não. Esse número vai da **detecção** da queda até a nova eleição. O tempo real
sem líder começa na **queda** (20:24:17), e nenhum log registra esse instante:
a agência que caiu não consegue escrever "caí", e as outras só sabem que ela
caiu quando o heartbeat falha. O tempo real foi ~3,7 s (queda → detecção às
20:24:20.750). É um limite do que dá para observar de fora: o log mostra o que
cada processo **percebeu**, não o que de fato aconteceu.

**3. O vetor quando uma agência reinicia**

O relógio vive em memória e volta a zero. No print, os mandatos #1 e #3 da
Agência 2 foram eleitos com o **mesmo** vetor `[0, 0, 2]`, porque entre eles a
2 reiniciou. Um vetor que "anda para trás" quebra a suposição de que a posição
de cada processo só cresce. O script trata isso: ele detecta que a posição da
líder diminuiu e abre um novo mandato com o motivo "reiniciou". As outras
agências não são afetadas, porque o `max` da regra 3 mantém o valor antigo
delas para a posição 2. A solução definitiva seria persistir o relógio (e as
contas) em disco, assunto do Sprint 4 (containers com volume).

---

## Parte D - App Flutter e painel de liderança (seção 8.3)

**1. Como o app descobre e exibe a líder, inclusive no failover**

O app não recebe aviso das agências: ele faz **polling**. A cada 2 s ele
consulta `GET /bully/lider` das 3 agências em paralelo e classifica o cluster
em *estável*, *líder sem resposta*, *eleição em andamento* ou *fora do ar*. No
print `evidencias/sprint3/app-painel-failover.png`, derrubei a Agência 2 e o
histórico do app mostrou:

- 20:54:13, "Agencia 2 parou de responder";
- 20:54:13, "Lider 2 nao responde - aguardando o heartbeat das outras
  agencias" (a fase em que a 0 e a 1 ainda a reconhecem);
- 20:54:17, "FAILOVER: Agencia 2 -> Agencia 1".

A barra superior trocou para "Lider: Agencia 1" sem recarregar. O polling é
simples e não exige nada novo no backend. O custo são 3 requisições a cada 2 s
por aparelho e até 2 s de atraso. Com muitos usuários, o melhor seria um canal
de push: WebSocket, Server-Sent Events ou notificações.

**2. Por que as operações bancárias não vão para a líder**

Não, e de propósito. A líder é um papel de **coordenação**. As contas
continuam **particionadas**: a conta X só existe na agência `X % 3`, e é para
ela que o app manda depósito, saque e transferência, exatamente como o
frontend web. Se a líder fosse a "porta de entrada", ela teria de
encaminhar tudo, e virar líder mudaria o caminho de todas as requisições.
Consequência observada: quando a Agência 2 caiu, as contas da 0 e da 1
continuaram funcionando normalmente. Só as contas da própria agência 2 ficam
indisponíveis (e o app as trata como "offline", com fila).

**3. O que foi reaproveitado da API existente**

Tudo do fluxo bancário: `/auth/login` (JWT), `/contas`,
`/contas/{id}/depositar|sacar` e `/transferencias`, sem nenhuma mudança. A
camada `servicos/api.dart` tem o mesmo papel do `api/cliente.js` do frontend
web: escolhe a agência por `id % 3`, injeta o `Authorization: Bearer`, aplica
timeout e traduz os erros. O print `evidencias/sprint3/app-fluxo-bancario.png`
mostra a transferência da conta 0 (Agência 0) para a conta 1 (Agência 1)
devolvendo a mesma mensagem do backend do Sprint 2: "Transferencia publicada
para a agencia de destino (entrega assincrona)".

---

## Parte E - Sincronização offline-first no backend (seção 9.6)

**1. Como o relógio vetorial detecta o conflito de uma operação offline**

Cada conta guarda a sua **versão**, o vetor da última escrita, e o app guarda
essa versão junto do saldo em cache. A operação feita offline leva essa versão
como `vetorBase`, que é o **passado causal** dela: tudo o que o usuário tinha
visto quando decidiu fazer a operação. O servidor compara `vetorBase` com a
versão atual. Se forem **iguais**, nada aconteceu no meio. Se `vetorBase`
vier **antes**, existe pelo menos uma escrita que não está no passado da
operação, e a operação também não está no passado dela: as duas são
**concorrentes**.

No print `evidencias/sprint3/app-conflito-409.png`, o app conhecia
`[40, 16, 2]` e o servidor estava em `[41, 16, 2]`, por causa de um
`DEPOSITO 10` feito por outro cliente enquanto o app estava offline. A relação
deu `ANTES`, e o saque de 30 voltou **409** com o saldo do servidor (R$ 135,00)
e a escrita concorrente listada.

**2. Por que não "a última escrita vence" pela hora do aparelho**

Porque a hora do celular não é confiável (pode estar errada ou ter sido
ajustada) e porque o "vencedor" **apaga** a outra escrita em silêncio. Num
banco, isso significa aplicar um saque que o usuário aprovou olhando para um
saldo que já não existe, ou perder um depósito. O vetor não depende do relógio
físico: ele diz com certeza se uma escrita viu a outra. Quando não viu, o
servidor não escolhe por conta própria. Ele devolve o conflito com contexto
para o usuário decidir. A exceção é a funcionalidade adicional: um depósito é
comutativo e nunca invalida as outras escritas, então pode ser mesclado sem
perguntar.

**3. Limites dessa detecção na nossa arquitetura**

- Como cada conta vive numa **única** agência, as versões de uma conta são
  totalmente ordenadas entre si (vêm do mesmo processo). Na prática, a relação
  é `IGUAIS` ou `ANTES`. `CONCORRENTES` só aparece se a agência **reiniciou**
  (vetor zerado), e aí a base do app não vale mais: também é 409. Testei com
  uma base `[99, 0, 0]` e voltou 409 `CONCORRENTES`.
- A verificação e a aplicação precisam ser atômicas: um crédito via RabbitMQ
  no meio mudaria a versão. Por isso há a trava `trava_contas`.
- Se a resposta se perder, o app reenvia. A `idOperacao` torna o endpoint
  idempotente (`JA_APLICADA`) e evita aplicar duas vezes.

---

## Parte F - App em modo offline-first (seção 10.3)

**1. UI otimista enquanto offline e rollback no conflito**

A **UI otimista** mostra o saldo como se as operações da fila já tivessem sido
aplicadas, deixando claro o que ainda não foi confirmado. No print
`evidencias/sprint3/app-offline-fila.png`, o saldo é R$ 125,00, com
"Confirmado no servidor: R$ 100,00 · pendente: +R$ 25,00" (depósito de 40 e
saque de 15 "Aguardando conexao"). Ao reconectar, a fila foi enviada em ordem
e as duas viraram `APLICADA`. Quando dá conflito, o otimismo é **desfeito**: no
print `evidencias/sprint3/app-conflito-rollback.png`, o saque de 30 ficou
marcado como conflito "(fora do saldo)" e o saldo voltou a ser o do servidor.
O 409 não fica escondido: aparecem um aviso vermelho, uma faixa em todas as
abas e o cartão com os detalhes, e a decisão (*Reaplicar* ou *Descartar*) fica
com o usuário.

**2. Por que só depósito e saque funcionam offline**

Depósito e saque mexem só na própria conta: se derem conflito, basta desfazer
o efeito na tela. A transferência tira dinheiro para **outra agência**, via
RabbitMQ. Se ela fosse "otimista" e depois falhasse, o app teria mostrado
como certo um crédito na conta de outra pessoa, e não há como desfazer isso do
lado do app. Em vez de prometer algo que talvez não se confirme, o app avisa
que transferência e criação de conta exigem conexão. Uma transferência offline
de verdade precisaria de uma transação distribuída com compensação: o Saga do
Sprint 4.

**3. Que consistência o modo offline-first oferece**

**Consistência eventual**. Enquanto está offline, o app e o servidor divergem:
cada um aceita escritas sem consultar o outro. É a troca do teorema CAP: o
app prioriza **disponibilidade** (o usuário continua operando) sobre
consistência imediata. Depois da sincronização, os dois convergem. No print
`evidencias/sprint3/funcionalidade-adicional.png`, o depósito offline de 20 e
o saque concorrente de 10 resultaram no mesmo saldo nos dois lados. O relógio
vetorial é o que torna essa convergência **segura**: ele separa "aplicar sem
risco" (iguais, ou depósito comutativo) de "precisa de decisão humana" (saque
concorrente), em vez de sobrescrever às cegas.

---

# Sprint 2 - Mensageria (Pub/Sub) + Relógio vetorial

**Aluna:** Lara Carvalho
**Linguagem:** Python (FastAPI), mesma do Sprint 1. Cliente RabbitMQ: `pika`.
**Broker:** RabbitMQ 4.3 gerenciado no CloudAMQP (plano Little Lemur, região
AWS SA-East-1 / São Paulo).

## Nota de transparência - uso de IA (Sprint 2)

Usei o **Claude (Anthropic)** como apoio para adaptar a arquitetura de
mensageria do roteiro (Node/amqplib) para Python/pika, revisar o código e
estruturar esta documentação. Testei tudo contra a minha instância real do
RabbitMQ, e cada trecho entregue é passível de explicação e defesa por mim.

## O que mudou em relação ao Sprint 1

| Peça | Sprint 1 | Sprint 2 |
|---|---|---|
| Crédito entre agências | `POST /contas/{id}/creditar-remoto` (REST síncrono, token `interno`) | mensagem `agencia.<id>.creditar` na exchange `iceibank.eventos` |
| Relógio lógico | Lamport (`int`) | vetorial (`list[int]`, 3 posições) |
| Resposta 200 de `/transferencias` entre agências | "crédito já aplicado no destino" | "mensagem aceita pelo broker" (crédito assíncrono) |
| Destino fora do ar | HTTP 502, débito "pendurado" | 200; mensagem retida na fila durável até a agência voltar |

Arquivos principais: `agencia/src/services/relogio_vetorial.py`,
`agencia/src/services/mensageria.py`,
`agencia/src/controllers/transferencias_controller.py` (publicação e
`processar_credito_remoto`), `agencia/src/main.py` (consumidor iniciado no
`lifespan`, em thread própria) e `agencia/mesclar_logs.py`.

**Topologia no RabbitMQ:** exchange `iceibank.eventos` (`topic`, durável);
filas duráveis `fila-agencia-0/1/2`, cada uma ligada por
`agencia.<id>.creditar`; mensagens publicadas com `delivery_mode=2`
(persistentes). Decisões além do exemplo do roteiro:

- **Toda agência declara as 3 filas** ao conectar, não só a própria. Sem isso,
  uma transferência para uma agência que *nunca* subiu seria descartada pela
  exchange (nenhuma fila ligada àquela routing key).
- **Publisher confirms + `mandatory=True`:** `publicar()` só retorna depois que o
  broker confirma que gravou a mensagem numa fila. Se falhar, o débito é
  desfeito (`TRANSFERENCIA_DESFEITA`) e a API responde 503. Aqui *dá* para
  desfazer, porque sabemos com certeza que nenhum crédito vai acontecer.
- **Ack só depois de processar** e `prefetch_count=1`: se a agência cair no meio
  do processamento, o RabbitMQ entrega a mensagem de novo.
- **`pika` não é thread-safe:** o publicador usa uma conexão protegida por lock
  (rotas síncronas do FastAPI rodam num threadpool), e o consumidor tem conexão
  própria numa thread daemon que se reconecta sozinha.
- O envio virou um evento explícito no log, `TRANSFERENCIA_PUBLICADA` (vetor de
  `ao_enviar()`), separado do `TRANSFERENCIA_DEBITO` (vetor de
  `evento_local()`).

---

## Funcionalidade adicional (seção 2.1) - Dead-letter queue com reprocessamento

**O que faz:** um crédito remoto que não pode ser aplicado (conta de destino
inexistente, mensagem malformada) não é mais confirmado e esquecido. O
consumidor o rejeita (`basic_nack(requeue=False)`) e o RabbitMQ o move para a
dead-letter queue da agência:

- exchange `iceibank.dlx` (`direct`, durável) e filas `fila-agencia-<id>.dlq`;
- cada `fila-agencia-<id>` é declarada com o argumento
  `x-dead-letter-exchange = iceibank.dlx`, e a routing key original é mantida;
- o broker anexa o cabeçalho `x-death` (motivo `rejected`, fila de origem,
  quantas vezes, quando).

Dois endpoints novos, protegidos por JWT:

- `GET /mensagens-mortas?limite=N` lista a DLQ da agência **sem consumir**
  (`basic_get` sem ack; ao fechar o canal as mensagens voltam para a fila),
  mostrando o conteúdo e o resumo do `x-death`;
- `POST /mensagens-mortas/reprocessar` republica cada mensagem da DLQ na fila
  principal (com confirmação do broker) e só então a remove da DLQ. O
  consumidor tenta aplicá-la de novo. Registra `DLQ_REPROCESSADA` no log.

Código: `agencia/src/services/mensageria.py` (topologia, `listar_mortas`,
`reprocessar_mortas`), `agencia/src/controllers/mensagens_mortas_controller.py`
e as rotas em `agencia/src/rotas.py`.

**Por que escolhi:** ela ataca diretamente o problema que a Parte C expõe. No
teste de resiliência, o crédito chegava à Agência 1 depois do reinício, não
encontrava a conta e simplesmente sumia (era confirmado com ack e virava só uma
linha `CREDITO_REMOTO_FALHOU` no log). Com a DLQ, o dinheiro deixa de "evaporar":
fica visível e recuperável. Observado no teste: depois de recriar a conta 1,
`POST /mensagens-mortas/reprocessar` respondeu `"reprocessadas": 1`, a conta
passou a ter saldo 20 e a DLQ esvaziou. A DLQ não substitui uma compensação
(Saga, Sprint 4): ela só garante que a falha não seja silenciosa.

**Evidência:** `evidencias/sprint2/funcionalidade-adicional.png`.

---

## Parte B - Relógio vetorial (seção 6.4)

**1. Com 3 agências o vetor tem 3 posições. Se o sistema crescesse para 10
agências, o que aconteceria com o tamanho de cada vetor anexado a cada
mensagem? Isso é um problema?**

O vetor cresce **linearmente com o número de processos**: com 10 agências, cada
mensagem carrega 10 inteiros em vez de 3, e cada evento no log também guarda 10.
Para 10 agências isso **não é um problema**: são dezenas de bytes num JSON que
já tem `idMensagem`, valores etc. O custo de comparar dois vetores também é
O(N), desprezível nessa escala.

Vira problema quando N é grande ou muda o tempo todo: com milhares de processos
(ex.: cada cliente ou cada réplica sendo um "processo"), o vetor passa a
dominar o tamanho da mensagem e do log. Além disso, o vetor de tamanho fixo
supõe que o conjunto de agências é conhecido de antemão. No código,
`NUMERO_AGENCIAS = 3` está fixo, e `ao_receber` rejeita vetores de outro
tamanho. Adicionar uma agência exigiria migrar todos os vetores. Alternativas
na literatura: vetores esparsos/dicionário `{id: contador}` (só os processos
com quem houve interação), *version vectors* por réplica de dado em vez de por
processo, *dotted version vectors* e *interval tree clocks* (para membros
dinâmicos).

**2. Dado V1 = [3, 1, 0] e V2 = [3, 2, 0]: qual aconteceu primeiro, ou são
concorrentes?**

**V1 aconteceu antes de V2** (V1 → V2). Posição a posição:

- posição 0: 3 ≤ 3
- posição 1: 1 ≤ 2 (estritamente menor)
- posição 2: 0 ≤ 0

Todas as posições de V1 são ≤ às de V2 e os vetores são diferentes, então V1 <
V2. Interpretação: quem gerou V2 já "conhecia" tudo o que V1 conhecia, mais um
evento a mais da agência 1. (Conferido em `verificar_vetorial.py`:
`comparar([3,1,0], [3,2,0]) == "ANTES"`.)

**3. Dado V1 = [3, 1, 0] e V2 = [1, 3, 0]: qual aconteceu primeiro, ou são
concorrentes?**

**São concorrentes.** Posição a posição:

- posição 0: 3 > 1, então V1 **não** é ≤ V2
- posição 1: 1 < 3, então V2 **não** é ≤ V1
- posição 2: 0 = 0

Nenhum vetor domina o outro: V1 viu mais eventos da agência 0 do que V2 conhecia,
e V2 viu mais eventos da agência 1 do que V1 conhecia. Nenhum dos dois pode ter
influenciado o outro. (Também em `verificar_vetorial.py`:
`comparar([3,1,0], [1,3,0]) == "CONCORRENTES"`.)

---

## Parte C - Publish/Subscribe entre agências (seção 7.5)

**1. No passo 4 da tarefa, o que aconteceu exatamente quando a Agência 1 voltou?
Se a mensagem "sumiu", isso foi porque a mensageria falhou, ou por outro
motivo?**

Sequência observada (`evidencias/sprint2/resiliencia-fila.png`):

1. Com a Agência 1 no ar, criei a conta 1 e recebi um primeiro crédito de 30
   (`TRANSFERENCIA_CREDITO_REMOTO`, vetor `[3, 2, 0]`).
2. Derrubei a Agência 1. Transferi 20 da conta 0 para a conta 1: a Agência 0
   respondeu **HTTP 200** ("Transferencia publicada... entrega assincrona"),
   debitou a conta 0 (saldo 70 → 50) e publicou com vetor `[5, 0, 0]`. No
   RabbitMQ Manager, `fila-agencia-1` ficou com **1 mensagem** retida.
3. Subi a Agência 1 de novo. Assim que o consumidor conectou
   (`[mensageria] consumindo fila-agencia-1`), a mensagem foi entregue
   **na hora**, e o log registrou:
   `[Vetor [5, 1, 0]] CREDITO_REMOTO_FALHOU {... 'idConta': 1, 'valor': 20.0, 'motivo': 'conta nao encontrada'}`.

Portanto **a mensageria não falhou**: a mensagem sobreviveu à queda da agência e
foi entregue exatamente uma vez quando ela voltou. O crédito não foi aplicado
por **outro motivo**: as contas vivem só em memória (`estado.contas`), e o
reinício apagou a conta 1. A mensagem chegou, mas não havia onde aplicar o
valor. O vetor `[5, 1, 0]` mostra a regra 3 funcionando: máximo com `[5, 0, 0]`
recebido e a própria posição incrementada a partir de 0, porque o relógio
também foi zerado no reinício.

Sem a funcionalidade adicional, o comportamento do roteiro é exatamente esse: a
mensagem é confirmada (ack) e o valor desaparece. Com a DLQ, ela foi para
`fila-agencia-1.dlq` e, depois de recriar a conta, o reprocessamento creditou os
20.

**2. Compare com o Sprint 1 (REST direto): o que melhorou e o que continua sendo
um problema em aberto?**

**Melhorou:**

- **Desacoplamento temporal:** a origem não precisa que o destino esteja no ar.
  No Sprint 1 a mesma situação dava HTTP 502 imediatamente
  (`TRANSFERENCIA_FALHOU`), com o débito já aplicado. Agora a mensagem fica
  retida e é entregue quando o destino volta.
- **A mensagem não se perde no caminho:** fila e exchange duráveis, mensagem
  persistente, publisher confirms e ack só depois de processar.
- **Desacoplamento de endereço:** a origem não conhece mais a URL da outra
  agência, só a routing key.

**Continua em aberto** ("a mensagem não se perde" ≠ "o sistema está correto"):

- **O estado não é durável.** A fila guardou a mensagem, mas a agência perdeu a
  conta. Durabilidade só no broker não basta: o destinatário também precisa
  persistir o estado (banco/disco).
- **Não há atomicidade entre débito e crédito.** O débito na Agência 0 é
  definitivo e ninguém o compensa quando o crédito falha. Entre a publicação e o
  consumo, o dinheiro "não está em lugar nenhum". O sistema fica
  inconsistente, agora de forma silenciosa. A DLQ deixa a falha visível, mas o
  estorno automático precisa de uma Saga (Sprint 4).
- **A resposta 200 perdeu força.** Ela diz "publicado", não "creditado". O
  cliente não tem confirmação de que a transferência terminou (seria a opção
  "confirmação de entrega" da seção 2.1).
- **Entrega *at-least-once*.** Se a agência cair depois de aplicar o crédito e
  antes do ack, a mensagem volta e seria creditada duas vezes. Falta
  idempotência (ex.: guardar os `idMensagem` já aplicados, de forma persistente).
- **O próprio relógio vetorial reinicia.** Observado no teste: depois do
  reinício, a Agência 1 voltou com o vetor zerado. O crédito `[3, 2, 0]` (antes
  da queda) e a falha `[5, 1, 0]` (depois) ficam **concorrentes** na comparação,
  porque 2 > 1 na posição 1, embora tenham acontecido em sequência no mesmo
  processo. Para o relógio continuar válido entre reinícios, o vetor também
  precisaria ser persistido (ou a agência voltar como um "novo processo").

**3. O consumidor processa créditos sem verificar JWT. Isso é um problema de
segurança?**

No meu ambiente de desenvolvimento, **sim, é um ponto fraco**, mas o JWT não
seria a ferramenta certa para resolvê-lo. A fronteira de confiança mudou: no
Sprint 1, quem quisesse creditar precisava passar pela API HTTP (por isso o
token `interno`). Agora, quem consegue **publicar na exchange** consegue
creditar qualquer conta de qualquer agência, sem passar pelo FastAPI.

Hoje, quem consegue publicar é **qualquer pessoa que tenha a AMQP URL** da minha
instância CloudAMQP. Ela contém usuário e senha, e as 3 agências usam o mesmo
usuário, com permissão total no vhost (configurar, escrever e ler em tudo).
Essa URL fica em `agencia/.env.local`, que não vai para o Git, mas qualquer
vazamento dela (print, terminal compartilhado, chat) permitiria forjar uma
mensagem `{"idConta": 1, "valor": 1000000, ...}`. O consumidor valida o
**formato** (Pydantic, `MensagemCredito`), mas não a **origem**: o campo
`origemAgencia` é só um número que o publicador escolhe.

Mitigações, da mais simples à mais forte:

1. Tratar a URL como segredo e rotacioná-la se vazar (o painel do CloudAMQP
   permite).
2. **Um usuário do RabbitMQ por agência**, com permissões mínimas: a agência N
   só lê `fila-agencia-N` e só escreve na exchange `iceibank.eventos`.
3. Usar a propriedade `user_id` da mensagem: o RabbitMQ **valida** que ela é
   igual ao usuário da conexão. O consumidor passaria a saber, com garantia do
   broker, qual agência publicou, e poderia conferir com `origemAgencia`.
4. **Assinar o conteúdo** (HMAC ou um JWT dentro da mensagem, com segredo por
   agência), para que nem quem tem acesso ao broker consiga forjar créditos.

TLS já existe (`amqps://`), então ninguém lê nem altera mensagens no caminho
até o CloudAMQP.

---

## Parte D - Linha do tempo causal (seção 8.3)

**1. O que exatamente, no relógio vetorial, torna possível a comparação
confiável que o Lamport não permitia?**

O vetor guarda **um contador por processo**. A posição `i` do vetor de um evento
diz *quantos eventos da agência `i` aquele evento "conhece"* (direta ou
indiretamente, via mensagens). Com isso vale a **condição forte de relógio**:

> a → b  **se e somente se**  V(a) < V(b)  (≤ em todas as posições e diferente)

No Lamport só vale a ida (a → b ⇒ L(a) < L(b)). Como tudo fica achatado num
único número, L(a) < L(b) pode ser causalidade ou coincidência, e não há como
saber. No vetor, se nenhum domina o outro, isso **prova** que nenhum dos dois
eventos "ouviu falar" do outro: são concorrentes. A informação perdida pelo
Lamport (de *qual* processo veio cada parte da história) é exatamente o que o
vetor preserva. O preço é o tamanho: N inteiros em vez de 1.

**2. Encontre, no seu teste, um par classificado como concorrente. Faz sentido?**

Da saída do `mesclar_logs.py` (`evidencias/sprint2/linha-do-tempo-causal.png`):

```
[agencia-1] CRIAR_CONTA [0, 1, 0]  ||  [agencia-2] CRIAR_CONTA [0, 0, 1]
```

Faz sentido. As duas contas foram criadas **em paralelo** (três requisições
disparadas ao mesmo tempo, uma por agência), cada uma por uma requisição HTTP
independente. A Agência 1 e a Agência 2 nunca trocaram mensagem nenhuma (todas
as transferências do teste foram da Agência 0 para a 1). O vetor da Agência 1
tem 0 na posição 2, e o da Agência 2 tem 0 na posição 1: nenhum sabe da
existência do outro evento. Não há como a criação da conta 1 ter causado a da
conta 2, nem o contrário. A ordem de hora de parede entre eles (`18:28:06.327` × `18:28:06.352`)
é só um acaso de agendamento.

Outro par que também aparece e mostra a diferença para a hora de parede:
`[agencia-0] TRANSFERENCIA_DEBITO [2, 0, 0]  ||  [agencia-2] CRIAR_CONTA [0, 0, 1]`.
O débito aconteceu depois na hora de parede, mas é concorrente com a criação da
conta 2, que não participou da transferência.

O contraponto causal está na última seção da mesma saída:
`TRANSFERENCIA_PUBLICADA [3, 0, 0] -> TRANSFERENCIA_CREDITO_REMOTO [3, 2, 0]
relacao=ANTES`. O débito `[2, 0, 0]` e o crédito `[3, 2, 0]` **não** aparecem
na lista de concorrentes, porque `[2,0,0] ≤ [3,2,0]`.

**3. O algoritmo é O(n²). Seria um problema com milhões de eventos? Como tornar
mais escalável?**

Sim. Com n = 10⁶ eventos são ~5 × 10¹¹ comparações de vetor, inviável. E a
saída também é quadrática: a maioria dos pares entre agências independentes é
concorrente. No meu teste, com só 12 eventos, já foram 18 pares. Ideias:

- **Perguntar algo mais útil do que "todos os pares".** Na prática interessa a
  concorrência entre eventos que **conflitam**, por exemplo operações sobre a
  *mesma conta*. Agrupar por conta e comparar só dentro do grupo reduz
  drasticamente o n de cada comparação.
- **Explorar a monotonicidade dentro de cada agência.** Os eventos de uma
  agência têm vetores crescentes (a própria posição sempre aumenta). Para um
  evento `e` da agência A e a sequência da agência B, os eventos de B que vêm
  *antes* de `e` formam um prefixo, e os que vêm *depois*, um sufixo. Busca
  binária acha as duas fronteiras, e o que fica no meio é concorrente com `e`.
  Isso dá O(n log n) para *contar* os pares (listá-los continua proporcional à
  saída).
- **Janelas de tempo / processamento em fluxo.** Comparar só eventos próximos,
  já que pares muito distantes quase sempre estão ligados por alguma cadeia de
  mensagens, e processar incrementalmente conforme os eventos chegam, em vez de
  em lote.
- **Paralelizar/distribuir** (as comparações são independentes; map-reduce por
  partição) e **ordenar pela soma do vetor**: se a → b então soma(V(a)) <
  soma(V(b)), o que permite podar candidatos.

---

# Sprint 1 - REST/MVC + Relógio de Lamport

**Alunos:** Lara Carvalho · Allan Mateus
**Linguagem escolhida:** Python (FastAPI) - mantida do Sprint 1 ao 4.

---

## Nota de transparência - uso de IA

Este projeto utilizou o **Claude (Anthropic)** como apoio para: estruturação do
repositório, adaptação do código de referência (que o roteiro fornece em
Node.js) para Python/FastAPI, redação desta documentação e revisão de código.
Todo trecho entregue foi lido, compreendido e é passível de explicação e defesa
pelos autores.

---

## Funcionalidade adicional (seção 2.1)

**Funcionalidade escolhida:** Histórico de transações por conta.

**O que faz:** novo endpoint `GET /contas/{id}/historico?limite=N` (protegido por
JWT). Lê o log de eventos da agência (`data/eventos-agencia-<id>.jsonl`), filtra
os eventos que envolvem aquela conta - olhando os campos `id`, `idConta`,
`idOrigem` e `idDestino` dentro de `detalhes` -, ordena por timestamp de Lamport
e devolve os `N` mais recentes (padrão 20, teto 500). A resposta traz
`total` (quantos eventos a conta tem no total) e a lista `eventos`. Cobre
criação, depósitos, saques e as duas pontas de transferência (débito, crédito,
crédito remoto e falha). Conta inexistente na agência → 404; `limite` fora de
1..500 → 422.

Código: `agencia/src/controllers/historico_controller.py` +
rota em `agencia/src/rotas.py`.

**Por que escolhemos:** é comportamento novo e observável (um endpoint que não
existia, com regra própria e parâmetro de consulta), encaixa direto no que o
sprint já produz (o log de eventos com Lamport) e é a base natural de um extrato
bancário - algo que os próximos sprints vão reaproveitar. Também exercita a
leitura do mesmo log que o `mesclar_logs.py` usa, reforçando a Parte E.

**Evidência:** `evidencias/sprint1/funcionalidade-adicional.png`
(gerar com `evidencias/sprint1/demos/08-historico.sh`).

---

## Parte B - Relógio de Lamport (seção 6.4)

**1. Por que o relógio de Lamport usa `max(contador_local, timestampRecebido) + 1`
ao receber uma mensagem, em vez de adotar o timestamp recebido diretamente?**

Porque o relógio precisa satisfazer duas propriedades ao mesmo tempo, e adotar o
timestamp recebido "cru" quebra pelo menos uma delas:

- **Monotonicidade (nunca retroceder).** Se o timestamp recebido for *menor* que
  o contador local (a outra agência estava atrasada), adotá-lo faria o relógio
  andar para trás. Eventos futuros ganhariam timestamps menores que eventos
  passados, e poderiam surgir timestamps repetidos. O `max` garante que o
  contador fica **pelo menos igual** ao que já era.
- **Causalidade estrita entre envio e recebimento.** O evento "receber" acontece
  *depois* do evento "enviar" da outra agência. Se adotássemos o timestamp
  recebido diretamente (caso ele fosse maior), "receber" ficaria com o **mesmo**
  valor de "enviar", sugerindo simultaneidade. O `+ 1` força
  `ts(enviar) < ts(receber)` e também `ts(último evento local) < ts(receber)`,
  preservando a relação "aconteceu antes".

Em resumo: `max(...)` impede retrocesso; `+ 1` garante que o recebimento é
estritamente posterior tanto ao último evento local quanto ao envio remoto.

**2. Se a Agência 0 está no evento de contador 10 e recebe uma mensagem com
timestamp 3 (de uma agência mais "atrasada"), qual o novo valor do contador da
Agência 0? O que isso implica sobre agências que processam muitos eventos
rapidamente versus agências mais lentas?**

`max(10, 3) + 1 = **11**`. A mensagem "atrasada" não puxa o relógio da Agência 0
para trás; ela apenas continua avançando (10 → 11). Isso está verificado em
`agencia/verificar_lamport.py` (`cenario_pergunta_6_4_2`).

Implicações:

- O relógio de cada agência avança no ritmo dos **próprios** eventos. Uma agência
  que processa muita coisa terá contador alto; uma agência ociosa terá contador
  baixo.
- Quando a agência lenta manda mensagem para a rápida, quase nada muda (a rápida
  já está à frente, faz só `+1`). Quando a rápida manda para a lenta, a lenta
  **salta** para perto do valor da rápida.
- Logo, o valor de Lamport **não** mede "quantidade de trabalho" nem "tempo", e a
  diferença numérica entre dois timestamps não significa nada além de ordem. Só a
  ordem relativa importa - e, mesmo assim, apenas para eventos causalmente
  ligados.

---

## Parte D - Transferências (seção 8.3)

**1. No trecho `agenciaDestino === idAgencia`, por que a transferência local não
precisa da lógica de `aoEnviar()`/`aoReceber()` do relógio de Lamport, enquanto a
transferência entre agências precisa?**

As regras 2 e 3 de Lamport (`ao_enviar` / `ao_receber`) só existem para ordenar
um evento de **um processo** em relação a um evento de **outro processo** - ou
seja, quando há troca de mensagem entre processos que têm contadores
independentes.

- **Transferência local:** débito e crédito acontecem no **mesmo processo** (a
  mesma agência, o mesmo contador). São dois eventos locais consecutivos -
  `evento_local()` para o débito, `evento_local()` para o crédito. O próprio
  incremento sequencial já garante `ts(débito) < ts(crédito)`. Nenhuma mensagem
  cruza a fronteira de processo, então não há timestamp externo para reconciliar.
- **Transferência entre agências:** o crédito acontece em **outro processo**, com
  outro contador que evoluiu de forma independente. A origem chama `ao_enviar()`
  (regra 2) para carimbar a mensagem com seu contador; o destino chama
  `ao_receber(ts)` (regra 3): `max(contador_local, ts) + 1`. Sem isso, o crédito
  remoto poderia ganhar um timestamp **menor** que o do débito que o causou,
  quebrando a relação causal "o débito aconteceu antes do crédito".

Isto aparece no `demos/02-transferencia-entre-agencias.sh`: a Ag0 debita em
`ts=2` e envia com `ts=3`; a Ag1, que estava em `ts=1`, recebe e registra o
crédito remoto em `ts = max(1, 3) + 1 = 4`.

**2. Reproduza a falha conhecida e observe o saldo da conta de origem depois do
erro. Ele foi revertido? O que isso significa em termos de consistência do
sistema bancário?**

**Não foi revertido.** No teste (`demos/03-falha-conhecida.sh`), a conta 0 foi de
**100 para 75** e ficou em 75, mesmo com a transferência retornando **HTTP 502** e
a conta 1 nunca tendo sido creditada. Os R$ 25 "desapareceram": não estão mais na
origem e nunca chegaram ao destino.

Em termos de consistência, o sistema violou:

- a **atomicidade** da operação (uma transferência deveria ser tudo-ou-nada);
- a **conservação do dinheiro total** - invariante do domínio bancário: numa
  transferência, a soma dos saldos deveria permanecer constante.

O sistema não corrompeu **silenciosamente** - ele gravou o evento
`TRANSFERENCIA_FALHOU` no log -, mas **registrar não é reparar**. Esse é
exatamente o problema que o Sprint 4 resolve.

**3. Pensando à frente para o Sprint 4: cite, em alto nível, duas formas
possíveis de corrigir esse problema.**

1. **Commit em duas fases (2PC).** Um coordenador (a agência de origem ou um
   serviço à parte) primeiro pergunta a todas as partes se conseguem executar
   (fase *prepare*): a origem **reserva** os R$ 25 sem efetivar, o destino
   confirma que a conta existe e pode receber. Só se **todas** responderem "sim"
   o coordenador manda *commit* e cada parte efetiva; se qualquer uma falhar ou
   não responder, manda *abort* e todas desfazem. O débito só se torna definitivo
   quando o crédito já está garantido.
2. **Saga com compensação.** A transferência vira uma sequência de passos locais,
   cada um com uma ação compensatória. Passo 1: debitar a origem (compensação:
   creditar de volta). Passo 2: creditar o destino. Se o passo 2 falhar, a saga
   dispara a compensação do passo 1 (estorna o débito), devolvendo o sistema a um
   estado consistente. Não dá isolamento como o 2PC, mas não trava recursos
   esperando e tolera melhor agências lentas ou instáveis.

*(Variante mais simples: tornar `creditar-remoto` idempotente e a origem
re-tentar em background até receber o ACK do destino, mantendo o débito como
"pendente" e só o consolidando depois - na prática, uma Saga com retry.)*

---

## Parte E - Linha do tempo unificada (seção 10.3)

**1. O relógio de Lamport garante que, se A aconteceu antes de B causalmente,
`timestamp(A) < timestamp(B)`. Ele não garante a volta. O que isso significa na
prática quando você vê dois eventos com timestamps diferentes na linha do tempo,
mas sem saber se um realmente influenciou o outro?**

Significa que a ordem numérica dos timestamps **não é prova de causalidade**.
Vendo `ts(A) < ts(B)`, há duas situações que o relógio de Lamport **não
distingue**:

- A de fato aconteceu antes de B e pode tê-lo influenciado (relação causal); ou
- A e B são **concorrentes** (nenhum influenciou o outro), e o `<` é só efeito de
  como os contadores avançaram - se as mensagens tivessem trafegado noutra ordem,
  esse `<` poderia até se inverter.

Ou seja, `ts(A) < ts(B)` autoriza dizer "B não aconteceu-antes de A", mas **não**
autoriza dizer "A causou B". Para eventos sem ligação causal, quem ficou com o
número menor é arbitrário.

**2. O relógio de Lamport, sozinho, seria suficiente para um sistema que precisa
distinguir com certeza "A e B são concorrentes" de "A aconteceu antes de B"? Por
que isso motiva o relógio vetorial do Sprint 2?**

Não seria suficiente. Com **um único inteiro por processo**, dado `ts(A) < ts(B)`
não há como saber se existe um caminho causal de A até B ou se são concorrentes;
e um empate `ts(A) == ts(B)` entre processos diferentes indica concorrência, mas
a **ausência** de empate não indica causalidade. O relógio de Lamport comprime
todo o histórico causal num número e **perde informação**.

O **relógio vetorial** guarda um contador por processo (um vetor). Comparando os
vetores de A e B decide-se com exatidão: se `V(A) < V(B)` em todas as
componentes, então A → B (causal); se nem `V(A) ≤ V(B)` nem `V(B) ≤ V(A)`, então
A e B são concorrentes. É essa capacidade de **detectar concorrência com
certeza** que o Sprint 2 acrescenta.

**Observação do passo 3 da tarefa (execução de `demos/04-linha-do-tempo.sh`):**

A linha do tempo mesclada trouxe vários timestamps de Lamport repetidos, vindos
de agências diferentes (os valores de `horaParede` abaixo variam a cada
execução - estes são de uma execução real):

| Lamport | Eventos (agências diferentes) | Relação |
|---|---|---|
| 1 | `CRIAR_CONTA` em agencia-0, agencia-1 e agencia-2 | concorrentes |
| 2 | `DEPOSITO` em agencia-0, agencia-1 e agencia-2 | concorrentes |
| 3 | `TRANSFERENCIA_DEBITO` (agencia-0) e `SAQUE` (agencia-2) | concorrentes |

Nenhum desses pares é causalmente relacionado: criar a conta 1 na agencia-1 não
depende de criar a conta 0 na agencia-0, o saque na agencia-2 não depende do
débito na agencia-0. São operações independentes que por acaso caíram no mesmo
ponto do contador de cada agência.

**A ordem por `horaParede` NÃO coincide com a ordem da linha do tempo:**

- No `[Lamport 3]`, o `TRANSFERENCIA_DEBITO` da agencia-0 tem `horaParede`
  `...930780` e o `SAQUE` da agencia-2 tem `...950166`: os dois compartilham o
  timestamp de Lamport 3, mesmo tendo acontecido em instantes físicos
  diferentes - são concorrentes.
- O evento `[Lamport 5]` (`TRANSFERENCIA_CREDITO_REMOTO` na agencia-1,
  `horaParede ...943366`) aparece na lista **depois** do `[Lamport 3]` `SAQUE` da
  agencia-2 (`horaParede ...950166`), mas pelo relógio **físico** o evento de
  Lamport 5 aconteceu **antes**. Isso **não é um erro**: os dois são
  concorrentes, então nenhuma das duas ordens é "a certa". O relógio de Lamport
  só se compromete a respeitar a ordem de eventos **causalmente ligados** - por
  exemplo, o `TRANSFERENCIA_DEBITO` de Lamport 3 (agencia-0) vem antes do
  `TRANSFERENCIA_CREDITO_REMOTO` de Lamport 5 (agencia-1), que é o seu efeito
  direto.

---

## Parte F - Autenticação JWT (seção 11.3)

### Justificativas de design

**Formato das credenciais escolhido e por quê:**

**Usuário + senha** (os integrantes: `lara` e `allan`). É o modelo mais familiar
e suficiente para o escopo. Como não há cadastro nem banco de dados neste sprint,
o store de usuários é fixo em memória (`agencia/src/seguranca.py`), mas as senhas
**não** ficam em texto puro: cada uma é guardada como hash
**PBKDF2-HMAC-SHA256** com 200 000 iterações e um **salt aleatório por usuário**,
e a verificação usa comparação em tempo constante (`hmac.compare_digest`).
Usuário inexistente ainda gasta o tempo de um hash, para não virar um oráculo de
timing. Em produção, esse store viria de um banco e o algoritmo seria bcrypt ou
argon2.

Não escolhemos "id de conta + senha" porque um mesmo aluno pode ter várias
contas (inclusive em agências diferentes): quem se autentica é a **pessoa**, não
a conta.

**A chamada interna agência-a-agência (`creditar-remoto`) carrega token ou é
tratada de forma diferente? Justificativa:**

É tratada **de forma diferente**. O endpoint `creditar-remoto` exige um JWT de
**escopo `"interno"`**, emitido pela própria agência de origem
(`sub = "agencia-<id>"`), com validade curta (30 s) e assinado com o mesmo
segredo. A dependency `requer_token_interno` rejeita (403) um token de usuário
comum nesse endpoint.

Não repassamos o token do usuário final por três motivos:

1. A chamada é **máquina-a-máquina**; não há um "usuário" a ser representado ali
   - quem age é a agência.
2. Repassar o token do usuário **espalharia a credencial** dele para além do
   necessário (mais superfície de vazamento) e **acoplaria** o sucesso de uma
   operação interna ao tempo de vida da sessão do usuário (o token poderia
   expirar no meio de uma transferência multi-salto).
3. Um escopo dedicado deixa a **fronteira de confiança explícita**: o
   `creditar-remoto` sabe que só aceita chamadas de outra agência.

Alternativa também aceitável: deixar `creditar-remoto` sem autenticação,
assumindo que as agências ficam numa rede isolada. Preferimos a autenticação
explícita para não depender dessa suposição de topologia.

### Questões

**1. Qual a diferença entre autenticação e autorização? Sua implementação
verifica só uma das duas, ou as duas? Um usuário autenticado consegue sacar de
uma conta que não é dele?**

**Autenticação** é provar *quem você é* (aqui: apresentar usuário + senha no
`/auth/login` e receber um token; depois, cada requisição prova a identidade pela
assinatura do token). **Autorização** é decidir se essa identidade *pode* fazer
aquela ação sobre aquele recurso.

Nossa implementação faz **essencialmente só autenticação**: qualquer token
válido pode operar qualquer conta da agência. Não há vínculo entre o `sub` do
token e o dono da conta. Então **sim** - um usuário autenticado (ex.: `allan`)
consegue sacar da conta da `lara`, porque não existe checagem de autorização por
recurso. A única exceção de "autorização" na implementação é o `creditar-remoto`,
que exige escopo `interno`. Corrigir o resto exigiria guardar o dono de cada
conta e comparar com o `sub` do token antes de cada operação (fica como melhoria
futura).

**2. Por que o servidor não precisa consultar um banco de dados para validar a
assinatura de um JWT a cada requisição? O que isso implica sobre escalabilidade
comparado a guardar sessões em memória?**

O JWT é **autocontido e assinado**. A assinatura HS256 é
`HMAC-SHA256(header + "." + payload, segredo)`. Para validar, o servidor
**recomputa** o HMAC com o segredo que só ele conhece e compara; se bater, o
conteúdo não foi adulterado e veio de quem tem o segredo. Os dados de identidade
(`sub`, `exp`) já estão dentro do token. Nada disso precisa de I/O - é só CPU.

Implicação: **estado zero de sessão no servidor**. Qualquer instância de qualquer
agência valida qualquer token sem coordenação e sem consultar um store
compartilhado. Escala horizontalmente "de graça" e não tem o gargalo nem o ponto
único de falha de um store de sessões. O preço: não dá para **revogar** um token
antes de ele expirar (com sessão em memória, bastaria apagar a entrada). Por isso
a expiração curta importa.

**3. O que aconteceria com a segurança do sistema se a chave secreta usada para
assinar o JWT vazasse?**

Quem tiver o segredo pode **forjar tokens válidos arbitrários**: escolher
qualquer `sub`, qualquer `escopo` (inclusive `interno`) e qualquer `exp` no
futuro. O servidor aceitaria todos como legítimos, porque a única verificação é
"a assinatura bate com o segredo". Na prática, o atacante se autentica como
qualquer usuário e chama qualquer rota protegida - inclusive o `creditar-remoto`
entre agências - e não há como distinguir o token forjado de um real.

Mitigação: rotacionar o segredo imediatamente (isso invalida **todos** os tokens
em circulação, inclusive os legítimos), manter segredos diferentes por ambiente,
guardá-los fora do código (variável de ambiente / cofre de segredos, nunca
commitados) e, idealmente, suportar rotação de chaves com `kid` no cabeçalho do
token.

---

## Parte G - Frontend (seção 12.3)

### Justificativas de design

**Framework escolhido e forma de guardar o token:**

**React + Vite** (JavaScript puro, sem TypeScript). Motivos: é o stack de
frontend mais usado como referência, o Vite dá servidor de desenvolvimento
rápido e build sem configuração, e ficar em JS puro reduz o número de peças para
um sprint. O app é montado em `src/main.jsx`; a árvore fica em `src/App.jsx`.

**Token guardado no `localStorage`** (chave `iceibank.token`). Vantagens: simples
e sobrevive a recarregar a página (o app já inicia autenticado se houver token).
Como enviamos o token no cabeçalho `Authorization` (e não em cookie), não há
exposição automática a CSRF. O risco conhecido do `localStorage` é um XSS
conseguir ler o token; mitigamos mantendo a expiração curta (30 min) e não
injetando HTML de terceiros. `sessionStorage` seria a alternativa se quiséssemos
que a sessão sumisse ao fechar a aba. A agência selecionada também é persistida
(`iceibank.agencia`).

### Questões

**1. Como o frontend "lembra" de reenviar o token em cada requisição depois do
login? Descreva o mecanismo implementado.**

No login bem-sucedido, o `access_token` devolvido por `/auth/login` é salvo no
`localStorage` (`setToken()` em `src/api/cliente.js`). **Toda** requisição à API
passa por uma única função, `requisitar()`, no mesmo arquivo - nenhum componente
chama `fetch` diretamente. Antes de cada `fetch`, `requisitar()` lê o token do
`localStorage` e adiciona o cabeçalho `Authorization: Bearer <token>`. Assim o
reenvio é automático e centralizado num só ponto, e o token sobrevive a um
reload da página.

**2. Se o token expirar enquanto alguém está usando o frontend no meio de uma
operação, o que acontece na sua implementação? A interface avisa a pessoa?**

A `requisitar()` inspeciona o status da resposta. Ao receber **401**, ela: (1)
apaga o token do `localStorage`; (2) lança um erro do tipo `SessaoExpirada` com
a mensagem vinda da API ("Token expirado."). No `App.jsx`, o wrapper
`executar()` reconhece esse tipo específico, volta o estado para
não-autenticado (a tela de login reaparece) e mostra a mensagem no **banner
vermelho** no topo. Ou seja, **a interface avisa explicitamente** - a pessoa vê
"Token expirado." / "Sua sessão expirou. Entre novamente." e volta ao login, em
vez de só um erro no console.

**3. Esta unidade trata de arquitetura MVC. No seu frontend, onde fica o "M"
(Model), o "V" (View) e o "C" (Controller)?**

- **Model - `src/api/`.** `cliente.js` (infra HTTP: injeta o token, trata 401,
  converte resposta != 2xx em `ErroApi`/`SessaoExpirada`, guarda token e agência
  no `localStorage`), `auth.js` (login) e `contas.js` (`consultarSaldo`,
  `depositar`, `sacar`, `transferir`, `criarConta`, `agenciaDaConta`). É onde
  mora "o que o sistema faz" e o acesso ao estado persistido.
- **View - `src/componentes/`.** `Login`, `FormCriarConta`, `ConsultaSaldo`,
  `FormValor` (reusado em Depósito e Saque), `FormTransferencia`, `Mensagem`.
  Componentes de apresentação: renderizam, capturam entrada, recebem tudo por
  props e avisam o pai por callbacks; não sabem como a API funciona.
- **Controller - `src/App.jsx`.** Guarda o estado da tela (autenticado, agência,
  conta consultada, mensagem, "ocupado"), liga os eventos da View às funções do
  Model (`aoEntrar`, `aoConsultar`, `aoDepositar`, `aoSacar`, `aoTransferir`) e
  decide o que exibir (login ou painel). O wrapper `executar()` concentra o
  fluxo comum: marca "ocupado", chama o Model e transforma sucesso/erro em
  mensagem visível.

A separação é razoavelmente clara. Onde ela "mistura" mais é o próprio
`App.jsx`, que acumula o papel de Controller e de container da View - comum em
apps React pequenos. Dava para extrair um hook `useSessao()` para isolar melhor
a lógica de autenticação.
