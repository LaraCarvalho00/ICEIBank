#!/usr/bin/env bash
# Cenas do Sprint 4 que precisam do docker compose no ar (containers + LocalStack).
# Mesmo formato do demo-sprint4.sh: cada cena mostra o nome do print no topo e
# espera Enter.
#
#   docker compose up --build -d     # antes, na raiz
#   bash demo-sprint4-nuvem.sh
set -uo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# O Docker Desktop nem sempre coloca o "docker" no PATH.
command -v docker >/dev/null || export PATH="/Applications/Docker.app/Contents/Resources/bin:$PATH"
CT='Content-Type: application/json'

cena() {
  clear
  printf '\033[1;36m==============================================================================\n'
  printf '  ICEIBank - Sprint 4  |  %s\n' "$2"
  printf '  PRINT: evidencias/sprint4/%s   (docker compose + LocalStack)\n' "$1"
  printf '==============================================================================\033[0m\n\n'
}
fim_cena() { printf '\n\033[1;33m>>> tire o print agora e aperte Enter <<<\033[0m'; read -r _; }
passo() { printf '\n\033[1;32m$ %s\033[0m\n' "$*"; }
nuvem() { (cd "$RAIZ" && uv run --quiet --project agencia python nuvem/ver_comprovantes.py "$@"); }

# ---------------------------------------------------------------------------
cena "containers-no-ar.png" "Containers: 3 agencias + LocalStack, volumes e healthcheck"
passo "docker compose ps"
(cd "$RAIZ" && docker compose ps --format 'table {{.Name}}\t{{.Status}}\t{{.Ports}}')
passo "docker volume ls   (um volume por agencia: o estado sobrevive ao container)"
docker volume ls --format '{{.Name}}' | grep iceibank
passo "curl localhost:400X/saude"
for p in 4000 4001 4002; do curl -s "localhost:$p/saude"; echo; done
passo "docker inspect: politica de reinicio e quantas vezes cada agencia ja reiniciou"
for i in 0 1 2; do
  docker inspect -f "  iceibank-agencia-$i  restart={{.HostConfig.RestartPolicy.Name}}  reinicios={{.RestartCount}}" "iceibank-agencia-$i"
done
fim_cena

# ---------------------------------------------------------------------------
cena "nuvem-comprovantes.png" "Nuvem: SNS -> SQS -> Lambda -> S3 + DynamoDB"
TOKEN=$(curl -s -X POST localhost:4000/auth/login -H "$CT" -d '{"usuario":"lara","senha":"iceibank"}' \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
passo "nova transferencia entre agencias: conta 5 (ag 2) -> conta 1 (ag 1), R\$ 75,50"
ID=$(curl -s -X POST localhost:4002/transferencias -H "$CT" -H "Authorization: Bearer $TOKEN" \
       -d '{"idOrigem":5,"idDestino":1,"valor":75.5}' \
     | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("idTransacao","")); print("   ->", d.get("status"), file=sys.stderr)')
echo "   idTransacao: $ID"
printf '   esperando a Lambda emitir o comprovante'
for _ in $(seq 1 30); do nuvem | grep -q "$ID" && break; printf '.'; sleep 1; done; echo
passo "uv run --project agencia python nuvem/ver_comprovantes.py"
nuvem
passo "ver_comprovantes.py --id $ID   (o JSON gravado no S3 pela Lambda)"
nuvem --id "$ID"
fim_cena

# ---------------------------------------------------------------------------
cena "funcionalidade-adicional.png" "Funcionalidade adicional: padrao outbox (~1 min)"
passo "cd agencia && uv run python testes_outbox.py   (contra o LocalStack em localhost:4566)"
(cd "$RAIZ/agencia" && uv run --quiet python testes_outbox.py 2>&1 | grep -v '^$')
fim_cena

clear
echo "Fim. Proximo: frontend (print frontend-regressao.png)."
