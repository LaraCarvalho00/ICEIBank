"""Estado do processo - uma instância por agência.

Cada agência é o MESMO código, identificada pela variável de ambiente
``AGENCIA_ID`` (0, 1 ou 2). Este módulo é importado uma única vez por processo,
então ``relogio``, ``registro`` e as tabelas abaixo são singletons da agência.

Sprint 4: o estado deixou de viver só em memória. As tabelas abaixo são
carregadas de ``<DATA_DIR>/estado-agencia-<id>.json`` na subida e regravadas
(de forma atômica, ver ``persistencia.py``) por ``salvar()`` a cada mudança.
Regra de uso: alterar as tabelas e chamar ``salvar()`` SEMPRE dentro de
``trava_contas``, para o arquivo nunca registrar um estado intermediário.

O relógio vetorial NÃO é persistido: volta a zero quando a agência reinicia
(limitação conhecida, Parte A, Pergunta 3).
"""
import os
import threading
from datetime import datetime, timezone

from . import config, persistencia
from .services.registro_eventos import RegistroEventos
from .services.relogio_vetorial import RelogioVetorial

ID_AGENCIA = int(os.environ.get("AGENCIA_ID", "0"))

if not any(a["id"] == ID_AGENCIA for a in config.AGENCIAS):
    raise SystemExit(
        f"Agencia {ID_AGENCIA} nao configurada em config.py "
        f"(validas: {[a['id'] for a in config.AGENCIAS]})"
    )

# Instante em que este processo subiu: o log .jsonl acumula execuções
# anteriores, cujos vetores (que recomeçam do zero) não são comparáveis aos atuais.
INICIO_PROCESSO = datetime.now(timezone.utc).isoformat()

relogio = RelogioVetorial(ID_AGENCIA, config.NUMERO_AGENCIAS)
registro = RegistroEventos(f"agencia-{ID_AGENCIA}")

CAMINHO_ESTADO = os.path.join(persistencia.pasta_dados(), f"estado-agencia-{ID_AGENCIA}.json")

# id_conta -> {"id": int, "nomeAluno": str, "saldo": float, "vetor": list[int]}
# "vetor" é a VERSÃO da conta (Sprint 3, offline-first).
contas: dict[int, dict] = {}

# Sprint 4 - 2PC, papel de PARTICIPANTE: idTransacao -> registro da promessa.
# Um registro com papel DEBITO e estado PREPARADA é uma RESERVA de fundos.
#   {"idTransacao", "coordenador", "papel": "DEBITO"|"CREDITO", "idConta",
#    "valor", "voto": "SIM"|"NAO", "estado": "PREPARADA"|"CONFIRMADA"|"ABORTADA",
#    "motivo", "criadaEm", "atualizadaEm"}
transacoes_participante: dict[str, dict] = {}

# Sprint 4 - 2PC, papel de COORDENADOR (só quem era líder ao receber a
# transferência): idTransacao -> registro da transação.
#   {"idTransacao", "idOrigem", "idDestino", "valor", "participantes",
#    "votos", "decisao": None|"COMMIT"|"ABORT",
#    "estado": "INICIADA"|"DECIDIDA"|"ENCERRADA", "confirmacoes", ...}
transacoes_coordenador: dict[str, dict] = {}

# Sprint 3: resultados das operações offline já sincronizadas (idOperacao ->
# resposta). Torna POST /sync/operacoes idempotente. Persistido no Sprint 4.
operacoes_sincronizadas: dict[str, dict] = {}

# Sprint 4 - funcionalidade adicional (padrão outbox): eventos de comprovante a
# publicar no SNS, gravados junto com a decisão COMMIT que os gerou.
#   {"idEvento", "evento", "publicado": bool, "tentativas", "criadoEm",
#    "publicadoEm", "messageId", "ultimoErro"}
outbox: list[dict] = []

# Protege "ler -> decidir -> alterar -> salvar" contra o threadpool do FastAPI
# e as threads de recuperação do 2PC. Reentrante porque regras se reaproveitam.
trava_contas = threading.RLock()


def agora() -> str:
    return datetime.now(timezone.utc).isoformat()


def saldo_reservado(id_conta: int) -> float:
    """Soma das reservas (débitos preparados e ainda não decididos) da conta."""
    with trava_contas:
        return sum(
            t["valor"]
            for t in transacoes_participante.values()
            if t["idConta"] == id_conta and t["papel"] == "DEBITO" and t["estado"] == "PREPARADA"
        )


def visao_conta(conta: dict) -> dict:
    """Cópia da conta para respostas da API, com o saldo reservado e o disponível."""
    reservado = saldo_reservado(conta["id"])
    return {**conta, "saldoReservado": reservado, "saldoDisponivel": conta["saldo"] - reservado}


def salvar() -> None:
    """Grava o estado inteiro em disco, atomicamente. Chamar com ``trava_contas``."""
    with trava_contas:
        persistencia.gravar_json_atomico(
            CAMINHO_ESTADO,
            {
                "idAgencia": ID_AGENCIA,
                "gravadoEm": agora(),
                "contas": {str(k): v for k, v in contas.items()},
                "transacoesParticipante": transacoes_participante,
                "transacoesCoordenador": transacoes_coordenador,
                "operacoesSincronizadas": operacoes_sincronizadas,
                "outbox": outbox,
            },
        )


def _carregar() -> None:
    dados = persistencia.ler_json(CAMINHO_ESTADO)
    if dados is None:
        print(f"[estado] nenhum estado salvo em {CAMINHO_ESTADO}; comecando vazio", flush=True)
        return
    contas.update({int(k): v for k, v in dados.get("contas", {}).items()})
    transacoes_participante.update(dados.get("transacoesParticipante", {}))
    transacoes_coordenador.update(dados.get("transacoesCoordenador", {}))
    operacoes_sincronizadas.update(dados.get("operacoesSincronizadas", {}))
    outbox.extend(dados.get("outbox", []))
    em_duvida = sum(1 for t in transacoes_participante.values() if t["estado"] == "PREPARADA")
    print(
        f"[estado] carregado de {CAMINHO_ESTADO}: {len(contas)} conta(s), "
        f"{len(transacoes_participante)} transacao(oes) como participante ({em_duvida} em duvida), "
        f"{len(transacoes_coordenador)} como coordenador, "
        f"{sum(1 for e in outbox if not e['publicado'])} evento(s) pendente(s) no outbox",
        flush=True,
    )


_carregar()
