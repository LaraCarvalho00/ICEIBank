# Roteiro do vídeo de demonstração - Sprint 4 (ICEIBank)

Alvo: **6 a 8 minutos**, no mesmo formato do vídeo do Sprint 3
(`evidencias/sprint3/video-demonstracao.mp4`). Gravar a tela inteira com
**Cmd+Shift+5 → Gravar tela inteira** (ou o OBS). O arquivo final vai em
`evidencias/sprint4/video-demonstracao.mp4` (o `.gitattributes` já manda
`*.mp4` para o Git LFS).

Preparação: um terminal grande (fonte 16+), na raiz do repositório. Se for
gravar com Docker: `docker compose up --build -d` antes e `MODO=docker` no
script. Sem Docker, o script sobe as agências sozinho.

---

## Cena 1 - O problema (≈ 40 s, só fala)

> "Desde o Sprint 1, a transferência entre agências debitava a origem e só
> depois mandava o crédito, por REST e depois pelo RabbitMQ. Se a agência caísse
> entre as duas etapas, o dinheiro sumia. No Sprint 4 eu resolvo isso com o
> Two-Phase Commit, coordenado pela líder que o Bully elegeu no Sprint 3."

Mostrar rapidamente `agencia/src/services/dois_pc.py` (o docstring do topo).

## Cena 2 - Containers e persistência (≈ 1 min)

- (Docker) `docker compose ps`: 3 agências + LocalStack `healthy`.
  Mostrar no `docker-compose.yml`: volume por agência, `restart: unless-stopped`,
  `AGENCIA_URLS`.
- Rodar `bash demo-sprint4.sh` (ou `MODO=docker bash demo-sprint4.sh`):
  **cena 0** sobe as agências do zero; **cena 1** deposita, derruba a agência 0
  e mostra o saldo de volta depois do reinício.

> "O estado agora vai para o disco com gravação atômica: arquivo temporário,
> fsync e rename. Ou fica a versão antiga inteira ou a nova, nunca metade."

## Cena 3 - 2PC: commit e abort (≈ 1 min 30 s)

- **cena 2** do script: transferência 0 → 1 com 200 `CONFIRMADA`. Apontar
  `coordenador: 2` e os dois votos SIM.
- **cena 3**: saldo insuficiente e destino inexistente → 422 `ABORTADA`, com o
  motivo e os votos; saldos intactos.

> "Na fase 1 cada participante valida, reserva o valor e grava a promessa
> antes de votar SIM. A coordenadora só confirma com dois SIM, grava a decisão
> e depois avisa os participantes."

## Cena 4 - Segredo entre agências (≈ 30 s)

- **cena 4**: 401 sem o cabeçalho, 403 com segredo errado, 401 com JWT de
  usuário, 200 com o segredo correto.

## Cena 5 - Falha e bloqueio (≈ 1 min 30 s) - o ponto alto

- **cena 5**: armar `coord-apos-decidir` na agência 2 → a transferência
  responde 504 → `estado_transacoes.py` mostra as duas promessas
  `PREPARADA <-- EM DUVIDA` e R$ 50 reservados → saque recusado.

> "A coordenadora gravou COMMIT e caiu antes de avisar. Os participantes
> votaram SIM e não podem decidir sozinhos: se abortassem, contrariariam um
> COMMIT gravado. Isso é o bloqueio do 2PC. Nem a nova líder ajuda, porque só
> a coordenadora daquela transação sabe o que gravou."

- **cena 6**: a agência 2 volta → reentrega o COMMIT → tudo `CONFIRMADA`,
  saldos 950 / 1050.

> "E se ela tivesse caído antes de gravar a decisão? Aborto presumido: sem
> decisão no disco, a resposta é sempre ABORT."

## Cena 6 - Testes automatizados (≈ 40 s)

- **cena 7** (ou já ter rodado antes e só mostrar o final): `testes_falhas.py`
  com 16 cenários e 51 verificações × 3 rodadas, 0 falhas. Comentar o
  cenário 16: o dinheiro total se conserva.

## Cena 7 - Nuvem e funcionalidade adicional (≈ 1 min 30 s)

- (Docker/LocalStack) `uv run --project agencia python nuvem/ver_comprovantes.py`:
  comprovantes no DynamoDB e no S3; `--id <idTransacao>` mostra o JSON.
- Desenhar/mostrar o fluxo SNS → SQS → Lambda → S3 + DynamoDB
  (`RESPOSTAS.md`, seção "Nuvem local").
- `cd agencia && uv run python testes_outbox.py`: sem outbox o comprovante se
  perde; com outbox ele sai quando a coordenadora volta; com o SNS fora, fica
  pendente e sai quando ele volta.

> "Gravar a decisão e publicar no SNS são escritas em dois sistemas. O outbox
> grava o evento junto com a decisão, na mesma escrita atômica, e uma thread
> publica depois. A garantia é pelo menos uma vez, e a Lambda é idempotente."

## Cena 8 - App e frontend (≈ 30 s)

- App Flutter (ou o frontend web): uma transferência confirmada e uma abortada
  com a mensagem de erro.

## Fechamento (≈ 20 s)

> "Limitações assumidas: o bloqueio do 2PC, a líder como ponto único de falha
> e o relógio vetorial que reinicia em zero. Resolver de verdade exigiria
> 3PC ou consenso tipo Raft."
