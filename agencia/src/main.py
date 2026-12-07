"""Entrypoint da agência do ICEIBank (FastAPI).

Rodar cada agência com um AGENCIA_ID diferente:

    AGENCIA_ID=0 uv run uvicorn src.main:app --port 4000
    AGENCIA_ID=1 uv run uvicorn src.main:app --port 4001
    AGENCIA_ID=2 uv run uvicorn src.main:app --port 4002

ou, no Sprint 4, as três em containers: ``docker compose up --build`` na raiz.

Docs interativas: http://localhost:400X/docs
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import estado
from .controllers import transferencias_controller
from .rotas import router
from .services import bully, dois_pc, heartbeat, mensageria, nuvem


@asynccontextmanager
async def ciclo_de_vida(_app: FastAPI):
    # Sprint 2 (opcional desde o Sprint 4): drena créditos antigos do RabbitMQ.
    if mensageria.HABILITADA:
        mensageria.assinar(estado.ID_AGENCIA, transferencias_controller.processar_credito_remoto)
    else:
        print("[mensageria] desabilitada (sem RABBITMQ_URL ou MENSAGERIA=0)", flush=True)

    # Sprint 3: eleição inicial + heartbeat da líder (thread própria).
    heartbeat.iniciar()

    # Sprint 4: recuperação do 2PC - aborto presumido / reentrega de decisões
    # (coordenador) e consulta das promessas em dúvida (participante).
    dois_pc.iniciar_recuperacao()
    yield


app = FastAPI(
    lifespan=ciclo_de_vida,
    title=f"ICEIBank - Agencia {estado.ID_AGENCIA}",
    description="Sprint 4 - containers, persistencia em disco e transacoes distribuidas (2PC) "
    "coordenadas pela lider do Bully; nuvem local com LocalStack",
    version="4.0.0",
)

# CORS: o frontend (Vite) roda em http://localhost:5173 e chama esta API em
# outra porta. Config permissiva de desenvolvimento - restringir em producao.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)


@app.get("/", tags=["meta"])
def raiz() -> dict:
    return {"servico": "ICEIBank - agencia", "idAgencia": estado.ID_AGENCIA}


@app.get("/saude", tags=["meta"])
def saude() -> dict:
    """Healthcheck (público) usado pelo docker compose."""
    with estado.trava_contas:
        em_duvida = sum(1 for t in estado.transacoes_participante.values() if t["estado"] == "PREPARADA")
        abertas = sum(1 for t in estado.transacoes_coordenador.values() if t["estado"] != "ENCERRADA")
        n_contas = len(estado.contas)
    return {
        "status": "ok",
        "idAgencia": estado.ID_AGENCIA,
        "lider": bully.lider_atual(),
        "contas": n_contas,
        "transacoesEmDuvida": em_duvida,
        "transacoesAbertasComoCoordenador": abertas,
        "nuvem": nuvem.habilitada(),
        "outbox": nuvem.USAR_OUTBOX,
        "outboxPendentes": nuvem.pendentes_outbox(),
        "mensageria": mensageria.HABILITADA,
    }
