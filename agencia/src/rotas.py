"""Mapa de rotas -> controllers (MVC: a camada de roteamento).

Mantém a definição das URLs separada da regra de negócio (que fica nos
controllers) e da autenticação (Parte F):

- ``/auth/login`` é aberta;
- as rotas de conta e ``/transferencias`` exigem um JWT de usuário
  (``Authorization: Bearer <token>``).

Sprint 4: as rotas agência -> agência (``/bully/eleicao``,
``/bully/coordenador`` e ``/2pc/*``, menos ``GET /2pc/transacoes``) exigem o
segredo compartilhado entre as agências (``X-Segredo-Agencia``).

A rota interna ``/contas/{id}/creditar-remoto`` do Sprint 1 deixou de existir:
no Sprint 2 o crédito vindo de outra agência chega pelo RabbitMQ (ver
``main.py`` e ``services/mensageria.py``).
"""
from fastapi import APIRouter, Depends

from .controllers import (
    auth_controller,
    bully_controller,
    contas_controller,
    dois_pc_controller,
    historico_controller,
    mensagens_mortas_controller,
    sincronizacao_controller,
    transferencias_controller,
)
from .seguranca import requer_token, requer_token_interno

router = APIRouter()

# ---- Autenticação (aberta) ----
router.add_api_route("/auth/login", auth_controller.login, methods=["POST"], tags=["auth"])

# ---- Contas (exigem token de usuário) ----
_usuario = [Depends(requer_token)]
router.add_api_route(
    "/contas",
    contas_controller.criar_conta,
    methods=["POST"],
    status_code=201,
    dependencies=_usuario,
    tags=["contas"],
)
router.add_api_route(
    "/contas/{id_conta}",
    contas_controller.consultar_saldo,
    methods=["GET"],
    dependencies=_usuario,
    tags=["contas"],
)
router.add_api_route(
    "/contas/{id_conta}/depositar",
    contas_controller.depositar,
    methods=["POST"],
    dependencies=_usuario,
    tags=["contas"],
)
router.add_api_route(
    "/contas/{id_conta}/sacar",
    contas_controller.sacar,
    methods=["POST"],
    dependencies=_usuario,
    tags=["contas"],
)
# Funcionalidade adicional (seção 2.1): histórico de transações por conta.
router.add_api_route(
    "/contas/{id_conta}/historico",
    historico_controller.historico,
    methods=["GET"],
    dependencies=_usuario,
    tags=["contas"],
)

# ---- Transferências ----
router.add_api_route(
    "/transferencias",
    transferencias_controller.transferir,
    methods=["POST"],
    dependencies=_usuario,
    tags=["transferencias"],
)

# ---- Funcionalidade adicional (Sprint 2): dead-letter queue ----
router.add_api_route(
    "/mensagens-mortas",
    mensagens_mortas_controller.listar,
    methods=["GET"],
    dependencies=_usuario,
    tags=["mensageria"],
)
router.add_api_route(
    "/mensagens-mortas/reprocessar",
    mensagens_mortas_controller.reprocessar,
    methods=["POST"],
    dependencies=_usuario,
    tags=["mensageria"],
)

# ---- Sprint 3: eleição de líder (Bully) ----
# Mensagens entre agências: exigem o segredo compartilhado (Sprint 4,
# cabeçalho X-Segredo-Agencia - ver seguranca.py).
_interno = [Depends(requer_token_interno)]
router.add_api_route(
    "/bully/eleicao",
    bully_controller.eleicao,
    methods=["POST"],
    dependencies=_interno,
    tags=["bully"],
)
router.add_api_route(
    "/bully/coordenador",
    bully_controller.coordenador,
    methods=["POST"],
    dependencies=_interno,
    tags=["bully"],
)
# Consulta aberta: heartbeat das outras agências e painel do app Flutter.
router.add_api_route("/bully/lider", bully_controller.lider, methods=["GET"], tags=["bully"])

# ---- Sprint 3: sincronização offline-first (app Flutter) ----
router.add_api_route(
    "/sync/operacoes",
    sincronizacao_controller.sincronizar,
    methods=["POST"],
    dependencies=_usuario,
    tags=["sincronizacao"],
    responses={409: {"description": "Conflito: a conta mudou enquanto o app estava offline."}},
)

# ---- Sprint 4: Two-Phase Commit ----
router.add_api_route("/2pc/coordenar", dois_pc_controller.coordenar, methods=["POST"],
                     dependencies=_interno, tags=["2pc"])
router.add_api_route("/2pc/preparar", dois_pc_controller.preparar, methods=["POST"],
                     dependencies=_interno, tags=["2pc"])
router.add_api_route("/2pc/decidir", dois_pc_controller.decidir, methods=["POST"],
                     dependencies=_interno, tags=["2pc"])
router.add_api_route("/2pc/transacoes/{id_transacao}/decisao", dois_pc_controller.consultar_decisao,
                     methods=["GET"], dependencies=_interno, tags=["2pc"])
router.add_api_route("/2pc/falhas", dois_pc_controller.ver_falha, methods=["GET"],
                     dependencies=_interno, tags=["2pc"])
router.add_api_route("/2pc/falhas", dois_pc_controller.armar_falha, methods=["POST"],
                     dependencies=_interno, tags=["2pc"])
# Observação (estado_transacoes.py): o que esta agência sabe de cada transação.
router.add_api_route("/2pc/transacoes", dois_pc_controller.listar_transacoes, methods=["GET"],
                     dependencies=_usuario, tags=["2pc"])
