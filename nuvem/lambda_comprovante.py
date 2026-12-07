"""Lambda ``iceibank-comprovante`` (Sprint 4, Parte F).

Disparada pela fila SQS ``iceibank-comprovantes``, que assina o tópico SNS
``iceibank-transferencias`` (entrega "raw": o corpo da mensagem SQS é o JSON
publicado pela coordenadora). Para cada transferência confirmada:

1. monta o comprovante (JSON legível);
2. grava em S3: ``s3://iceibank-comprovantes/comprovantes/<idTransacao>.json``;
3. registra em DynamoDB, tabela ``iceibank-comprovantes`` (chave
   ``idTransacao``), com a chave do objeto no S3.

IDEMPOTENTE: a SQS entrega "pelo menos uma vez" e o outbox da coordenadora
pode republicar o mesmo evento. O ``put_item`` usa
``attribute_not_exists(idTransacao)``; se o comprovante já existe, a mensagem
é considerada processada e nada é duplicado. O objeto no S3 tem nome
determinístico (regravá-lo com o mesmo conteúdo é inofensivo).

Falha parcial: devolve ``batchItemFailures`` só com as mensagens que deram
erro, para a SQS reentregar apenas essas.
"""
import json
import os
from datetime import datetime, timezone

import boto3

BUCKET = os.environ.get("BUCKET_COMPROVANTES", "iceibank-comprovantes")
TABELA = os.environ.get("TABELA_COMPROVANTES", "iceibank-comprovantes")


def _clientes():
    # Dentro do LocalStack, AWS_ENDPOINT_URL já vem definido para a Lambda e o
    # boto3 o usa sozinho. Na AWS real, a variável não existe.
    return boto3.client("s3"), boto3.client("dynamodb")


def montar_comprovante(evento: dict) -> dict:
    return {
        "comprovante": f"ICEIBANK-{evento['idTransacao']}",
        "idTransacao": evento["idTransacao"],
        "contaOrigem": evento["idOrigem"],
        "agenciaOrigem": evento["agenciaOrigem"],
        "contaDestino": evento["idDestino"],
        "agenciaDestino": evento["agenciaDestino"],
        "valor": round(float(evento["valor"]), 2),
        "valorFormatado": "R$ " + f"{float(evento['valor']):,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
        "coordenadora": evento["coordenador"],
        "protocolo": "2PC",
        "confirmadaEm": evento["decididaEm"],
        "emitidoEm": datetime.now(timezone.utc).isoformat(),
    }


def processar_evento(evento: dict, s3, dynamo) -> str:
    """Emite o comprovante de um evento. Devolve ``"EMITIDO"`` ou ``"DUPLICADO"``."""
    if evento.get("tipo") != "TRANSFERENCIA_CONFIRMADA":
        return "IGNORADO"
    comp = montar_comprovante(evento)
    chave = f"comprovantes/{comp['idTransacao']}.json"
    s3.put_object(
        Bucket=BUCKET,
        Key=chave,
        Body=json.dumps(comp, ensure_ascii=False, indent=2).encode(),
        ContentType="application/json",
    )
    try:
        dynamo.put_item(
            TableName=TABELA,
            Item={
                "idTransacao": {"S": comp["idTransacao"]},
                "contaOrigem": {"N": str(comp["contaOrigem"])},
                "contaDestino": {"N": str(comp["contaDestino"])},
                "valor": {"N": str(comp["valor"])},
                "coordenadora": {"N": str(comp["coordenadora"])},
                "confirmadaEm": {"S": comp["confirmadaEm"] or ""},
                "emitidoEm": {"S": comp["emitidoEm"]},
                "s3Chave": {"S": f"s3://{BUCKET}/{chave}"},
            },
            ConditionExpression="attribute_not_exists(idTransacao)",
        )
    except dynamo.exceptions.ConditionalCheckFailedException:
        return "DUPLICADO"
    return "EMITIDO"


def handler(event, _context):
    s3, dynamo = _clientes()
    falhas = []
    for registro in event.get("Records", []):
        try:
            corpo = json.loads(registro["body"])
            # Sem RawMessageDelivery, o corpo é o envelope do SNS.
            if "Message" in corpo and "TopicArn" in corpo:
                corpo = json.loads(corpo["Message"])
            resultado = processar_evento(corpo, s3, dynamo)
            print(json.dumps({"idTransacao": corpo.get("idTransacao"), "resultado": resultado}))
        except Exception as erro:  # noqa: BLE001 - reporta e deixa a SQS reentregar
            print(json.dumps({"messageId": registro.get("messageId"), "erro": repr(erro)}))
            falhas.append({"itemIdentifier": registro["messageId"]})
    return {"batchItemFailures": falhas}
