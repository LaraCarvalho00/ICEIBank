"""Integração com a nuvem (Sprint 4, Parte F) - emulada pelo LocalStack.

Depois que o coordenador grava um COMMIT, ele publica um evento
``TRANSFERENCIA_CONFIRMADA`` no tópico SNS ``iceibank-transferencias``. A partir
daí tudo é serverless, sem nenhuma agência envolvida:

    SNS (tópico) -> SQS (fila iceibank-comprovantes) -> Lambda (gera o comprovante)
                                                        |-> S3 (comprovantes/<id>.json)
                                                        '-> DynamoDB (tabela iceibank-comprovantes)

Os recursos são criados por ``nuvem/criar_recursos.py`` (na raiz do repositório).

Configuração por variável de ambiente (sem ela, a integração fica desligada e o
2PC funciona normalmente):

- ``SNS_TOPICO_ARN``: ARN do tópico (ex.:
  ``arn:aws:sns:us-east-1:000000000000:iceibank-transferencias``);
- ``AWS_ENDPOINT_URL``: ``http://localhost:4566`` (ou ``http://localstack:4566``
  dentro do compose). O boto3 lê essa variável sozinho; sem ela, fala com a
  AWS de verdade;
- ``AWS_ACCESS_KEY_ID`` / ``AWS_SECRET_ACCESS_KEY`` / ``AWS_DEFAULT_REGION``:
  no LocalStack, qualquer valor (``test``/``test``/``us-east-1``).
"""
import json
import os
import threading

from ..estado import ID_AGENCIA, registro, relogio

SNS_TOPICO_ARN = os.environ.get("SNS_TOPICO_ARN") or None

_cliente = None
_lock = threading.Lock()


class ErroNuvem(Exception):
    pass


def habilitada() -> bool:
    return SNS_TOPICO_ARN is not None


def _sns():
    global _cliente
    with _lock:
        if _cliente is None:
            import boto3
            from botocore.config import Config

            _cliente = boto3.client(
                "sns",
                region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
                config=Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 1}),
            )
        return _cliente


def evento_comprovante(rec: dict) -> dict:
    """Corpo do evento publicado no SNS para uma transação confirmada."""
    return {
        "tipo": "TRANSFERENCIA_CONFIRMADA",
        "idTransacao": rec["idTransacao"],
        "idOrigem": rec["idOrigem"],
        "idDestino": rec["idDestino"],
        "valor": rec["valor"],
        "agenciaOrigem": int(next(a for a, p in rec["participantes"].items() if p == "DEBITO")),
        "agenciaDestino": int(next(a for a, p in rec["participantes"].items() if p == "CREDITO")),
        "coordenador": rec["coordenador"],
        "decididaEm": rec["decididaEm"],
    }


def publicar(evento: dict) -> str:
    """Publica no SNS e devolve o MessageId. Levanta ``ErroNuvem`` se falhar."""
    if not habilitada():
        raise ErroNuvem("SNS_TOPICO_ARN nao configurado")
    try:
        resposta = _sns().publish(
            TopicArn=SNS_TOPICO_ARN,
            Message=json.dumps(evento, ensure_ascii=False),
            MessageAttributes={"tipo": {"DataType": "String", "StringValue": evento["tipo"]}},
        )
    except Exception as erro:  # botocore: EndpointConnectionError, ClientError...
        raise ErroNuvem(repr(erro)) from erro
    return resposta["MessageId"]


def publicar_comprovante_direto(rec: dict) -> None:
    """Publica o comprovante logo depois do COMMIT, em segundo plano.

    Melhor esforço: se o SNS estiver fora do ar - ou se a coordenadora cair
    entre gravar o COMMIT e publicar - o evento se PERDE (Parte F, Pergunta 3).
    """
    if not habilitada():
        return
    evento = evento_comprovante(rec)

    def enviar() -> None:
        try:
            id_msg = publicar(evento)
            registro.registrar(
                "COMPROVANTE_PUBLICADO", relogio.evento_local(),
                {"idTransacao": evento["idTransacao"], "messageId": id_msg, "agencia": ID_AGENCIA},
            )
        except ErroNuvem as erro:
            registro.registrar(
                "COMPROVANTE_PERDIDO", relogio.evento_local(),
                {"idTransacao": evento["idTransacao"], "erro": str(erro)},
            )

    threading.Thread(target=enviar, name="comprovante", daemon=True).start()
