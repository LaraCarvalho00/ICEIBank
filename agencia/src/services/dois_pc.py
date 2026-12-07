"""Two-Phase Commit (2PC) para transferências entre agências (Sprint 4).

O problema (desde o Sprint 1): a transferência entre agências debitava a origem
e SÓ DEPOIS mandava o crédito. Uma queda entre as duas etapas fazia o dinheiro
sumir. Com o 2PC, débito e crédito acontecem os dois ou nenhum.

Papéis:

- **Coordenador**: a agência LÍDER eleita pelo Bully (Sprint 3) no momento em
  que a transferência chega. Ela conduz a transação, mas não precisa ser dona
  de nenhuma das contas.
- **Participantes**: as duas agências envolvidas - a dona da conta de origem
  (papel ``DEBITO``) e a dona da conta de destino (papel ``CREDITO``). Se a
  líder for uma delas, ela é coordenadora E participante (fala consigo mesma
  pela mesma rota HTTP, para o protocolo ser um só).

Fase 1 - votação (``POST /2pc/preparar``):
  o coordenador grava a transação (``INICIADA``) e pede o voto de cada
  participante. O participante valida (a conta existe aqui? para o débito: o
  saldo DISPONÍVEL cobre o valor?) e, se puder, RESERVA o valor e grava a
  promessa em disco ANTES de responder SIM. Daí em diante ele não pode mais
  mudar de ideia sozinho. Quem não responde dentro de ``PRAZO_VOTO`` segundos
  conta como NÃO.

Fase 2 - decisão (``POST /2pc/decidir``):
  COMMIT só se TODOS votaram SIM; senão ABORT. O coordenador grava a decisão
  em disco - esse é o PONTO DE COMMIT da transação - e só então avisa os
  participantes. COMMIT: o participante aplica o débito/crédito e libera a
  reserva. ABORT: só libera a reserva. Quem não confirmar recebe a decisão de
  novo a cada ``INTERVALO_REENTREGA`` segundos, até confirmar.

Idempotência: toda mensagem leva o ``idTransacao``. PREPARAR repetido devolve
o mesmo voto; DECIDIR repetido é ignorado; a transferência repetida com o mesmo
``idTransacao`` devolve o resultado já decidido em vez de transferir de novo.

Recuperação:

- **Coordenador (aborto presumido)**: ao reiniciar, toda transação que ficou
  ``INICIADA`` sem decisão gravada é ABORTADA - como ninguém pode ter recebido
  COMMIT sem a decisão estar no disco, abortar é sempre seguro. Transações já
  decididas e não encerradas voltam a ser reentregues. Pergunta sobre uma
  transação que o coordenador não conhece também responde ABORT.
- **Participante (consulta ao coordenador)**: uma promessa ``PREPARADA`` sem
  decisão há mais de ``INTERVALO_DUVIDA`` segundos está "em dúvida". O
  participante pergunta ao coordenador DAQUELA transação (gravado no registro,
  não a líder atual) ``GET /2pc/transacoes/<id>/decisao``. Se o coordenador
  estiver fora do ar, a reserva continua presa: esse é o BLOQUEIO do 2PC, que
  este sprint observa mas não resolve.
"""
import os
import threading
import time
import uuid

import httpx

from .. import config, estado
from ..estado import ID_AGENCIA, registro, relogio, trava_contas
from ..seguranca import cabecalho_interno
from . import falhas, nuvem

PRAZO_VOTO = float(os.environ.get("PRAZO_VOTO_S", "2"))
TIMEOUT_DECISAO = float(os.environ.get("TIMEOUT_DECISAO_S", "2"))
INTERVALO_REENTREGA = float(os.environ.get("INTERVALO_REENTREGA_S", "3"))
INTERVALO_DUVIDA = float(os.environ.get("INTERVALO_DUVIDA_S", "3"))

COMMIT, ABORT = "COMMIT", "ABORT"

# Transações que ESTE processo está conduzindo agora (ainda na fase 1). Fica
# só em memória de propósito: depois de um reinício o conjunto está vazio, e é
# isso que faz a recuperação aplicar o aborto presumido às INICIADAS.
_em_andamento: set[str] = set()

# Quando cada promessa foi feita (relógio monotônico, só em memória). Promessas
# carregadas do disco não aparecem aqui e são consideradas "velhas": logo na
# subida o participante já pergunta ao coordenador.
_preparada_em: dict[str, float] = {}
_consultas_sem_resposta: dict[str, int] = {}


class ErroProtocolo(Exception):
    def __init__(self, status: int, detalhe: str):
        super().__init__(detalhe)
        self.status = status
        self.detalhe = detalhe


def novo_id_transacao() -> str:
    return str(uuid.uuid4())


# --- HTTP entre agências ------------------------------------------------------------

def _post(id_agencia: int, caminho: str, corpo: dict, timeout: float) -> dict | None:
    """``None`` = sem resposta válida (fora do ar, timeout, queda no meio)."""
    try:
        r = httpx.post(
            config.url_agencia(id_agencia) + caminho,
            json=corpo,
            headers=cabecalho_interno(ID_AGENCIA),
            timeout=timeout,
        )
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        return None


def _get(id_agencia: int, caminho: str, timeout: float) -> dict | None:
    try:
        r = httpx.get(
            config.url_agencia(id_agencia) + caminho,
            headers=cabecalho_interno(ID_AGENCIA),
            timeout=timeout,
        )
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        return None


# =====================================================================================
# COORDENADOR
# =====================================================================================

def coordenar(id_transacao: str, id_origem: int, id_destino: int, valor: float) -> tuple[int, dict]:
    """Conduz uma transferência entre agências. Devolve ``(status_http, corpo)``:
    200 se confirmada, 422 se abortada."""
    ag_origem = config.agencia_responsavel(id_origem)
    ag_destino = config.agencia_responsavel(id_destino)
    if ag_origem == ag_destino:
        raise ErroProtocolo(400, "Origem e destino na mesma agencia: nao e uma transacao distribuida.")

    with trava_contas:
        existente = estado.transacoes_coordenador.get(id_transacao)
        if existente is not None:
            if existente["decisao"] is not None:
                return _resposta(existente, repetida=True)
            raise ErroProtocolo(409, f"Transacao {id_transacao} ja esta em andamento.")

        rec = {
            "idTransacao": id_transacao,
            "coordenador": ID_AGENCIA,
            "idOrigem": id_origem,
            "idDestino": id_destino,
            "valor": valor,
            "participantes": {str(ag_origem): "DEBITO", str(ag_destino): "CREDITO"},
            "votos": {},
            "decisao": None,
            "motivo": None,
            "estado": "INICIADA",
            "confirmacoes": {str(ag_origem): False, str(ag_destino): False},
            "criadaEm": estado.agora(),
            "decididaEm": None,
            "encerradaEm": None,
        }
        estado.transacoes_coordenador[id_transacao] = rec
        _em_andamento.add(id_transacao)
        estado.salvar()  # grava ANTES de pedir votos: a recuperação sabe a quem avisar
        registro.registrar(
            "COORD_INICIADA",
            relogio.evento_local(),
            {"idTransacao": id_transacao, "idOrigem": id_origem, "idDestino": id_destino,
             "valor": valor, "participantes": rec["participantes"]},
        )

    try:
        votos = _fase_votacao(rec)
        falhas.ponto("coord-antes-decidir", {"idTransacao": id_transacao, "votos": votos})

        recusas = {ag: v for ag, v in votos.items() if v["voto"] != "SIM"}
        if recusas:
            motivo = "; ".join(f"agencia {ag}: {v['voto']} ({v.get('motivo') or '-'})" for ag, v in recusas.items())
            _decidir(id_transacao, ABORT, motivo)
        else:
            _decidir(id_transacao, COMMIT, "todos os participantes votaram SIM")

        falhas.ponto("coord-apos-decidir", {"idTransacao": id_transacao})
        _fase_decisao(id_transacao, ao_vivo=True)
        if not nuvem.USAR_OUTBOX:
            # Sem outbox (OUTBOX=0): publica direto, no fim. Uma queda entre a
            # decisão e esta linha perde o comprovante (Parte F, Pergunta 3).
            with trava_contas:
                rec_final = dict(estado.transacoes_coordenador[id_transacao])
            if rec_final["decisao"] == COMMIT:
                nuvem.publicar_comprovante_direto(rec_final)
    finally:
        with trava_contas:
            _em_andamento.discard(id_transacao)

    with trava_contas:
        return _resposta(estado.transacoes_coordenador[id_transacao])


def _fase_votacao(rec: dict) -> dict:
    """Pede o voto dos participantes em paralelo. Sem resposta no prazo = NÃO."""
    votos: dict[str, dict] = {}
    ts = relogio.ao_enviar()

    def pedir(ag: str, papel: str) -> None:
        id_conta = rec["idOrigem"] if papel == "DEBITO" else rec["idDestino"]
        resposta = _post(
            int(ag),
            "/2pc/preparar",
            {"idTransacao": rec["idTransacao"], "coordenador": ID_AGENCIA, "papel": papel,
             "idConta": id_conta, "valor": rec["valor"], "vetor": ts},
            timeout=PRAZO_VOTO,
        )
        if resposta is None or resposta.get("voto") not in ("SIM", "NAO"):
            votos[ag] = {"voto": "SEM_RESPOSTA", "motivo": f"sem resposta em {PRAZO_VOTO:g} s"}
        else:
            votos[ag] = {"voto": resposta["voto"], "motivo": resposta.get("motivo")}
            if isinstance(resposta.get("vetor"), list):
                relogio.ao_receber(resposta["vetor"])

    threads = [threading.Thread(target=pedir, args=item, daemon=True) for item in rec["participantes"].items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with trava_contas:
        rec["votos"] = votos
    registro.registrar("COORD_VOTOS", relogio.evento_local(), {"idTransacao": rec["idTransacao"], "votos": votos})
    return votos


def _decidir(id_transacao: str, decisao: str, motivo: str) -> None:
    """Grava a decisão em disco: o PONTO DE COMMIT da transação."""
    with trava_contas:
        rec = estado.transacoes_coordenador[id_transacao]
        if rec["decisao"] is not None:
            return
        rec["decisao"] = decisao
        rec["motivo"] = motivo
        rec["estado"] = "DECIDIDA"
        rec["decididaEm"] = estado.agora()
        if decisao == COMMIT and nuvem.habilitada() and nuvem.USAR_OUTBOX:
            # Funcionalidade adicional (padrão outbox): o evento do comprovante
            # entra no MESMO arquivo e na MESMA gravação atômica da decisão.
            # Ou os dois ficam no disco, ou nenhum - não existe "decidiu mas
            # esqueceu de publicar". Quem publica é outra thread (nuvem.py).
            nuvem.enfileirar_no_outbox(rec)
        estado.salvar()
        registro.registrar(
            "COORD_DECISAO",
            relogio.evento_local(),
            {"idTransacao": id_transacao, "decisao": decisao, "motivo": motivo},
        )
    if decisao == COMMIT and nuvem.USAR_OUTBOX:
        nuvem.publicar_outbox_em_segundo_plano()  # não espera o próximo ciclo


def _fase_decisao(id_transacao: str, ao_vivo: bool = False) -> None:
    """Envia a decisão a cada participante que ainda não confirmou (em ordem,
    um de cada vez - é o que permite a falha ``coord-durante-fase2``)."""
    with trava_contas:
        rec = estado.transacoes_coordenador[id_transacao]
        decisao = rec["decisao"]
        pendentes = [ag for ag, ok in rec["confirmacoes"].items() if not ok]

    for i, ag in enumerate(pendentes):
        resposta = _post(
            int(ag),
            "/2pc/decidir",
            {"idTransacao": id_transacao, "decisao": decisao, "vetor": relogio.ao_enviar()},
            timeout=TIMEOUT_DECISAO,
        )
        if resposta is not None and resposta.get("ok"):
            with trava_contas:
                rec["confirmacoes"][ag] = True
                estado.salvar()
        if ao_vivo and i == 0:
            falhas.ponto("coord-durante-fase2", {"idTransacao": id_transacao, "avisada": ag})

    with trava_contas:
        if rec["estado"] != "ENCERRADA" and all(rec["confirmacoes"].values()):
            rec["estado"] = "ENCERRADA"
            rec["encerradaEm"] = estado.agora()
            estado.salvar()
            registro.registrar(
                "COORD_ENCERRADA", relogio.evento_local(), {"idTransacao": id_transacao, "decisao": decisao}
            )


def _resposta(rec: dict, repetida: bool = False) -> tuple[int, dict]:
    corpo = {
        "idTransacao": rec["idTransacao"],
        "coordenador": rec["coordenador"],
        "idOrigem": rec["idOrigem"],
        "idDestino": rec["idDestino"],
        "valor": rec["valor"],
        "votos": rec["votos"],
        "decisao": rec["decisao"],
        "estadoCoordenador": rec["estado"],
        "participantesSemConfirmacao": [int(a) for a, ok in rec["confirmacoes"].items() if not ok],
        "repetida": repetida,
    }
    if rec["decisao"] == COMMIT:
        return 200, {"status": "CONFIRMADA", "mensagem": "Transferencia confirmada (2PC).", **corpo}
    return 422, {"status": "ABORTADA", "detail": f"Transferencia abortada (2PC): {rec['motivo']}", **corpo}


def consultar_decisao(id_transacao: str) -> dict:
    """Um participante em dúvida pergunta a decisão (``GET /2pc/transacoes/<id>/decisao``)."""
    with trava_contas:
        rec = estado.transacoes_coordenador.get(id_transacao)
        if rec is None:
            # Aborto presumido: se eu não tenho registro, nunca decidi COMMIT.
            return {"idTransacao": id_transacao, "decisao": ABORT,
                    "motivo": "transacao desconhecida pelo coordenador (aborto presumido)",
                    "vetor": relogio.ao_enviar()}
        if rec["decisao"] is not None:
            return {"idTransacao": id_transacao, "decisao": rec["decisao"], "motivo": rec["motivo"],
                    "vetor": relogio.ao_enviar()}
        if id_transacao in _em_andamento:
            return {"idTransacao": id_transacao, "decisao": "PENDENTE", "vetor": relogio.ao_enviar()}
    # INICIADA, sem decisão e ninguém conduzindo: o coordenador reiniciou antes
    # de decidir. Decide agora: aborto presumido.
    _decidir(id_transacao, ABORT, "aborto presumido: coordenador caiu antes de decidir")
    return {"idTransacao": id_transacao, "decisao": ABORT,
            "motivo": "aborto presumido: coordenador caiu antes de decidir", "vetor": relogio.ao_enviar()}


def _recuperar_coordenador() -> None:
    with trava_contas:
        abertas = [
            t["idTransacao"]
            for t in estado.transacoes_coordenador.values()
            if t["estado"] != "ENCERRADA" and t["idTransacao"] not in _em_andamento
        ]
    for id_tx in abertas:
        with trava_contas:
            sem_decisao = estado.transacoes_coordenador[id_tx]["decisao"] is None
        if sem_decisao:
            registro.registrar("COORD_ABORTO_PRESUMIDO", relogio.evento_local(), {"idTransacao": id_tx})
            _decidir(id_tx, ABORT, "aborto presumido: coordenador caiu antes de decidir")
        _fase_decisao(id_tx)


# =====================================================================================
# PARTICIPANTE
# =====================================================================================

def preparar(id_transacao: str, coordenador: int, papel: str, id_conta: int, valor: float,
             vetor: list[int]) -> dict:
    """Fase 1 do lado do participante: valida, reserva, grava e vota."""
    with trava_contas:
        ts = relogio.ao_receber(vetor)
        rec = estado.transacoes_participante.get(id_transacao)
        if rec is not None:  # PREPARAR repetido (reenvio): mesmo voto de antes
            return {"idAgencia": ID_AGENCIA, "voto": rec["voto"], "motivo": rec.get("motivo"),
                    "repetido": True, "vetor": relogio.ao_enviar()}

        falhas.ponto("part-antes-votar", {"idTransacao": id_transacao})

        motivo = _validar_preparo(papel, id_conta, valor)
        voto = "NAO" if motivo else "SIM"
        rec = {
            "idTransacao": id_transacao,
            "coordenador": coordenador,
            "papel": papel,
            "idConta": id_conta,
            "valor": valor,
            "voto": voto,
            "motivo": motivo,
            # Quem vota NÃO já sabe o desfecho: a transação vai abortar.
            "estado": "PREPARADA" if voto == "SIM" else "ABORTADA",
            "criadaEm": estado.agora(),
            "atualizadaEm": estado.agora(),
        }
        estado.transacoes_participante[id_transacao] = rec
        estado.salvar()  # a promessa está no disco ANTES do SIM sair daqui
        _preparada_em[id_transacao] = time.monotonic()
        registro.registrar(
            "PART_VOTO",
            ts,
            {"idTransacao": id_transacao, "coordenador": coordenador, "papel": papel, "idConta": id_conta,
             "valor": valor, "voto": voto, "motivo": motivo},
        )

    if voto == "SIM":
        falhas.ponto("part-apos-votar", {"idTransacao": id_transacao})
    return {"idAgencia": ID_AGENCIA, "voto": voto, "motivo": motivo, "vetor": relogio.ao_enviar()}


def _validar_preparo(papel: str, id_conta: int, valor: float) -> str | None:
    """Motivo do NÃO, ou ``None`` se pode votar SIM."""
    if config.agencia_responsavel(id_conta) != ID_AGENCIA:
        return f"conta {id_conta} nao pertence a agencia {ID_AGENCIA}"
    conta = estado.contas.get(id_conta)
    if conta is None:
        return f"conta {id_conta} nao encontrada"
    if papel == "DEBITO":
        disponivel = conta["saldo"] - estado.saldo_reservado(id_conta)
        if disponivel < valor:
            return f"saldo disponivel insuficiente na conta {id_conta} ({disponivel:.2f} < {valor:.2f})"
    return None


def decidir(id_transacao: str, decisao: str, vetor: list[int] | None, origem: str = "coordenador") -> dict:
    """Fase 2 do lado do participante: aplica COMMIT ou ABORT (idempotente)."""
    with trava_contas:
        ts = relogio.ao_receber(vetor) if vetor else relogio.evento_local()
        rec = estado.transacoes_participante.get(id_transacao)
        if rec is None:
            if decisao == ABORT:
                # Nunca preparei (ex.: caí antes de votar): nada a desfazer.
                registro.registrar("PART_ABORT_SEM_REGISTRO", ts, {"idTransacao": id_transacao})
                return {"ok": True, "idAgencia": ID_AGENCIA, "estado": "DESCONHECIDA"}
            raise ErroProtocolo(409, f"COMMIT para a transacao {id_transacao}, que nunca foi preparada aqui.")

        final = "CONFIRMADA" if decisao == COMMIT else "ABORTADA"
        if rec["estado"] == final:  # decisão repetida (reentrega)
            return {"ok": True, "idAgencia": ID_AGENCIA, "estado": final, "repetida": True}
        if rec["estado"] != "PREPARADA":
            raise ErroProtocolo(409, f"Transacao {id_transacao} ja esta {rec['estado']}; decisao {decisao} conflitante.")

        falhas.ponto("part-antes-aplicar", {"idTransacao": id_transacao, "decisao": decisao})

        detalhes = {"idTransacao": id_transacao, "decisao": decisao, "papel": rec["papel"],
                    "idConta": rec["idConta"], "valor": rec["valor"], "via": origem}
        if decisao == COMMIT:
            conta = estado.contas[rec["idConta"]]
            conta["saldo"] += rec["valor"] if rec["papel"] == "CREDITO" else -rec["valor"]
            conta["vetor"] = ts
            detalhes["novoSaldo"] = conta["saldo"]
        rec["estado"] = final
        rec["atualizadaEm"] = estado.agora()
        rec["decididaVia"] = origem
        estado.salvar()
        _preparada_em.pop(id_transacao, None)
        _consultas_sem_resposta.pop(id_transacao, None)
        registro.registrar("PART_CONFIRMADA" if decisao == COMMIT else "PART_ABORTADA", ts, detalhes)
        return {"ok": True, "idAgencia": ID_AGENCIA, "estado": final}


def _recuperar_participante() -> None:
    """Resolve promessas em dúvida perguntando ao coordenador de cada uma."""
    agora = time.monotonic()
    with trava_contas:
        em_duvida = [
            (t["idTransacao"], t["coordenador"])
            for t in estado.transacoes_participante.values()
            if t["estado"] == "PREPARADA"
            and agora - _preparada_em.get(t["idTransacao"], 0.0) >= INTERVALO_DUVIDA
        ]
    for id_tx, coordenador in em_duvida:
        resposta = _get(coordenador, f"/2pc/transacoes/{id_tx}/decisao", timeout=TIMEOUT_DECISAO)
        if resposta is not None and resposta.get("decisao") in (COMMIT, ABORT):
            registro.registrar(
                "PART_DUVIDA_RESOLVIDA",
                relogio.evento_local(),
                {"idTransacao": id_tx, "coordenador": coordenador, "decisao": resposta["decisao"]},
            )
            try:
                decidir(id_tx, resposta["decisao"], resposta.get("vetor"), origem="consulta-ao-coordenador")
            except ErroProtocolo as erro:
                print(f"[2pc] erro ao aplicar decisao consultada de {id_tx}: {erro}", flush=True)
            continue

        n = _consultas_sem_resposta.get(id_tx, 0) + 1
        _consultas_sem_resposta[id_tx] = n
        if n == 1 or n % 10 == 0:  # evita encher o log enquanto está bloqueado
            registro.registrar(
                "PART_EM_DUVIDA",
                relogio.evento_local(),
                {"idTransacao": id_tx, "coordenador": coordenador, "consultas": n,
                 "resposta": (resposta or {}).get("decisao", "coordenador inalcancavel")},
            )


# =====================================================================================
# laço de recuperação (uma thread por agência)
# =====================================================================================

def _laco_recuperacao() -> None:
    time.sleep(1.0)  # deixa o uvicorn abrir a porta
    ultimo_coord = 0.0
    while True:
        try:
            if time.monotonic() - ultimo_coord >= INTERVALO_REENTREGA:
                ultimo_coord = time.monotonic()
                _recuperar_coordenador()
            _recuperar_participante()
            nuvem.publicar_outbox()  # funcionalidade adicional: outbox
        except Exception as erro:  # a thread não pode morrer por um erro pontual
            print(f"[2pc] erro na recuperacao: {erro!r}", flush=True)
        time.sleep(min(1.0, INTERVALO_DUVIDA))


def iniciar_recuperacao() -> threading.Thread:
    t = threading.Thread(target=_laco_recuperacao, name=f"recuperacao-2pc-{ID_AGENCIA}", daemon=True)
    t.start()
    return t


def resumo() -> dict:
    """Corpo de ``GET /2pc/transacoes``: o que esta agência sabe de cada transação."""
    with trava_contas:
        return {
            "idAgencia": ID_AGENCIA,
            "falhaArmada": falhas.armado(),
            "comoCoordenador": sorted(
                ({**t, "emAndamento": t["idTransacao"] in _em_andamento} for t in estado.transacoes_coordenador.values()),
                key=lambda t: t["criadaEm"],
            ),
            "comoParticipante": sorted(estado.transacoes_participante.values(), key=lambda t: t["criadaEm"]),
            "outbox": list(estado.outbox),
            "contas": [estado.visao_conta(c) for c in sorted(estado.contas.values(), key=lambda c: c["id"])],
        }
