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

from .. import estado
from ..estado import ID_AGENCIA, registro, relogio, trava_contas

SNS_TOPICO_ARN = os.environ.get("SNS_TOPICO_ARN") or None

# Funcionalidade adicional (padrão outbox). OUTBOX=0 volta à publicação direta
# (sem garantia), útil para comparar os dois comportamentos.
USAR_OUTBOX = os.environ.get("OUTBOX", "1") != "0"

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
    """Sem outbox (``OUTBOX=0``): publica o comprovante no fim da transação, em
    segundo plano.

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


# --- funcionalidade adicional: padrão outbox ------------------------------------------
#
# Problema: "gravar a decisão" (disco local) e "publicar no SNS" (rede) são duas
# operações em dois sistemas diferentes; não há como fazer as duas de forma
# atômica. Se a coordenadora cair entre elas, a transferência foi confirmada e
# o comprovante nunca é emitido.
#
# Solução: transformar a publicação em um DADO gravado junto com a decisão.
# ``enfileirar_no_outbox`` é chamado dentro da mesma trava e antes do mesmo
# ``estado.salvar()`` que grava o COMMIT (ver ``dois_pc._decidir``). Depois,
# ``publicar_outbox`` (thread de recuperação, a cada ~1 s, e logo após cada
# COMMIT) publica o que estiver pendente e marca como publicado.
#
# Garantia: PELO MENOS UMA VEZ. Se a agência cair depois de publicar e antes de
# marcar, o evento é publicado de novo na volta - por isso a Lambda é
# idempotente (DynamoDB com ``attribute_not_exists``).

_lock_outbox = threading.Lock()


def enfileirar_no_outbox(rec: dict) -> None:
    """Chamar com ``trava_contas``, ANTES do ``estado.salvar()`` da decisão."""
    estado.outbox.append({
        "idEvento": rec["idTransacao"],
        "evento": evento_comprovante(rec),
        "publicado": False,
        "tentativas": 0,
        "criadoEm": estado.agora(),
        "publicadoEm": None,
        "messageId": None,
        "ultimoErro": None,
    })


def publicar_outbox() -> int:
    """Publica os eventos pendentes do outbox. Devolve quantos publicou."""
    if not habilitada():
        return 0
    if not _lock_outbox.acquire(blocking=False):
        return 0  # outra thread já está publicando
    try:
        with trava_contas:
            pendentes = [e for e in estado.outbox if not e["publicado"]]
        publicados = 0
        for entrada in pendentes:
            try:
                id_msg = publicar(entrada["evento"])
            except ErroNuvem as erro:
                with trava_contas:
                    entrada["tentativas"] += 1
                    entrada["ultimoErro"] = str(erro)
                    estado.salvar()
                if entrada["tentativas"] == 1 or entrada["tentativas"] % 20 == 0:
                    registro.registrar(
                        "OUTBOX_FALHA_PUBLICACAO", relogio.evento_local(),
                        {"idTransacao": entrada["idEvento"], "tentativas": entrada["tentativas"], "erro": str(erro)},
                    )
                break  # SNS fora: tenta o resto no próximo ciclo, na ordem
            with trava_contas:
                entrada["tentativas"] += 1
                entrada["publicado"] = True
                entrada["publicadoEm"] = estado.agora()
                entrada["messageId"] = id_msg
                entrada["ultimoErro"] = None
                estado.salvar()
            publicados += 1
            registro.registrar(
                "COMPROVANTE_PUBLICADO", relogio.evento_local(),
                {"idTransacao": entrada["idEvento"], "messageId": id_msg, "via": "outbox",
                 "tentativas": entrada["tentativas"]},
            )
        return publicados
    finally:
        _lock_outbox.release()


def publicar_outbox_em_segundo_plano() -> None:
    threading.Thread(target=publicar_outbox, name="outbox", daemon=True).start()


def pendentes_outbox() -> int:
    with trava_contas:
        return sum(1 for e in estado.outbox if not e["publicado"])
