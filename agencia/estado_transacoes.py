"""Mostra o estado das transações 2PC em cada agência (Sprint 4).

Consulta ``GET /2pc/transacoes`` nas 3 agências e imprime, lado a lado, o que
cada uma sabe: como COORDENADORA (decisão, votos, quem ainda não confirmou) e
como PARTICIPANTE (voto, estado da promessa), além do saldo e do saldo
reservado de cada conta. Transações "em dúvida" (PREPARADA) aparecem marcadas.

    cd agencia
    uv run python estado_transacoes.py                # agências em localhost:4000-4002
    uv run python estado_transacoes.py --offset 100   # portas 4100-4102
    uv run python estado_transacoes.py --id tx-abc    # só uma transação
    uv run python estado_transacoes.py --vigiar 2     # repete a cada 2 s
"""
import argparse
import os
import time

import httpx

USUARIO = os.environ.get("ICEIBANK_USUARIO", "lara")
SENHA = os.environ.get("ICEIBANK_SENHA", "iceibank")


def _curto(id_tx: str) -> str:
    return id_tx if len(id_tx) <= 14 else id_tx[:8] + "…" + id_tx[-4:]


def _login(urls: list[str]) -> str | None:
    for u in urls:
        try:
            r = httpx.post(u + "/auth/login", json={"usuario": USUARIO, "senha": SENHA}, timeout=2)
            if r.status_code == 200:
                return r.json()["access_token"]
        except httpx.HTTPError:
            continue
    return None


def coletar(urls: list[str], token: str) -> dict[int, dict | None]:
    dados: dict[int, dict | None] = {}
    for i, u in enumerate(urls):
        try:
            r = httpx.get(u + "/2pc/transacoes", headers={"Authorization": f"Bearer {token}"}, timeout=2)
            dados[i] = r.json() if r.status_code == 200 else None
        except httpx.HTTPError:
            dados[i] = None
    return dados


def imprimir(dados: dict[int, dict | None], filtro: str | None) -> None:
    def casa(t: dict) -> bool:
        return filtro is None or t["idTransacao"].startswith(filtro)

    print("=" * 100)
    print(time.strftime("%H:%M:%S"), "- estado das transacoes 2PC")
    for i, d in dados.items():
        print("-" * 100)
        if d is None:
            print(f"AGENCIA {i}: FORA DO AR (as promessas dela estao no disco e voltam com ela)")
            continue
        armada = f"  [falha armada: {d['falhaArmada']}]" if d.get("falhaArmada") else ""
        print(f"AGENCIA {i}{armada}")

        contas = d["contas"]
        if contas:
            print("  contas:  " + "   ".join(
                f"#{c['id']} saldo {c['saldo']:.2f}" + (f" (reservado {c['saldoReservado']:.2f})" if c["saldoReservado"] else "")
                for c in contas))

        coord = [t for t in d["comoCoordenador"] if casa(t)]
        if coord:
            print("  como COORDENADORA:")
            print(f"    {'transacao':<16}{'origem->destino':<18}{'valor':>9}  {'estado':<10}{'decisao':<8}votos / sem confirmacao")
            for t in coord:
                votos = " ".join(f"ag{a}={v['voto']}" for a, v in sorted(t["votos"].items())) or "-"
                pend = [a for a, ok in t["confirmacoes"].items() if not ok]
                extra = f" | aguardando ag {','.join(pend)}" if pend and t["decisao"] else ""
                andamento = " (em andamento)" if t.get("emAndamento") else ""
                print(f"    {_curto(t['idTransacao']):<16}{str(t['idOrigem']) + ' -> ' + str(t['idDestino']):<18}"
                      f"{t['valor']:>9.2f}  {t['estado']:<10}{t['decisao'] or '-':<8}{votos}{extra}{andamento}")

        part = [t for t in d["comoParticipante"] if casa(t)]
        if part:
            print("  como PARTICIPANTE:")
            print(f"    {'transacao':<16}{'papel':<9}{'conta':>6}{'valor':>10}  {'voto':<5}{'estado':<12}coordenadora")
            for t in part:
                duvida = "  <-- EM DUVIDA" if t["estado"] == "PREPARADA" else ""
                print(f"    {_curto(t['idTransacao']):<16}{t['papel']:<9}{t['idConta']:>6}{t['valor']:>10.2f}  "
                      f"{t['voto']:<5}{t['estado']:<12}ag {t['coordenador']}{duvida}")
        outbox = d.get("outbox") or []
        if outbox:
            pend = [e for e in outbox if not e["publicado"]]
            print(f"  OUTBOX (comprovantes p/ SNS): {len(outbox) - len(pend)} publicado(s), {len(pend)} pendente(s)"
                  + "".join(f"\n    pendente {_curto(e['idEvento'])} tentativas={e['tentativas']} erro={e['ultimoErro']}"
                            for e in pend))
        if not coord and not part:
            print("  (nenhuma transacao)")

    vivas = [d for d in dados.values() if d is not None]
    total = sum(c["saldo"] for d in vivas for c in d["contas"])
    em_duvida = sum(1 for d in vivas for t in d["comoParticipante"] if t["estado"] == "PREPARADA")
    print("-" * 100)
    print(f"total em contas (agencias no ar): {total:.2f}   |   promessas em duvida: {em_duvida}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Estado das transacoes 2PC em cada agencia")
    parser.add_argument("--offset", type=int, default=int(os.environ.get("OFFSET", "0")))
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--id", help="prefixo do idTransacao para filtrar")
    parser.add_argument("--vigiar", type=float, help="repete a cada N segundos")
    args = parser.parse_args()

    urls = [f"http://{args.host}:{4000 + args.offset + i}" for i in range(3)]
    while True:
        token = _login(urls)
        if token is None:
            print("nenhuma agencia respondeu ao login")
        else:
            imprimir(coletar(urls, token), args.id)
        if not args.vigiar:
            break
        time.sleep(args.vigiar)


if __name__ == "__main__":
    main()
