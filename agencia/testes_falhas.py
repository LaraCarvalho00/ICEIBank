"""Testes de falha reproduzíveis do 2PC (Sprint 4).

Sobe as 3 agências como PROCESSOS SEPARADOS (uvicorn de verdade, cada uma com a
sua pasta de dados), executa os cenários abaixo e derruba tudo no fim. As
quedas são injetadas em pontos exatos do protocolo (``POST /2pc/falhas``, ver
``src/services/falhas.py``): o processo morre com ``os._exit(1)`` e o script o
sobe de novo, como faria a política ``restart`` do docker compose.

    cd agencia
    uv run python testes_falhas.py                 # 1 rodada
    uv run python testes_falhas.py --repeticoes 3  # 3 rodadas, do zero
    uv run python testes_falhas.py --manter-dados  # não apaga a pasta temporária

Usa as portas 4100-4102 (OFFSET=100) para não brigar com agências de
desenvolvimento rodando nas 4000-4002. Não precisa de RabbitMQ nem de Docker.

Cenários:
  1  persistência: contas sobrevivem ao reinício
  2  COMMIT com coordenador terceiro (líder 2, contas nas agências 0 e 1)
  3  COMMIT com o coordenador também participante (origem na agência 2)
  4  ABORT por saldo insuficiente
  5  ABORT por conta de destino inexistente
  6  idempotência (mesmo idTransacao duas vezes)
  7  segredo entre agências nas rotas internas
  8  participante fora do ar -> ABORT e reserva liberada
  9  queda do participante antes de votar
 10  queda do participante depois de votar SIM (em dúvida -> consulta -> ABORT)
 11  queda do coordenador antes de decidir (aborto presumido + bloqueio)
 12  queda do coordenador depois de decidir COMMIT (bloqueio -> reentrega)
 13  queda do coordenador no meio da fase 2
 14  queda do participante antes de aplicar o COMMIT
 15  transferências concorrentes na mesma conta (reservas)
 16  invariante final: dinheiro conservado, nada em dúvida, tudo encerrado
"""
import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

AQUI = os.path.dirname(os.path.abspath(__file__))
OFFSET = 100
PORTAS = [4000 + OFFSET + i for i in range(3)]
SEGREDO = "segredo-de-teste-entre-agencias"
CABECALHO_SEGREDO = "X-Segredo-Agencia"
SALDO_INICIAL = 1000.0
CONTAS = [0, 1, 2, 3, 4, 5]  # 0,3 -> ag 0 | 1,4 -> ag 1 | 2,5 -> ag 2

AMBIENTE = {
    "OFFSET": str(OFFSET),
    "MENSAGERIA": "0",
    "SNS_TOPICO_ARN": "",
    "SEGREDO_INTERNO": SEGREDO,
    "JWT_SEGREDO": "jwt-de-teste-" + uuid.uuid4().hex,
    "HEARTBEAT_INTERVALO": "1",
    "HEARTBEAT_FALHAS": "2",
    "PRAZO_VOTO_S": "2",
    "INTERVALO_REENTREGA_S": "1",
    "INTERVALO_DUVIDA_S": "1",
}


def url(i: int) -> str:
    return f"http://127.0.0.1:{PORTAS[i]}"


class Cluster:
    def __init__(self, pasta: str):
        self.pasta = pasta
        self.processos: dict[int, subprocess.Popen] = {}

    def subir(self, i: int) -> None:
        dados = os.path.join(self.pasta, f"agencia-{i}")
        os.makedirs(dados, exist_ok=True)
        env = {**os.environ, **AMBIENTE, "AGENCIA_ID": str(i), "DATA_DIR": dados}
        env.pop("AGENCIA_URLS", None)
        saida = open(os.path.join(self.pasta, f"agencia-{i}.out"), "a")
        self.processos[i] = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "src.main:app", "--port", str(PORTAS[i]), "--log-level", "warning"],
            cwd=AQUI, env=env, stdout=saida, stderr=subprocess.STDOUT,
        )
        esperar(lambda: _no_ar(i), 20, f"agencia {i} subir")

    def derrubar(self, i: int) -> None:
        p = self.processos.get(i)
        if p and p.poll() is None:
            p.send_signal(signal.SIGKILL)
            p.wait(5)
        esperar(lambda: not _no_ar(i), 5, f"agencia {i} cair")

    def esperar_morte(self, i: int) -> int:
        """Espera o processo morrer sozinho (queda injetada) e devolve o código de saída."""
        esperar(lambda: self.processos[i].poll() is not None, 15, f"agencia {i} cair pela falha injetada")
        return self.processos[i].returncode

    def derrubar_tudo(self) -> None:
        for i in list(self.processos):
            p = self.processos[i]
            if p.poll() is None:
                p.send_signal(signal.SIGKILL)
                p.wait(5)


def _no_ar(i: int) -> bool:
    try:
        return httpx.get(url(i) + "/saude", timeout=0.5).status_code == 200
    except httpx.HTTPError:
        return False


def esperar(condicao, prazo: float, o_que: str) -> None:
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        try:
            if condicao():
                return
        except (httpx.HTTPError, KeyError):
            pass
        time.sleep(0.2)
    raise AssertionError(f"tempo esgotado esperando: {o_que}")


# --- clientes ------------------------------------------------------------------------

TOKEN: str | None = None


def login() -> None:
    global TOKEN
    r = httpx.post(url(0) + "/auth/login", json={"usuario": "lara", "senha": "iceibank"})
    TOKEN = r.json()["access_token"]


def api(i: int, metodo: str, caminho: str, corpo: dict | None = None, timeout: float = 20) -> httpx.Response:
    return httpx.request(metodo, url(i) + caminho, json=corpo,
                         headers={"Authorization": f"Bearer {TOKEN}"}, timeout=timeout)


def interno(i: int, metodo: str, caminho: str, corpo: dict | None = None) -> httpx.Response:
    return httpx.request(metodo, url(i) + caminho, json=corpo, headers={CABECALHO_SEGREDO: SEGREDO}, timeout=5)


def conta(id_conta: int) -> dict:
    r = api(id_conta % 3, "GET", f"/contas/{id_conta}")
    assert r.status_code == 200, r.text
    return r.json()


def saldo(id_conta: int) -> float:
    return conta(id_conta)["saldo"]


def saldos() -> dict[int, float]:
    return {c: saldo(c) for c in CONTAS}


def transferir(origem: int, destino: int, valor: float, id_tx: str | None = None) -> httpx.Response:
    corpo = {"idOrigem": origem, "idDestino": destino, "valor": valor}
    if id_tx:
        corpo["idTransacao"] = id_tx
    return api(origem % 3, "POST", "/transferencias", corpo)


def transacoes(i: int) -> dict:
    return api(i, "GET", "/2pc/transacoes").json()


def tx_participante(i: int, id_tx: str) -> dict | None:
    return next((t for t in transacoes(i)["comoParticipante"] if t["idTransacao"] == id_tx), None)


def tx_coordenador(i: int, id_tx: str) -> dict | None:
    return next((t for t in transacoes(i)["comoCoordenador"] if t["idTransacao"] == id_tx), None)


def lider_de(i: int) -> int | None:
    return httpx.get(url(i) + "/bully/lider", timeout=1).json()["liderAtual"]


def esperar_lider(lider: int, agencias=(0, 1, 2)) -> None:
    esperar(lambda: all(lider_de(i) == lider for i in agencias), 20, f"todas reconhecerem a lider {lider}")


def armar(i: int, ponto: str) -> None:
    r = interno(i, "POST", "/2pc/falhas", {"ponto": ponto})
    assert r.status_code == 200 and r.json()["armado"] == ponto, r.text


def novo_id() -> str:
    return "tx-" + uuid.uuid4().hex[:12]


# --- verificações ----------------------------------------------------------------------

class Placar:
    def __init__(self):
        self.ok = 0
        self.falhas: list[str] = []

    def checar(self, condicao: bool, descricao: str) -> None:
        if condicao:
            self.ok += 1
            print(f"    [ok]    {descricao}")
        else:
            self.falhas.append(descricao)
            print(f"    [FALHA] {descricao}")


def cenario(titulo: str):
    print(f"\n== {titulo}")


def rodada(pasta: str) -> Placar:
    p = Placar()
    c = Cluster(pasta)
    try:
        for i in range(3):
            c.subir(i)
        login()
        esperar_lider(2)

        for id_conta in CONTAS:
            r = api(id_conta % 3, "POST", "/contas",
                    {"id": id_conta, "nomeAluno": f"Aluno {id_conta}", "saldoInicial": SALDO_INICIAL})
            assert r.status_code == 201, r.text
        total_inicial = SALDO_INICIAL * len(CONTAS)

        # 1 ------------------------------------------------------------------------
        cenario("1 persistencia: contas sobrevivem ao reinicio da agencia 0")
        api(0, "POST", "/contas/0/depositar", {"valor": 50})
        api(0, "POST", "/contas/0/sacar", {"valor": 50})
        c.derrubar(0)
        c.subir(0)
        p.checar(saldo(0) == SALDO_INICIAL and saldo(3) == SALDO_INICIAL, "contas 0 e 3 continuam com 1000 depois do kill -9")
        esperar_lider(2)

        # 2 ------------------------------------------------------------------------
        cenario("2 COMMIT: conta 0 (ag 0) -> conta 1 (ag 1), coordenador = lider 2")
        r = transferir(0, 1, 100)
        corpo = r.json()
        p.checar(r.status_code == 200 and corpo["status"] == "CONFIRMADA", f"200 CONFIRMADA (veio {r.status_code})")
        p.checar(corpo.get("coordenador") == 2, "coordenada pela lider (agencia 2)")
        p.checar(saldo(0) == 900 and saldo(1) == 1100, "saldos 900 / 1100")
        id_tx = corpo["idTransacao"]
        esperar(lambda: tx_coordenador(2, id_tx)["estado"] == "ENCERRADA", 5, "coordenador encerrar")
        p.checar(tx_participante(0, id_tx)["estado"] == "CONFIRMADA" and tx_participante(1, id_tx)["estado"] == "CONFIRMADA",
                 "os dois participantes CONFIRMADA")

        # 3 ------------------------------------------------------------------------
        cenario("3 COMMIT com a lider tambem participante: conta 2 (ag 2) -> conta 3 (ag 0)")
        r = transferir(2, 3, 200)
        p.checar(r.status_code == 200, f"200 (veio {r.status_code})")
        p.checar(saldo(2) == 800 and saldo(3) == 1200, "saldos 800 / 1200")

        # 4 ------------------------------------------------------------------------
        cenario("4 ABORT por saldo insuficiente")
        antes = saldos()
        r = transferir(4, 0, 5000)
        p.checar(r.status_code == 422 and r.json()["status"] == "ABORTADA", f"422 ABORTADA (veio {r.status_code})")
        p.checar("insuficiente" in r.json().get("detail", ""), "motivo cita saldo insuficiente")
        p.checar(saldos() == antes and conta(4)["saldoReservado"] == 0, "nenhum saldo mudou, nada reservado")

        # 5 ------------------------------------------------------------------------
        cenario("5 ABORT por conta de destino inexistente (conta 7, ag 1)")
        antes = saldos()
        r = transferir(0, 7, 10)
        p.checar(r.status_code == 422 and "nao encontrada" in r.json().get("detail", ""), f"422 conta nao encontrada (veio {r.status_code})")
        p.checar(saldos() == antes and conta(0)["saldoReservado"] == 0, "reserva da origem liberada")

        # 6 ------------------------------------------------------------------------
        cenario("6 idempotencia: mesma transferencia (mesmo idTransacao) enviada duas vezes")
        id_tx = novo_id()
        r1 = transferir(3, 4, 30, id_tx)
        r2 = transferir(3, 4, 30, id_tx)
        p.checar(r1.status_code == 200 and r2.status_code == 200, "as duas chamadas respondem 200")
        p.checar(r2.json().get("repetida") is True, "a segunda e reconhecida como repetida")
        p.checar(saldo(3) == 1170 and saldo(4) == 1030, "debitado/creditado UMA vez so (1170 / 1030)")

        # 7 ------------------------------------------------------------------------
        cenario("7 rotas internas exigem o segredo entre agencias")
        corpo_prep = {"idTransacao": novo_id(), "coordenador": 2, "papel": "CREDITO", "idConta": 1,
                      "valor": 1, "vetor": [0, 0, 0]}
        sem = httpx.post(url(1) + "/2pc/preparar", json=corpo_prep, timeout=5)
        errado = httpx.post(url(1) + "/2pc/preparar", json=corpo_prep, headers={CABECALHO_SEGREDO: "chute"}, timeout=5)
        jwt = api(1, "POST", "/2pc/preparar", corpo_prep)
        bully = httpx.post(url(1) + "/bully/coordenador", json={"liderId": 0, "vetor": [0, 0, 0]}, timeout=5)
        p.checar(sem.status_code == 401, f"sem segredo -> 401 (veio {sem.status_code})")
        p.checar(errado.status_code == 403, f"segredo errado -> 403 (veio {errado.status_code})")
        p.checar(jwt.status_code == 401, f"JWT de usuario nao serve como segredo -> 401 (veio {jwt.status_code})")
        p.checar(bully.status_code == 401, f"Bully tambem protegido -> 401 (veio {bully.status_code})")

        # 8 ------------------------------------------------------------------------
        cenario("8 participante (ag 1) fora do ar -> ABORT")
        c.derrubar(1)
        antes0 = saldo(0)
        r = transferir(0, 1, 10)
        p.checar(r.status_code == 422 and "SEM_RESPOSTA" in r.json().get("detail", ""), f"422 com SEM_RESPOSTA (veio {r.status_code})")
        p.checar(saldo(0) == antes0 and conta(0)["saldoReservado"] == 0, "origem intacta, reserva liberada")
        c.subir(1)
        esperar_lider(2)
        id_ab = r.json()["idTransacao"]
        esperar(lambda: tx_coordenador(2, id_ab)["estado"] == "ENCERRADA", 10, "ABORT reentregue a ag 1 que voltou")
        p.checar(True, "coordenador reentregou o ABORT quando a ag 1 voltou (ENCERRADA)")

        # 9 ------------------------------------------------------------------------
        cenario("9 participante (ag 1) cai ao receber o PREPARAR, antes de votar")
        antes = {0: saldo(0), 4: saldo(4)}
        armar(1, "part-antes-votar")
        r = transferir(0, 4, 10)
        p.checar(r.status_code == 422, f"422 (veio {r.status_code})")
        p.checar(c.esperar_morte(1) == 1, "agencia 1 morreu no ponto injetado")
        c.subir(1)
        esperar_lider(2)
        p.checar(saldo(0) == antes[0] and saldo(4) == antes[4], "saldos inalterados")
        p.checar(tx_participante(1, r.json()["idTransacao"]) is None, "ag 1 nao tem registro (nunca gravou o voto)")

        # 10 -----------------------------------------------------------------------
        cenario("10 participante (ag 1) grava SIM e cai antes de responder -> em duvida -> ABORT")
        antes = {0: saldo(0), 1: saldo(1)}
        armar(1, "part-apos-votar")
        r = transferir(0, 1, 10)
        id_tx = r.json()["idTransacao"]
        p.checar(r.status_code == 422, f"coordenador nao recebeu o voto -> 422 (veio {r.status_code})")
        c.esperar_morte(1)
        c.subir(1)
        esperar(lambda: tx_participante(1, id_tx)["estado"] == "ABORTADA", 10, "ag 1 resolver a duvida")
        t = tx_participante(1, id_tx)
        p.checar(t["voto"] == "SIM" and t["decididaVia"] in ("consulta-ao-coordenador", "coordenador"),
                 f"ag 1 lembrou do SIM e resolveu para ABORT (via {t['decididaVia']})")
        p.checar(saldo(0) == antes[0] and saldo(1) == antes[1] and conta(1)["saldoReservado"] == 0, "nada mudou")
        esperar_lider(2)

        # 11 -----------------------------------------------------------------------
        cenario("11 coordenador (ag 2) cai ANTES de decidir -> participantes bloqueados -> aborto presumido")
        antes = {0: saldo(0), 1: saldo(1)}
        armar(2, "coord-antes-decidir")
        id_tx = novo_id()
        r = transferir(0, 1, 100, id_tx)
        p.checar(r.status_code == 504 and r.json()["status"] == "INCERTA", f"cliente recebe 504 INCERTA (veio {r.status_code})")
        c.esperar_morte(2)
        p.checar(tx_participante(0, id_tx)["estado"] == "PREPARADA" and tx_participante(1, id_tx)["estado"] == "PREPARADA",
                 "os dois participantes ficaram PREPARADA (em duvida)")
        p.checar(conta(0)["saldoReservado"] == 100, "R$ 100 reservados na conta 0")
        saque = api(0, "POST", "/contas/0/sacar", {"valor": conta(0)["saldo"] - 50})
        p.checar(saque.status_code == 400, "saque que usaria o dinheiro reservado e recusado (bloqueio)")
        esperar_lider(1, (0, 1))
        time.sleep(3)
        p.checar(tx_participante(0, id_tx)["estado"] == "PREPARADA",
                 "mesmo com a nova lider (1), a duvida continua: so o coordenador da transacao decide")
        c.subir(2)
        esperar(lambda: tx_participante(0, id_tx)["estado"] == "ABORTADA" and tx_participante(1, id_tx)["estado"] == "ABORTADA",
                10, "participantes resolverem")
        p.checar(tx_coordenador(2, id_tx)["decisao"] == "ABORT", "coordenador aplicou o aborto presumido ao voltar")
        p.checar(saldo(0) == antes[0] and saldo(1) == antes[1] and conta(0)["saldoReservado"] == 0, "saldos intactos, reserva liberada")
        esperar_lider(2)
        r = transferir(0, 1, 100, id_tx)
        p.checar(r.status_code == 422 and r.json()["repetida"], "reenviar o mesmo idTransacao confirma: ABORTADA")

        # 12 -----------------------------------------------------------------------
        cenario("12 coordenador (ag 2) grava COMMIT e cai antes de avisar -> bloqueio -> reentrega")
        antes = {0: saldo(0), 1: saldo(1)}
        armar(2, "coord-apos-decidir")
        id_tx = novo_id()
        r = transferir(0, 1, 100, id_tx)
        p.checar(r.status_code == 504, f"cliente recebe 504 (veio {r.status_code})")
        c.esperar_morte(2)
        time.sleep(2)
        p.checar(saldo(0) == antes[0] and saldo(1) == antes[1], "enquanto o coordenador esta fora, nada foi aplicado")
        p.checar(tx_participante(0, id_tx)["estado"] == "PREPARADA" and tx_participante(1, id_tx)["estado"] == "PREPARADA",
                 "participantes bloqueados em duvida")
        c.subir(2)
        esperar(lambda: saldo(1) == antes[1] + 100 and saldo(0) == antes[0] - 100, 10,
                "debito e credito aplicados depois da volta do coordenador")
        p.checar(saldo(0) == antes[0] - 100 and saldo(1) == antes[1] + 100, "COMMIT aplicado nos dois lados apos a recuperacao")
        esperar(lambda: tx_coordenador(2, id_tx)["estado"] == "ENCERRADA", 10, "coordenador encerrar")
        esperar_lider(2)

        # 13 -----------------------------------------------------------------------
        cenario("13 coordenador (ag 2) avisa so o 1o participante e cai")
        antes = {0: saldo(0), 1: saldo(1)}
        armar(2, "coord-durante-fase2")
        id_tx = novo_id()
        transferir(0, 1, 40, id_tx)
        c.esperar_morte(2)
        estados = (tx_participante(0, id_tx)["estado"], tx_participante(1, id_tx)["estado"])
        p.checar(estados == ("CONFIRMADA", "PREPARADA"), f"origem CONFIRMADA, destino ainda PREPARADA {estados}")
        p.checar(saldo(0) == antes[0] - 40 and saldo(1) == antes[1], "estado intermediario visivel: debitado, nao creditado")
        c.subir(2)
        esperar(lambda: saldo(1) == antes[1] + 40, 10, "destino creditado")
        p.checar(True, "apos a volta do coordenador o destino foi creditado (atomicidade restaurada)")
        esperar_lider(2)

        # 14 -----------------------------------------------------------------------
        cenario("14 participante de destino (ag 1) cai antes de aplicar o COMMIT")
        antes = {3: saldo(3), 4: saldo(4)}
        armar(1, "part-antes-aplicar")
        r = transferir(3, 4, 25)
        id_tx = r.json()["idTransacao"]
        p.checar(r.status_code == 200 and r.json()["participantesSemConfirmacao"] == [1],
                 "COMMIT decidido: 200, com a ag 1 ainda sem confirmar")
        c.esperar_morte(1)
        c.subir(1)
        esperar(lambda: saldo(4) == antes[4] + 25, 10, "credito aplicado depois que a ag 1 voltou")
        time.sleep(2.5)  # dá tempo de reentregas repetidas chegarem
        p.checar(saldo(4) == antes[4] + 25 and saldo(3) == antes[3] - 25, "creditado exatamente UMA vez")
        esperar_lider(2)

        # 15 -----------------------------------------------------------------------
        cenario("15 transferencias concorrentes da mesma conta (reservas evitam saldo negativo)")
        disponivel = conta(5)["saldoDisponivel"]
        with ThreadPoolExecutor(10) as ex:
            respostas = list(ex.map(lambda _: transferir(5, 0, 300), range(10)))
        confirmadas = sum(1 for r in respostas if r.status_code == 200)
        p.checar(confirmadas == int(disponivel // 300), f"{confirmadas} de 10 confirmadas (cabiam {int(disponivel // 300)})")
        p.checar(saldo(5) >= 0 and saldo(5) == disponivel - 300 * confirmadas, f"saldo final {saldo(5)} nunca negativo")

        # 16 -----------------------------------------------------------------------
        cenario("16 invariante final")
        esperar(lambda: all(t["estado"] == "ENCERRADA" for i in range(3) for t in transacoes(i)["comoCoordenador"]),
                15, "todas as transacoes encerradas")
        total = sum(saldos().values())
        p.checar(abs(total - total_inicial) < 1e-6, f"dinheiro conservado: {total:.2f} == {total_inicial:.2f}")
        p.checar(all(t["estado"] != "PREPARADA" for i in range(3) for t in transacoes(i)["comoParticipante"]),
                 "nenhuma transacao em duvida")
        p.checar(all(conta(x)["saldoReservado"] == 0 for x in CONTAS), "nenhuma reserva pendurada")
    finally:
        c.derrubar_tudo()
    return p


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeticoes", type=int, default=1)
    parser.add_argument("--manter-dados", action="store_true")
    args = parser.parse_args()

    resultados = []
    for n in range(1, args.repeticoes + 1):
        pasta = tempfile.mkdtemp(prefix="iceibank-2pc-")
        print(f"\n######## rodada {n}/{args.repeticoes} (dados em {pasta})")
        try:
            resultados.append(rodada(pasta))
        except AssertionError as erro:
            print(f"\n!!! rodada {n} interrompida: {erro} (logs em {pasta})")
            resultados.append(None)
            args.manter_dados = True
        if not args.manter_dados:
            shutil.rmtree(pasta, ignore_errors=True)

    print("\n######## resumo")
    sucesso = True
    for n, p in enumerate(resultados, 1):
        if p is None:
            print(f"rodada {n}: INTERROMPIDA")
            sucesso = False
        else:
            print(f"rodada {n}: {p.ok} verificacoes ok, {len(p.falhas)} falha(s)")
            for f in p.falhas:
                print(f"   - {f}")
            sucesso &= not p.falhas
    sys.exit(0 if sucesso else 1)


if __name__ == "__main__":
    main()
