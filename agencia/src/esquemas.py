"""Modelos Pydantic dos corpos de requisição (a camada de entrada da API).

Os nomes dos campos seguem o roteiro (camelCase) para casar com o JSON usado
nos exemplos de teste. As restrições (`Field(...)`, validadores) rejeitam
entradas inválidas com HTTP 422 antes de chegar ao controller.
"""
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .config import NUMERO_AGENCIAS


class CriarContaIn(BaseModel):
    id: int = Field(ge=0, description="Número da conta (inteiro >= 0).")
    nomeAluno: str = Field(min_length=1)
    saldoInicial: float = Field(default=0, ge=0)


class ValorIn(BaseModel):
    valor: float = Field(gt=0, description="Valor da operação, sempre positivo.")


class TransferenciaIn(BaseModel):
    idOrigem: int = Field(ge=0)
    idDestino: int = Field(ge=0)
    valor: float = Field(gt=0)
    # Sprint 4: chave de idempotência opcional. Reenviar a MESMA transferência
    # com o mesmo idTransacao (ex.: a resposta se perdeu) devolve o resultado já
    # decidido em vez de transferir de novo. Sem ela, a agência gera um UUID.
    idTransacao: str | None = Field(default=None, min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")

    @model_validator(mode="after")
    def _contas_diferentes(self):
        if self.idOrigem == self.idDestino:
            raise ValueError("idOrigem e idDestino devem ser contas diferentes")
        return self


class MensagemCredito(BaseModel):
    """Corpo da mensagem ``agencia.<id>.creditar`` publicada no RabbitMQ.

    Não chega por HTTP, mas é validada do mesmo jeito: o consumidor não deve
    confiar cegamente no que está na fila.
    """
    idMensagem: str
    idOrigem: int = Field(ge=0)
    idConta: int = Field(ge=0)
    valor: float = Field(gt=0)
    vetorEnvio: list[int]
    origemAgencia: int = Field(ge=0)


class LoginIn(BaseModel):
    usuario: str = Field(min_length=1)
    senha: str = Field(min_length=1)


# ---- Sprint 3: eleição de líder (Bully) ----

class MensagemEleicao(BaseModel):
    """``POST /bully/eleicao``: "sou a agência ``origemId`` e estou convocando
    uma eleição". Só é enviada a agências de ID MAIOR que o da origem."""
    origemId: int = Field(ge=0, lt=NUMERO_AGENCIAS)
    vetor: list[int] = Field(min_length=NUMERO_AGENCIAS, max_length=NUMERO_AGENCIAS)


class MensagemCoordenador(BaseModel):
    """``POST /bully/coordenador``: "a agência ``liderId`` venceu a eleição"."""
    liderId: int = Field(ge=0, lt=NUMERO_AGENCIAS)
    vetor: list[int] = Field(min_length=NUMERO_AGENCIAS, max_length=NUMERO_AGENCIAS)


# ---- Sprint 3: sincronização offline-first ----

class OperacaoOffline(BaseModel):
    """Uma operação feita no app enquanto ele estava offline.

    ``vetorBase`` é a versão da conta (``conta["vetor"]``) que o app tinha em
    cache quando o usuário fez a operação - ou seja, o passado causal dela.
    """
    idOperacao: str = Field(min_length=8, max_length=64, description="UUID gerado no app (idempotência).")
    idConta: int = Field(ge=0)
    tipo: Literal["DEPOSITO", "SAQUE"]
    valor: float = Field(gt=0)
    vetorBase: list[int] = Field(min_length=NUMERO_AGENCIAS, max_length=NUMERO_AGENCIAS)
    criadaEm: str | None = Field(default=None, description="Hora do aparelho, só para exibição.")


# ---- Sprint 4: Two-Phase Commit (rotas internas) ----

class CoordenarIn(BaseModel):
    """``POST /2pc/coordenar``: a agência que recebeu a transferência pede à
    líder que a conduza."""
    idTransacao: str = Field(min_length=8, max_length=64)
    idOrigem: int = Field(ge=0)
    idDestino: int = Field(ge=0)
    valor: float = Field(gt=0)


class PrepararIn(BaseModel):
    """``POST /2pc/preparar`` (fase 1): "você pode se comprometer com isto?"."""
    idTransacao: str = Field(min_length=8, max_length=64)
    coordenador: int = Field(ge=0, lt=NUMERO_AGENCIAS)
    papel: Literal["DEBITO", "CREDITO"]
    idConta: int = Field(ge=0)
    valor: float = Field(gt=0)
    vetor: list[int] = Field(min_length=NUMERO_AGENCIAS, max_length=NUMERO_AGENCIAS)


class DecidirIn(BaseModel):
    """``POST /2pc/decidir`` (fase 2): a decisão do coordenador."""
    idTransacao: str = Field(min_length=8, max_length=64)
    decisao: Literal["COMMIT", "ABORT"]
    vetor: list[int] | None = Field(default=None, min_length=NUMERO_AGENCIAS, max_length=NUMERO_AGENCIAS)


class FalhaIn(BaseModel):
    """``POST /2pc/falhas``: arma (ou desarma, com ``null``) um ponto de queda."""
    ponto: str | None = None
