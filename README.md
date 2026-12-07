# ICEIBank

Banco simplificado dividido em agências, desenvolvido ao longo de 4 sprints na
disciplina de **Laboratório de Desenvolvimento de Aplicações Móveis e
Distribuídas**.

- Sprint 1: API REST / MVC + Relógio lógico de Lamport + Autenticação JWT + Frontend web.
- Sprint 2: Mensageria / Pub-Sub (RabbitMQ) + Relógio vetorial.
- Sprint 3: App Flutter + Consenso (eleição de líder, Bully) +
  sincronização offline-first.
- **Sprint 4 (atual):** Containers (Docker) + Transações distribuídas (2PC)
  coordenadas pela líder + persistência em disco + nuvem local (LocalStack).

## Stack

| Camada     | Tecnologia                                  |
|------------|---------------------------------------------|
| Backend    | Python 3.12 + FastAPI + Uvicorn             |
| Mensageria | RabbitMQ (CloudAMQP) via `pika` - opcional desde o Sprint 4 |
| Transações | Two-Phase Commit sobre HTTP (`httpx`), estado em JSON com gravação atômica |
| Containers | Docker + `docker compose` (volumes, healthcheck, `restart: unless-stopped`) |
| Nuvem local | LocalStack: SNS, SQS, Lambda, S3, DynamoDB (`boto3`) |
| Auth       | JWT (PyJWT)                                 |
| Frontend   | React + Vite                                |
| App mobile | Flutter 3.50 (`http`, `shared_preferences`, `connectivity_plus`) |
| Agência -> agência (eleição) | HTTP via `httpx`, timeout de 1 s |
| Testes     | `testes_falhas.py` (2PC), `testes_outbox.py`, `verificar_vetorial.py`, `historico_lideranca.py`, `app/test/integracao_test.dart`, `curl`, `/docs` |

## Arquitetura

Cada **agência** é uma partição independente de contas. O mesmo código roda 3
vezes, com identidades diferentes (`AGENCIA_ID` = 0, 1, 2). A agência
responsável por uma conta é `id_conta % 3`.

Transferência entre agências (Sprint 4): **Two-Phase Commit**. A agência de
origem pede à **líder** do Bully que coordene (`POST /2pc/coordenar`). A líder
grava a transação, pede o voto das duas agências envolvidas
(`POST /2pc/preparar`: cada uma valida, **reserva** o valor e grava a promessa
em disco antes de votar SIM), grava a decisão (COMMIT só com dois SIM) e a
envia (`POST /2pc/decidir`), reentregando até cada participante confirmar. Na
volta de uma queda, a coordenadora aplica **aborto presumido** às transações
sem decisão, e um participante "em dúvida" pergunta a decisão à coordenadora
daquela transação. Resposta ao cliente: 200 `CONFIRMADA` ou 422 `ABORTADA`
(503 sem líder, 504 se a coordenadora cair no meio). Detalhes em
`RESPOSTAS.md` - Sprint 4.

Até o Sprint 3 (histórico): a agência de origem debitava localmente
e **publica** um evento na exchange `iceibank.eventos` (tipo `topic`) com a
routing key `agencia.<destino>.creditar`. A agência de destino **consome** da
sua fila durável `fila-agencia-<id>` quando estiver no ar. Cada evento leva um
**relógio vetorial** de 3 posições.

Eleição de líder (Sprint 3): as agências elegem uma líder com o **algoritmo do
Valentão (Bully)**: vence o maior ID vivo. Cada agência roda um **heartbeat**
que consulta a líder a cada 2 s e, depois de 2 falhas seguidas, convoca uma
nova eleição sozinha. As mensagens de eleição são HTTP entre agências
(`POST /bully/eleicao`, `POST /bully/coordenador`, token de escopo `interno`)
e levam o vetor anexado.

Offline-first (Sprint 3): cada conta guarda a sua **versão**, o vetor da última
escrita. O app Flutter guarda essa versão junto do saldo em cache, enfileira as
operações feitas sem conexão e, ao reconectar, envia cada uma com o
`vetorBase` para `POST /sync/operacoes`. O servidor compara os vetores:
`IGUAIS` aplica; qualquer outra relação é escrita concorrente e responde
**409** com o estado do servidor (depósitos são mesclados, ver funcionalidade
adicional).

```
agencia/
├── src/
│   ├── main.py                       # entrypoint FastAPI + inicia o consumidor RabbitMQ
│   ├── config.py                     # particionamento e portas
│   ├── estado.py                     # estado da agência (carregado do disco / salvar())
│   ├── persistencia.py               # Sprint 4: gravação atômica do JSON de estado
│   ├── esquemas.py                   # modelos Pydantic (requisições e mensagem de crédito)
│   ├── rotas.py                      # mapeia rotas -> controllers
│   ├── seguranca.py                  # JWT (escopos usuario e interno)
│   ├── controllers/                  # regra de negócio (MVC: Controller)
│   │   ├── contas_controller.py           # + versão (vetor) de cada conta
│   │   ├── transferencias_controller.py   # publica / processa créditos remotos
│   │   ├── bully_controller.py            # Sprint 3: /bully/*
│   │   ├── dois_pc_controller.py          # Sprint 4: /2pc/*
│   │   ├── sincronizacao_controller.py    # Sprint 3: /sync/operacoes (+ extra)
│   │   ├── historico_controller.py        # extra do Sprint 1
│   │   └── mensagens_mortas_controller.py # extra do Sprint 2 (DLQ)
│   └── services/
│       ├── dois_pc.py                # Sprint 4: Two-Phase Commit + recuperação
│       ├── falhas.py                 # Sprint 4: injeção de quedas em pontos exatos
│       ├── nuvem.py                  # Sprint 4: SNS (comprovantes) + outbox
│       ├── bully.py                  # Sprint 3: algoritmo do Valentão
│       ├── heartbeat.py              # Sprint 3: detecção de queda da líder
│       ├── relogio_vetorial.py       # relógio vetorial + comparar()
│       ├── mensageria.py             # RabbitMQ: topologia, publicar, assinar, DLQ
│       └── registro_eventos.py       # log de eventos (.jsonl)
├── data/                             # estado-agencia-N.json + logs (não versionado)
├── Dockerfile                        # Sprint 4: imagem de uma agência
├── testes_falhas.py                  # Sprint 4: 16 cenários de falha do 2PC
├── testes_outbox.py                  # Sprint 4: funcionalidade adicional (outbox)
├── estado_transacoes.py              # Sprint 4: estado do 2PC em cada agência
├── historico_lideranca.py            # Sprint 3: linha do tempo de lideranças
├── mesclar_logs.py                   # linha do tempo causal + pares concorrentes
├── verificar_vetorial.py             # teste isolado do relógio vetorial
└── .env.local                        # RABBITMQ_URL (NÃO versionado)

nuvem/                                # Sprint 4: Lambda + criação dos recursos (LocalStack)
docker-compose.yml                    # Sprint 4: 3 agências + LocalStack
app/                                  # Sprint 3: app Flutter (ver app/README.md)
frontend/                             # Sprint 1: frontend web (React)
```

## Como rodar (Sprint 4: containers)

Pré-requisito: Docker Desktop (ou Docker Engine + compose v2).

```bash
docker compose up --build -d           # 3 agências + LocalStack + criação dos recursos
docker compose ps                      # estado e healthcheck de cada container
curl -s localhost:4000/saude           # líder, promessas em dúvida, outbox pendente
docker compose logs -f agencia-2       # logs de uma agência
```

Segredos (opcional, recomendado): crie um `.env` na raiz (fora do Git) com
`JWT_SEGREDO=...`, `SEGREDO_INTERNO=...` e, se a sua versão do LocalStack
exigir, `LOCALSTACK_AUTH_TOKEN=...`.

Derrubar e reerguer preservando o estado (volumes `dados-agencia-N`):

```bash
docker compose stop agencia-1 && docker compose start agencia-1
docker compose down && docker compose up -d     # os volumes ficam
docker compose down -v                          # apaga também os volumes (zera tudo)
```

Sem Docker, as agências também rodam como antes (`./dev-agencias.sh start` ou
3 terminais). O estado vai para `agencia/data/estado-agencia-N.json`, e o
RabbitMQ só é usado se `RABBITMQ_URL` existir (`MENSAGERIA=0` desliga).

### 2PC: testes de falha e observação (Sprint 4)

```bash
cd agencia
uv run python testes_falhas.py --repeticoes 3   # sobe 3 agências reais (4100-4102), 16 cenários
uv run python estado_transacoes.py              # o que cada agência sabe de cada transação
uv run python estado_transacoes.py --vigiar 1   # atualiza a cada 1 s
```

Injetar uma queda à mão (o processo morre com `os._exit(1)` no ponto exato;
no compose o container volta sozinho):

```bash
curl -s -X POST localhost:4002/2pc/falhas -H "X-Segredo-Agencia: $SEGREDO_INTERNO" \
  -H 'Content-Type: application/json' -d '{"ponto":"coord-apos-decidir"}'
```

Pontos: `coord-antes-decidir`, `coord-apos-decidir`, `coord-durante-fase2`,
`part-antes-votar`, `part-apos-votar`, `part-antes-aplicar` (ou
`FALHA_2PC=<ponto>` na subida). Variáveis: `PRAZO_VOTO_S` (2),
`INTERVALO_REENTREGA_S` (3), `INTERVALO_DUVIDA_S` (3), `SEGREDO_INTERNO`,
`DATA_DIR`, `AGENCIA_URLS`.

### Nuvem local - LocalStack (Sprint 4)

No compose, o serviço `nuvem-setup` cria tópico, fila, bucket, tabela e Lambda.
Fora do compose:

```bash
docker compose up -d localstack
uv run --project agencia python nuvem/criar_recursos.py     # idempotente
# nas agências: SNS_TOPICO_ARN=arn:aws:sns:us-east-1:000000000000:iceibank-transferencias
#               AWS_ENDPOINT_URL=http://localhost:4566 AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
uv run --project agencia python nuvem/ver_comprovantes.py            # DynamoDB, S3 e fila
uv run --project agencia python nuvem/ver_comprovantes.py --id <idTransacao>
cd agencia && uv run python testes_outbox.py                        # funcionalidade adicional
```

## Como rodar sem containers (Sprints 1-3)

Pré-requisitos: Python 3.12, [uv](https://docs.astral.sh/uv/) e uma instância
RabbitMQ. Usamos o plano gratuito *Little Lemur* do
[CloudAMQP](https://www.cloudamqp.com/). Node 20+ para o frontend.

1. Copie a **AMQP URL** da instância e grave em `agencia/.env.local`, que fica
   fora do Git porque contém a senha:

   ```
   RABBITMQ_URL=amqps://usuario:senha@host.cloudamqp.com/vhost
   ```

   Alternativa do roteiro: definir `$env:RABBITMQ_URL="amqps://..."` em cada
   terminal. A variável de ambiente tem prioridade sobre o arquivo.

2. Instale as dependências e suba as agências, um terminal PowerShell por
   agência, todos em `agencia/`:

   ```powershell
   uv sync                        # uma vez: cria .venv e instala dependências
   $env:AGENCIA_ID=0; uv run uvicorn src.main:app --port 4000
   $env:AGENCIA_ID=1; uv run uvicorn src.main:app --port 4001
   $env:AGENCIA_ID=2; uv run uvicorn src.main:app --port 4002
   ```

   No macOS/Linux, `./dev-agencias.sh start` sobe as 3 de uma vez
   (`stop [id]`, `status`, `restart`).

Documentação interativa de cada agência em `http://127.0.0.1:400X/docs`.
Exchanges e filas aparecem no **RabbitMQ Manager** (botão no painel do
CloudAMQP).

### Autenticação (JWT)

As rotas de conta, `/transferencias` e `/mensagens-mortas` exigem
`Authorization: Bearer <token>`. Obtenha um token em `POST /auth/login`
(usuários de teste: `lara` / `allan`, senha `iceibank`):

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:4000/auth/login `
  -ContentType 'application/json' -Body '{"usuario":"lara","senha":"iceibank"}'
```

Variáveis de ambiente opcionais: `JWT_SEGREDO` (troque em produção),
`JWT_EXPIRACAO_MIN` (padrão 30), `SENHA_LARA`, `SENHA_ALLAN`, `OFFSET` (portas).
O crédito vindo de outra agência não passa mais por HTTP: chega pelo RabbitMQ
(ver `RESPOSTAS.md` - Sprint 2, Parte C, pergunta 3).

### Relógio vetorial e linha do tempo causal

```powershell
cd agencia
uv run python verificar_vetorial.py          # teste isolado das 3 regras
uv run python mesclar_logs.py                # linha do tempo + pares concorrentes
```

### Eleição de líder e failover (Sprint 3)

```bash
curl -s localhost:4000/bully/lider          # quem a agência 0 reconhece como líder
./dev-agencias.sh stop 2                    # derruba a líder (maior ID)
# ~4 s depois: LIDER_INALCANCAVEL + nova eleição -> líder 1
./dev-agencias.sh start                     # a 2 volta e retoma a liderança (bully)
uv run python historico_lideranca.py        # mandatos, tempo sem líder, verificação causal
```

Variáveis opcionais: `HEARTBEAT_INTERVALO` (s, padrão 2) e `HEARTBEAT_FALHAS`
(padrão 2).

### Sincronização offline-first (Sprint 3)

`POST /sync/operacoes` (JWT) recebe
`{"idOperacao", "idConta", "tipo": "DEPOSITO"|"SAQUE", "valor", "vetorBase"}`:

| Relação `vetorBase` x versão da conta | Resposta |
|---|---|
| `IGUAIS` | 200 `APLICADA` |
| `ANTES` + depósito | 200 `MESCLADA` (funcionalidade adicional) |
| `ANTES` + saque | **409** `CONFLITO` + estado do servidor + escritas concorrentes |
| `DEPOIS` / `CONCORRENTES` (agência reiniciou) | **409** `CONFLITO` |
| `idOperacao` repetida | 200 `JA_APLICADA` (idempotente) |

`MESCLAR_DEPOSITOS=0` desliga a mesclagem, e então depósitos também caem no 409.

### App Flutter (Sprint 3)

```bash
cd app && flutter pub get && flutter run -d chrome   # ou macos / emulador
```

Detalhes (host por plataforma, testes) em `app/README.md`.

### Frontend

Com as 3 agências já rodando:

```bash
cd frontend
npm install
npm run dev            # http://localhost:5173
```

Login com `lara` / `iceibank`. O seletor "Agência de entrada" no topo escolhe
qual das 3 agências responde (cada agência só conhece as contas sob sua
responsabilidade: `id_conta % 3`). Uma transferência entre agências agora
responde "publicada (entrega assíncrona)": o crédito aparece na outra agência
logo em seguida. MVC do frontend: ver `RESPOSTAS.md` - Sprint 1, Parte G.

## Funcionalidades adicionais (seção 2.1)

- **Sprint 4 - Padrão outbox para os comprovantes:** o evento do comprovante
  é gravado na mesma escrita atômica da decisão COMMIT e publicado no SNS por
  uma thread que sobrevive a reinícios. Se a coordenadora cair entre decidir e
  publicar, ou se o SNS estiver fora, o comprovante sai depois (pelo menos uma
  vez; a Lambda é idempotente). `OUTBOX=0` volta à publicação direta para
  comparar. Ver `agencia/testes_outbox.py`.
- **Sprint 3 - Mesclagem automática de depósitos offline concorrentes:** na
  sincronização, um depósito cujo `vetorBase` ficou para trás (relação
  `ANTES`) é aplicado sobre a versão atual em vez de virar 409, porque somar um
  valor positivo é comutativo e nunca invalida o saldo produzido pelas escritas
  concorrentes. O conflito continua detectado e registrado (`SYNC_MESCLADA`),
  e o app mostra a operação como `MESCLADA`. Saques continuam indo para o 409.
- **Sprint 2 - Dead-letter queue com reprocessamento:** créditos remotos que
  falham (ex.: conta não encontrada depois de a agência reiniciar) vão para
  `fila-agencia-<id>.dlq` em vez de serem descartados.
  `GET /mensagens-mortas` lista a DLQ e `POST /mensagens-mortas/reprocessar`
  devolve as mensagens para a fila principal.
- **Sprint 1 - Histórico de transações:** `GET /contas/{id}/historico?limite=N`.

## Documentação da entrega

- `RESPOSTAS.md`: respostas do Sprint 4 e, abaixo, as dos Sprints 3, 2 e 1.
- `evidencias/sprint4/`: prints do Sprint 4 (lista em `evidencias/sprint4/README.md`).
- `evidencias/sprint3/`: prints do Sprint 3.
- `evidencias/sprint2/`: prints do Sprint 2 (o que cada um mostra em `evidencias/sprint2/README.md`).
- `evidencias/sprint1/`: prints do Sprint 1.
