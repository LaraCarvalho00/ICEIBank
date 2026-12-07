"""Lista os comprovantes emitidos pela Lambda (Sprint 4, Parte F).

Mostra o que está na tabela DynamoDB ``iceibank-comprovantes``, os objetos do
bucket S3 ``iceibank-comprovantes`` e quantas mensagens ainda estão na fila SQS.

    uv run --project agencia python nuvem/ver_comprovantes.py
    uv run --project agencia python nuvem/ver_comprovantes.py --id <idTransacao>   # imprime o JSON do S3
"""
import argparse
import json
import os

BUCKET = "iceibank-comprovantes"
TABELA = "iceibank-comprovantes"
FILA = "iceibank-comprovantes"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", help="idTransacao: mostra o comprovante completo (S3)")
    parser.add_argument("--aws-real", action="store_true")
    args = parser.parse_args()
    if not args.aws_real:
        os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost:4566")
        os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
        os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    import boto3

    s3, dynamo, sqs = boto3.client("s3"), boto3.client("dynamodb"), boto3.client("sqs")

    if args.id:
        obj = s3.get_object(Bucket=BUCKET, Key=f"comprovantes/{args.id}.json")
        print(json.dumps(json.loads(obj["Body"].read()), ensure_ascii=False, indent=2))
        return

    itens = dynamo.scan(TableName=TABELA)["Items"]
    itens.sort(key=lambda i: i["emitidoEm"]["S"])
    print(f"DynamoDB {TABELA}: {len(itens)} comprovante(s)")
    print(f"  {'idTransacao':<38}{'origem':>7}{'destino':>8}{'valor':>11}  coord  emitidoEm")
    for i in itens:
        print(f"  {i['idTransacao']['S']:<38}{i['contaOrigem']['N']:>7}{i['contaDestino']['N']:>8}"
              f"{float(i['valor']['N']):>11.2f}  ag {i['coordenadora']['N']:<3} {i['emitidoEm']['S']}")

    objetos = s3.list_objects_v2(Bucket=BUCKET, Prefix="comprovantes/").get("Contents", [])
    print(f"\nS3 s3://{BUCKET}/comprovantes/: {len(objetos)} objeto(s)")
    for o in objetos:
        print(f"  {o['Key']}  ({o['Size']} bytes)")

    url = sqs.get_queue_url(QueueName=FILA)["QueueUrl"]
    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages",
                                                                    "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
    print(f"\nSQS {FILA}: {attrs['ApproximateNumberOfMessages']} na fila, "
          f"{attrs['ApproximateNumberOfMessagesNotVisible']} em processamento")


if __name__ == "__main__":
    main()
