# Evidências - Sprint 4

Prints a capturar (PNG nesta pasta). Os comandos partem da raiz do repositório.

Atalho: `bash demo-sprint4.sh` (ou `MODO=docker bash demo-sprint4.sh`) passa
pelas cenas de `persistencia-volume` a `testes-falhas` em ordem, com o nome do
print no topo de cada tela. Roteiro do vídeo: `roteiro-video-sprint4.md`.

| Arquivo | O que mostrar | Como gerar |
|---|---|---|
| `containers-no-ar.png` | as 3 agências + LocalStack `healthy` | `docker compose up --build -d` e `docker compose ps` |
| `persistencia-volume.png` | conta criada, `docker compose restart agencia-0`, saldo igual depois | `curl` / frontend antes e depois do restart |
| `2pc-commit.png` | transferência 0 → 1 com 200 `CONFIRMADA`, `coordenador: 2`, votos SIM | frontend ou `curl POST /transferencias` |
| `2pc-abort.png` | 422 `ABORTADA` (saldo insuficiente ou destino inexistente) | frontend/app mostrando a mensagem |
| `2pc-bloqueio.png` | coordenadora derrubada com `coord-apos-decidir`: participantes `PREPARADA` / `EM DUVIDA`, reserva na conta | `POST /2pc/falhas` na 4002 + transferência + `estado_transacoes.py` |
| `2pc-recuperacao.png` | depois que a coordenadora volta: tudo `CONFIRMADA`/`ENCERRADA` | `estado_transacoes.py` de novo |
| `testes-falhas.png` | resumo `51 verificacoes ok, 0 falha(s)` × 3 | `cd agencia && uv run python testes_falhas.py --repeticoes 3` |
| `segredo-interno.png` | `POST /2pc/preparar` sem segredo → 401, com segredo errado → 403 | `curl` |
| `nuvem-comprovantes.png` | comprovantes no DynamoDB/S3 depois de transferências | `uv run --project agencia python nuvem/ver_comprovantes.py` |
| `funcionalidade-adicional.png` | outbox: cenários A (perdido), B (publicado na volta) e C (SNS fora) | `cd agencia && uv run python testes_outbox.py` |
| `app-regressao.png` | app Flutter: transferência confirmada e uma abortada (422) | app |
| `frontend-regressao.png` | frontend web: transferência entre agências confirmada | `cd frontend && npm run dev` |
