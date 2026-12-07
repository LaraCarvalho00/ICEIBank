"""Controller do Two-Phase Commit (Sprint 4).

Só traduz HTTP <-> ``services/dois_pc.py``, onde está o protocolo.

Rotas internas (agência -> agência, exigem ``X-Segredo-Agencia``):

- ``POST /2pc/coordenar``                 pede à líder que conduza uma transferência
- ``POST /2pc/preparar``                  fase 1: pedido de voto
- ``POST /2pc/decidir``                   fase 2: COMMIT ou ABORT
- ``GET  /2pc/transacoes/{id}/decisao``   participante em dúvida consulta o coordenador
- ``GET|POST /2pc/falhas``                injeção de falhas (testes)

Rota de observação (JWT de usuário): ``GET /2pc/transacoes``.
"""
from fastapi import HTTPException
from fastapi.responses import JSONResponse

from ..esquemas import CoordenarIn, DecidirIn, FalhaIn, PrepararIn
from ..estado import ID_AGENCIA
from ..services import bully, dois_pc, falhas


def coordenar(dados: CoordenarIn):
    # Só a líder coordena. Se a liderança mudou entre a consulta da agência de
    # entrada e esta chamada, recusa: a de entrada pode tentar de novo.
    if bully.lider_atual() != ID_AGENCIA:
        raise HTTPException(503, f"A agencia {ID_AGENCIA} nao e a lider; nao coordena transacoes.")
    try:
        status, corpo = dois_pc.coordenar(dados.idTransacao, dados.idOrigem, dados.idDestino, dados.valor)
    except dois_pc.ErroProtocolo as erro:
        raise HTTPException(erro.status, erro.detalhe)
    return JSONResponse(status_code=status, content=corpo)


def preparar(dados: PrepararIn) -> dict:
    return dois_pc.preparar(dados.idTransacao, dados.coordenador, dados.papel, dados.idConta, dados.valor, dados.vetor)


def decidir(dados: DecidirIn) -> dict:
    try:
        return dois_pc.decidir(dados.idTransacao, dados.decisao, dados.vetor)
    except dois_pc.ErroProtocolo as erro:
        raise HTTPException(erro.status, erro.detalhe)


def consultar_decisao(id_transacao: str) -> dict:
    return dois_pc.consultar_decisao(id_transacao)


def listar_transacoes() -> dict:
    return dois_pc.resumo()


def ver_falha() -> dict:
    return {"idAgencia": ID_AGENCIA, "armado": falhas.armado(), "pontos": falhas.PONTOS}


def armar_falha(dados: FalhaIn) -> dict:
    try:
        falhas.armar(dados.ponto)
    except ValueError as erro:
        raise HTTPException(422, str(erro))
    return ver_falha()
