"""Autenticação via JWT (Parte F).

Decisões de design (detalhadas e justificadas em RESPOSTAS.md):

- **Credenciais:** usuário + senha. Não há cadastro nem banco neste sprint, então
  o store de usuários é fixo em memória, com as senhas guardadas como hash
  PBKDF2-HMAC-SHA256 + salt aleatório por usuário (nunca em texto puro) e
  comparação em tempo constante.
- **Token:** HS256, expira em ``JWT_EXPIRACAO_MIN`` minutos (padrão 30). Claims:
  ``sub`` (usuário), ``escopo``, ``iat``, ``exp``.
- **Comunicação entre agências (Sprint 4):** segredo compartilhado próprio
  (``SEGREDO_INTERNO``, cabeçalho ``X-Segredo-Agencia``), ver o fim do arquivo.
  No Sprint 1 era uma chamada REST com token de escopo ``"interno"``. No Sprint 2 o crédito virou mensagem no RabbitMQ, que
  não passa pelo FastAPI - a confiança ali vem das credenciais do broker (ver
  RESPOSTAS.md, Parte C, pergunta 3). No Sprint 3 o escopo ``"interno"`` volta
  a ser usado pelas mensagens de eleição (``/bully/eleicao`` e
  ``/bully/coordenador``).
"""
import hashlib
import hmac
import os
import sys
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Header, HTTPException

_SEGREDO_PADRAO = "iceibank-dev-segredo-inseguro-troque-em-producao"
JWT_SEGREDO = os.environ.get("JWT_SEGREDO", _SEGREDO_PADRAO)
JWT_ALGORITMO = "HS256"
JWT_EXPIRACAO_MIN = int(os.environ.get("JWT_EXPIRACAO_MIN", "30"))

if JWT_SEGREDO == _SEGREDO_PADRAO:
    print(
        "[seguranca] AVISO: usando JWT_SEGREDO padrao (inseguro). "
        "Defina a variavel de ambiente JWT_SEGREDO em producao.",
        file=sys.stderr,
    )


# --- senhas -----------------------------------------------------------------

def _hash_senha(senha: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", senha.encode(), salt, 200_000)


def _novo_usuario(senha: str) -> dict:
    salt = os.urandom(16)
    return {"salt": salt, "hash": _hash_senha(senha, salt)}


# Store fixo: em um sistema real viria de um banco de dados.
_USUARIOS = {
    "lara": _novo_usuario(os.environ.get("SENHA_LARA", "iceibank")),
    "allan": _novo_usuario(os.environ.get("SENHA_ALLAN", "iceibank")),
}


def autenticar(usuario: str, senha: str) -> bool:
    reg = _USUARIOS.get(usuario)
    if reg is None:
        # Gasta o mesmo tempo mesmo com usuário inexistente (evita oráculo de timing).
        _hash_senha(senha, b"0" * 16)
        return False
    return hmac.compare_digest(_hash_senha(senha, reg["salt"]), reg["hash"])


# --- tokens ---------------------------------------------------------------------

def criar_token(sub: str, escopo: str = "usuario", expira_em: timedelta | None = None) -> str:
    agora = datetime.now(timezone.utc)
    if expira_em is None:
        expira_em = timedelta(minutes=JWT_EXPIRACAO_MIN)
    payload = {"sub": sub, "escopo": escopo, "iat": agora, "exp": agora + expira_em}
    return jwt.encode(payload, JWT_SEGREDO, algorithm=JWT_ALGORITMO)


def _decodificar(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Token ausente. Use 'Authorization: Bearer <token>'.")
    token = authorization[7:].strip()
    try:
        return jwt.decode(token, JWT_SEGREDO, algorithms=[JWT_ALGORITMO])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Token expirado.")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Token invalido.")


def requer_token(authorization: str | None = Header(default=None)) -> dict:
    """Dependency: exige um JWT válido e não expirado (autenticação)."""
    return _decodificar(authorization)


# --- Sprint 4: segredo compartilhado entre as agências ----------------------------
#
# Até o Sprint 3 as rotas agência -> agência (Bully) aceitavam um JWT de escopo
# "interno" assinado com o MESMO JWT_SEGREDO dos usuários: quem tivesse esse
# segredo conseguia forjar tanto tokens de usuário quanto mensagens internas.
# No Sprint 4 as rotas internas (Bully e 2PC) passam a exigir um segredo
# PRÓPRIO, compartilhado só entre as agências (``SEGREDO_INTERNO``), enviado
# no cabeçalho ``X-Segredo-Agencia``. Um usuário com JWT válido não consegue
# votar, decidir uma transação ou se declarar coordenador.

CABECALHO_SEGREDO = "X-Segredo-Agencia"
_SEGREDO_INTERNO_PADRAO = "iceibank-dev-segredo-interno-troque-em-producao"
SEGREDO_INTERNO = os.environ.get("SEGREDO_INTERNO", _SEGREDO_INTERNO_PADRAO)

if SEGREDO_INTERNO == _SEGREDO_INTERNO_PADRAO:
    print(
        "[seguranca] AVISO: usando SEGREDO_INTERNO padrao (inseguro). "
        "Defina a variavel de ambiente SEGREDO_INTERNO (igual nas 3 agencias).",
        file=sys.stderr,
    )
if SEGREDO_INTERNO == JWT_SEGREDO:
    print("[seguranca] AVISO: SEGREDO_INTERNO igual ao JWT_SEGREDO; use segredos diferentes.", file=sys.stderr)


def requer_token_interno(
    x_segredo_agencia: str | None = Header(default=None, alias=CABECALHO_SEGREDO),
    x_agencia_origem: str | None = Header(default=None, alias="X-Agencia-Origem"),
) -> dict:
    """Dependency das rotas agência -> agência (Bully e 2PC).

    401 sem o cabeçalho; 403 com segredo errado. A comparação é em tempo
    constante (``hmac.compare_digest``) para não vazar o segredo por timing.
    """
    if not x_segredo_agencia:
        raise HTTPException(401, f"Rota interna: envie o cabecalho {CABECALHO_SEGREDO}.")
    if not hmac.compare_digest(x_segredo_agencia.encode(), SEGREDO_INTERNO.encode()):
        raise HTTPException(403, "Rota interna: segredo entre agencias invalido.")
    return {"sub": f"agencia-{x_agencia_origem}" if x_agencia_origem else "agencia", "escopo": "interno"}


def cabecalho_interno(id_agencia: int) -> dict:
    """Cabeçalhos que uma agência envia ao chamar uma rota interna de outra."""
    return {CABECALHO_SEGREDO: SEGREDO_INTERNO, "X-Agencia-Origem": str(id_agencia)}
