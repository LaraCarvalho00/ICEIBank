# Evidências - Sprint 4

Prints a capturar (PNG nesta pasta). Os comandos partem da raiz do repositório.

Atalho: `bash demo-sprint4.sh` (ou `MODO=docker bash demo-sprint4.sh`) passa
pelas cenas de `persistencia-volume` a `testes-falhas` em ordem, com o nome do
print no topo de cada tela. Roteiro do vídeo: `roteiro-video-sprint4.md`.

**Vídeo:** `video-demonstracao.mp4` (3 min 36 s, 1280x800, via Git LFS). Cenas:
containers, persistência no volume, 2PC com COMMIT, ABORT por saldo/conta,
segredo entre agências, bloqueio do 2PC com a coordenadora fora do ar,
recuperação, testes de falha, comprovante na nuvem (LocalStack), outbox e
regressão do frontend. Todas as saídas do terminal e o painel do cluster vêm de
uma execução real contra o `docker compose` com LocalStack.

| Arquivo | O que mostrar | Como gerar |
|---|---|---|
| `containers-no-ar.png` | 3 agências + LocalStack `healthy`, volumes, `/saude`, `restart=unless-stopped` (agência 2 com 1 reinício automático após queda injetada) | cena 1 do `demo-sprint4-nuvem.sh` |
| `persistencia-volume.png` | depósito, queda (`kill -9`) e reinício da agência 0: saldo 1050 preservado (modo local; no compose o estado fica no volume `dados-agencia-0`) | cena 1 do `demo-sprint4.sh` |
| `2pc-commit.png` | transferência 0 → 1 com 200 `CONFIRMADA`, `coordenador: 2`, votos SIM | cena 2 do `demo-sprint4.sh` |
| `2pc-abort-saldo-insuficiente.png` | 422 `ABORTADA`: a agência 1 vota NÃO por saldo disponível insuficiente | cena 3 do `demo-sprint4.sh` |
| `2pc-abort-destino-inexistente.png` | 422 `ABORTADA`: conta 7 não existe; saldos 0 e 4 intactos | cena 3 do `demo-sprint4.sh` |
| `2pc-bloqueio.png` | coordenadora derrubada com `coord-apos-decidir`: 504 `INCERTA`, participantes `PREPARADA` / `EM DUVIDA`, R$ 50 reservados, saque recusado | cena 5 do `demo-sprint4.sh` |
| `2pc-recuperacao.png` | coordenadora volta e reentrega o COMMIT: tudo `CONFIRMADA`/`ENCERRADA`, 0 em dúvida, total conservado | cena 6 do `demo-sprint4.sh` |
| `testes-falhas.png` | cenários 10 a 16 e o resumo `51 verificacoes ok, 0 falha(s)` × 3 | cena 7 do `demo-sprint4.sh` |
| `segredo-interno.png` | sem segredo 401, segredo errado 403, JWT de usuário 401, Bully 401, segredo correto 200 | cena 4 do `demo-sprint4.sh` |
| `nuvem-comprovantes.png` | transferência confirmada → comprovante emitido pela Lambda no LocalStack: DynamoDB, S3, fila vazia e o JSON do S3 | cena 2 do `demo-sprint4-nuvem.sh` |
| `funcionalidade-adicional.png` | outbox contra o LocalStack: A (sem outbox, perdido), B (publicado na volta), C (SNS fora, publicado depois) - 7/7 | cena 3 do `demo-sprint4-nuvem.sh` |
| `app-regressao.png` | app Flutter (web, modo celular): transferência de R$ 50 da conta 0 para a 1 confirmada pelo 2PC (saldo 950 → 900) e transferência de R$ 5000 abortada com 422, mostrando o motivo do voto NÃO da agência 0 | `flutter build web` em `app/` e login `lara`/`iceibank` |
| `frontend-regressao.png` | frontend web (sem mudanças) contra as agências em containers: transferência 0 → 1 "confirmada (2PC)" | `cd frontend && npm run dev` |
