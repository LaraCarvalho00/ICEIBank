#!/usr/bin/env bash
# Tour guiado do Sprint 4 (2PC + persistência + segredo + outbox), para os
# prints de evidencias/sprint4/ e para o vídeo (ver roteiro-video-sprint4.md).
#
# Cada cena limpa a tela, mostra no topo o NOME DO PRINT e para no fim
# esperando Enter. Tire o print (Cmd+Shift+4, depois Espaço e clique na janela)
# antes de apertar Enter.
#
#   bash demo-sprint4.sh                # agências como processos locais (sem Docker)
#   MODO=docker bash demo-sprint4.sh    # agências no docker compose (já no ar)
#   bash demo-sprint4.sh 5              # começa da cena 5 (sem zerar os dados)
#
# Modo local: o script mesmo sobe/derruba as agências com agencia/dev-agencias.sh
# e, na cena 0, guarda os dados antigos em agencia/data/backup-antes-sprint4/.
set -uo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGDIR="$RAIZ/agencia"
MODO="${MODO:-local}"
INICIO="${1:-0}"
AG=(http://localhost:4000 http://localhost:4001 http://localhost:4002)
CT='Content-Type: application/json'
if [ "$MODO" = docker ]; then
  SEGREDO="${SEGREDO_INTERNO:-troque-este-segredo-entre-agencias}"
else
  SEGREDO="${SEGREDO_INTERNO:-iceibank-dev-segredo-interno-troque-em-producao}"
fi

N_CENA=0
cena() {   # cena "arquivo.png" "titulo"
  clear
  printf '\033[1;36m==============================================================================\n'
  printf '  ICEIBank - Sprint 4  |  %s\n' "$2"
  printf '  PRINT: evidencias/sprint4/%s   (modo %s)\n' "$1" "$MODO"
  printf '==============================================================================\033[0m\n\n'
}
fim_cena() { printf '\n\033[1;33m>>> tire o print agora e aperte Enter <<<\033[0m'; read -r _; }
passo() { printf '\n\033[1;32m$ %s\033[0m\n' "$*"; }
json() { python3 -c 'import json,sys
try:
    d=json.load(sys.stdin)
except Exception:
    print("(sem corpo JSON)"); sys.exit()
for k in ("access_token",):
    d.pop(k, None) if isinstance(d, dict) else None
print(json.dumps(d, ensure_ascii=False, indent=2))'; }
req() {   # req METODO URL [JSON]  (com o JWT)
  passo "curl -X $1 $2 ${3:+-d '$3'}"
  local corpo cod
  corpo=$(curl -s -w '\n%{http_code}' -X "$1" "$2" -H "$CT" -H "$AUTH" ${3:+-d "$3"})
  cod=$(printf '%s' "$corpo" | tail -n1)
  printf '%s' "$corpo" | sed '$d' | json
  printf '\033[1m   -> HTTP %s\033[0m\n' "$cod"
}
saldos() {
  printf '\n  saldos:'
  for c in "$@"; do
    printf '  conta %s = %s' "$c" "$(curl -s "${AG[$((c % 3))]}/contas/$c" -H "$AUTH" | python3 -c "
import json, sys
d = json.load(sys.stdin)
r = d.get('saldoReservado', 0)
print('%.2f' % d['saldo'] + (' (reservado %.2f)' % r if r else ''))")"
  done
  echo
}
estado() { (cd "$AGDIR" && uv run --quiet python estado_transacoes.py); }
no_ar() { curl -sf "${AG[$1]}/saude" >/dev/null 2>&1; }
esperar_lider() {  # esperar_lider ID
  for _ in $(seq 1 60); do
    local ok=1
    for i in 0 1 2; do
      [ "$(curl -s "${AG[$i]}/bully/lider" | python3 -c 'import json,sys; print(json.load(sys.stdin)["liderAtual"])' 2>/dev/null)" = "$1" ] || ok=0
    done
    [ "$ok" = 1 ] && return 0
    sleep 0.5
  done
  echo "(aviso: as agencias ainda nao concordam na lider $1)"
}
derrubar() {
  if [ "$MODO" = docker ]; then (cd "$RAIZ" && docker compose stop "agencia-$1"); else "$AGDIR/dev-agencias.sh" stop "$1"; fi
}
subir() {
  if [ "$MODO" = docker ]; then (cd "$RAIZ" && docker compose start "agencia-$1"); else "$AGDIR/dev-agencias.sh" start | grep "agencia $1"; fi
  for _ in $(seq 1 60); do no_ar "$1" && return 0; sleep 0.5; done
}
login() {
  TOKEN=$(curl -s -X POST "${AG[0]}/auth/login" -H "$CT" -d '{"usuario":"lara","senha":"iceibank"}' \
          | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
  AUTH="Authorization: Bearer $TOKEN"
}
deve() { [ "$INICIO" -le "$1" ]; }

# ---------------------------------------------------------------------------
if deve 0; then
  cena "(sem print - preparacao)" "Cena 0 - subindo as 3 agencias do zero"
  if [ "$MODO" = local ]; then
    "$AGDIR/dev-agencias.sh" stop
    mkdir -p "$AGDIR/data/backup-antes-sprint4"
    mv "$AGDIR"/data/estado-agencia-*.json "$AGDIR"/data/eventos-agencia-*.jsonl "$AGDIR/data/backup-antes-sprint4/" 2>/dev/null
    "$AGDIR/dev-agencias.sh" start
  else
    (cd "$RAIZ" && docker compose ps)
  fi
  esperar_lider 2
  login
  for c in 0 1 2 3 4 5; do
    curl -s -o /dev/null -X POST "${AG[$((c % 3))]}/contas" -H "$CT" -H "$AUTH" \
      -d "{\"id\":$c,\"nomeAluno\":\"Aluno $c\",\"saldoInicial\":1000}"
  done
  echo "contas 0..5 criadas com R\$ 1000 (0,3 -> ag 0 | 1,4 -> ag 1 | 2,5 -> ag 2); lider = agencia 2"
  fim_cena
fi
login

# ---------------------------------------------------------------------------
if deve 1; then
  cena "persistencia-volume.png" "Cena 1 - estado persistido em disco sobrevive a queda"
  req POST "${AG[0]}/contas/0/depositar" '{"valor":50}'
  passo "derrubar a agencia 0 (kill -9 / docker compose stop) e subir de novo"
  derrubar 0; subir 0; login
  req GET "${AG[0]}/contas/0"
  if [ "$MODO" = local ]; then
    passo "ls -l agencia/data/estado-agencia-0.json"; ls -l "$AGDIR/data/estado-agencia-0.json"
  else
    passo "docker volume ls | grep dados-agencia"; docker volume ls | grep dados-agencia
  fi
  fim_cena
  esperar_lider 2
fi

# ---------------------------------------------------------------------------
if deve 2; then
  cena "2pc-commit.png" "Cena 2 - transferencia entre agencias confirmada pelo 2PC"
  echo "conta 0 (agencia 0) -> conta 1 (agencia 1); coordenadora = lider (agencia 2)"
  req POST "${AG[0]}/transferencias" '{"idOrigem":0,"idDestino":1,"valor":100}'
  saldos 0 1
  fim_cena
fi

# ---------------------------------------------------------------------------
if deve 3; then
  cena "2pc-abort.png" "Cena 3 - transferencias abortadas (422)"
  echo "-- saldo insuficiente: conta 4 tenta enviar R\$ 5000 --"
  req POST "${AG[1]}/transferencias" '{"idOrigem":4,"idDestino":0,"valor":5000}'
  echo; echo "-- conta de destino inexistente (conta 7, agencia 1) --"
  req POST "${AG[0]}/transferencias" '{"idOrigem":0,"idDestino":7,"valor":10}'
  saldos 0 4
  fim_cena
fi

# ---------------------------------------------------------------------------
if deve 4; then
  cena "segredo-interno.png" "Cena 4 - rotas internas exigem o segredo entre agencias"
  PREP='{"idTransacao":"tx-forjada-123","coordenador":2,"papel":"CREDITO","idConta":1,"valor":1000000,"vetor":[0,0,0]}'
  passo "POST /2pc/preparar SEM o cabecalho X-Segredo-Agencia"
  curl -s -w '\n   -> HTTP %{http_code}\n' -X POST "${AG[1]}/2pc/preparar" -H "$CT" -d "$PREP"
  passo "POST /2pc/preparar com segredo ERRADO"
  curl -s -w '\n   -> HTTP %{http_code}\n' -X POST "${AG[1]}/2pc/preparar" -H "$CT" -H "X-Segredo-Agencia: chute" -d "$PREP"
  passo "POST /2pc/preparar com um JWT de usuario valido (nao serve)"
  curl -s -w '\n   -> HTTP %{http_code}\n' -X POST "${AG[1]}/2pc/preparar" -H "$CT" -H "$AUTH" -d "$PREP"
  passo "POST /bully/coordenador sem segredo (agencia 0 tentando se declarar lider)"
  curl -s -w '\n   -> HTTP %{http_code}\n' -X POST "${AG[1]}/bully/coordenador" -H "$CT" -d '{"liderId":0,"vetor":[0,0,0]}'
  passo "GET /2pc/falhas com o segredo correto"
  curl -s -o /dev/null -w '\n   -> HTTP %{http_code}\n' "${AG[1]}/2pc/falhas" -H "X-Segredo-Agencia: $SEGREDO"
  fim_cena
fi

# ---------------------------------------------------------------------------
if deve 5; then
  cena "2pc-bloqueio.png" "Cena 5 - coordenadora cai depois de decidir COMMIT: BLOQUEIO"
  passo "armar a queda coord-apos-decidir na agencia 2 (a coordenadora)"
  curl -s -X POST "${AG[2]}/2pc/falhas" -H "$CT" -H "X-Segredo-Agencia: $SEGREDO" -d '{"ponto":"coord-apos-decidir"}' \
    | python3 -c 'import json,sys; print("   armado:", json.load(sys.stdin)["armado"])'
  req POST "${AG[0]}/transferencias" '{"idOrigem":3,"idDestino":4,"valor":50,"idTransacao":"tx-bloqueio-demo"}'
  sleep 1
  if [ "$MODO" = docker ]; then
    passo "docker compose stop agencia-2   (segura a coordenadora fora para ver o bloqueio)"
    (cd "$RAIZ" && docker compose stop agencia-2)
  fi
  sleep 3
  estado
  echo; echo "-- a conta 3 tem R\$ 1000, mas R\$ 50 estao presos: sacar R\$ 980 falha --"
  req POST "${AG[0]}/contas/3/sacar" '{"valor":980}'
  fim_cena
fi

# ---------------------------------------------------------------------------
if deve 6; then
  cena "2pc-recuperacao.png" "Cena 6 - coordenadora volta: reentrega o COMMIT"
  passo "subir a agencia 2 de novo"
  subir 2
  sleep 4
  estado
  saldos 3 4
  fim_cena
  esperar_lider 2
fi

# ---------------------------------------------------------------------------
if deve 7; then
  cena "testes-falhas.png" "Cena 7 - testes de falha reproduziveis (3 rodadas, ~4 min)"
  passo "cd agencia && uv run python testes_falhas.py --repeticoes 3"
  (cd "$AGDIR" && uv run --quiet python testes_falhas.py --repeticoes 3 2>&1 | tail -45)
  fim_cena
fi

clear
echo "Fim do tour. Prints de containers e LocalStack: ver evidencias/sprint4/README.md."
