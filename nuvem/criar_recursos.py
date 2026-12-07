"""Cria a infraestrutura serverless do ICEIBank no LocalStack (Sprint 4, Parte F).

    tópico SNS  iceibank-transferencias
        '-> fila SQS  iceibank-comprovantes   (assinatura, entrega raw)
                '-> Lambda  iceibank-comprovante   (event source mapping)
                        |-> bucket S3      iceibank-comprovantes
                        '-> tabela DynamoDB iceibank-comprovantes (chave idTransacao)

IDEMPOTENTE: pode rodar quantas vezes quiser; o que já existe é reaproveitado
(e o código da Lambda é atualizado).

    # com o LocalStack no ar (docker compose up -d localstack):
    uv run --project agencia python nuvem/criar_recursos.py

    # dentro do compose isso roda sozinho no serviço nuvem-setup.

Sem ``AWS_ENDPOINT_URL`` definido, usa ``http://localhost:4566`` (LocalStack).
Passe ``--aws-real`` para criar na AWS de verdade (cuidado com custos).
"""
import argparse
import io
import json
import os
import time
import zipfile

AQUI = os.path.dirname(os.path.abspath(__file__))

TOPICO = "iceibank-transferencias"
FILA = "iceibank-comprovantes"
BUCKET = "iceibank-comprovantes"
TABELA = "iceibank-comprovantes"
FUNCAO = "iceibank-comprovante"
PAPEL = "iceibank-lambda-comprovante"


def _zip_lambda() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(AQUI, "lambda_comprovante.py"), "lambda_comprovante.py")
    return buffer.getvalue()


def criar(sessao) -> dict:
    regiao = sessao.region_name or "us-east-1"
    s3 = sessao.client("s3")
    dynamo = sessao.client("dynamodb")
    sns = sessao.client("sns")
    sqs = sessao.client("sqs")
    iam = sessao.client("iam")
    lam = sessao.client("lambda")

    # --- S3 ---
    try:
        if regiao == "us-east-1":
            s3.create_bucket(Bucket=BUCKET)
        else:
            s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": regiao})
        print(f"[s3]       bucket {BUCKET} criado")
    except (s3.exceptions.BucketAlreadyOwnedByYou, s3.exceptions.BucketAlreadyExists):
        print(f"[s3]       bucket {BUCKET} ja existia")

    # --- DynamoDB ---
    try:
        dynamo.create_table(
            TableName=TABELA,
            AttributeDefinitions=[{"AttributeName": "idTransacao", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "idTransacao", "KeyType": "HASH"}],
            BillingMode="PAY_PER_REQUEST",
        )
        dynamo.get_waiter("table_exists").wait(TableName=TABELA)
        print(f"[dynamodb] tabela {TABELA} criada")
    except dynamo.exceptions.ResourceInUseException:
        print(f"[dynamodb] tabela {TABELA} ja existia")

    # --- SNS + SQS ---
    topico_arn = sns.create_topic(Name=TOPICO)["TopicArn"]  # idempotente
    print(f"[sns]      topico {topico_arn}")
    fila_url = sqs.create_queue(QueueName=FILA)["QueueUrl"]  # idempotente
    fila_arn = sqs.get_queue_attributes(QueueUrl=fila_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    # Política da fila: só o nosso tópico pode publicar nela.
    politica = {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Service": "sns.amazonaws.com"},
            "Action": "sqs:SendMessage",
            "Resource": fila_arn,
            "Condition": {"ArnEquals": {"aws:SourceArn": topico_arn}},
        }],
    }
    sqs.set_queue_attributes(QueueUrl=fila_url, Attributes={"Policy": json.dumps(politica)})
    print(f"[sqs]      fila {fila_arn}")
    assinatura = sns.subscribe(
        TopicArn=topico_arn, Protocol="sqs", Endpoint=fila_arn,
        Attributes={"RawMessageDelivery": "true"}, ReturnSubscriptionArn=True,
    )["SubscriptionArn"]
    print(f"[sns->sqs] assinatura {assinatura}")

    # --- IAM (o LocalStack não aplica permissões, mas a API exige um papel) ---
    confianca = {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}],
    }
    try:
        papel_arn = iam.create_role(RoleName=PAPEL, AssumeRolePolicyDocument=json.dumps(confianca))["Role"]["Arn"]
        # Política inline (mínimo necessário): ler a fila, gravar no bucket e na
        # tabela, escrever logs.
        iam.put_role_policy(
            RoleName=PAPEL,
            PolicyName="iceibank-comprovante",
            PolicyDocument=json.dumps({
                "Version": "2012-10-17",
                "Statement": [
                    {"Effect": "Allow", "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"],
                     "Resource": "*"},
                    {"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": f"arn:aws:s3:::{BUCKET}/*"},
                    {"Effect": "Allow", "Action": ["dynamodb:PutItem"], "Resource": "*"},
                    {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                     "Resource": "*"},
                ],
            }),
        )
        print(f"[iam]      papel {papel_arn} criado")
        time.sleep(1)
    except iam.exceptions.EntityAlreadyExistsException:
        papel_arn = iam.get_role(RoleName=PAPEL)["Role"]["Arn"]
        print(f"[iam]      papel {papel_arn} ja existia")

    # --- Lambda ---
    codigo = _zip_lambda()
    ambiente = {"Variables": {"BUCKET_COMPROVANTES": BUCKET, "TABELA_COMPROVANTES": TABELA}}
    try:
        lam.create_function(
            FunctionName=FUNCAO, Runtime="python3.12", Role=papel_arn,
            Handler="lambda_comprovante.handler", Code={"ZipFile": codigo},
            Timeout=30, Environment=ambiente,
            Description="ICEIBank: emite o comprovante de transferencias confirmadas pelo 2PC",
        )
        print(f"[lambda]   funcao {FUNCAO} criada")
    except lam.exceptions.ResourceConflictException:
        lam.update_function_code(FunctionName=FUNCAO, ZipFile=codigo)
        print(f"[lambda]   funcao {FUNCAO} ja existia; codigo atualizado")
    lam.get_waiter("function_active_v2").wait(FunctionName=FUNCAO)

    mapeamentos = lam.list_event_source_mappings(FunctionName=FUNCAO, EventSourceArn=fila_arn)["EventSourceMappings"]
    if not mapeamentos:
        lam.create_event_source_mapping(
            FunctionName=FUNCAO, EventSourceArn=fila_arn, BatchSize=10,
            FunctionResponseTypes=["ReportBatchItemFailures"],
        )
        print(f"[lambda]   gatilho SQS {FILA} -> {FUNCAO} criado")
    else:
        print(f"[lambda]   gatilho SQS {FILA} -> {FUNCAO} ja existia")

    return {"topicoArn": topico_arn, "filaArn": fila_arn, "bucket": BUCKET, "tabela": TABELA, "funcao": FUNCAO}


def main() -> None:
    parser = argparse.ArgumentParser(description="Cria SNS/SQS/Lambda/S3/DynamoDB do ICEIBank")
    parser.add_argument("--aws-real", action="store_true", help="nao usar o LocalStack (AWS de verdade)")
    args = parser.parse_args()

    if not args.aws_real:
        os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost:4566")
        os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
        os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

    import boto3

    print(f"endpoint: {os.environ.get('AWS_ENDPOINT_URL', 'AWS real')}")
    recursos = criar(boto3.session.Session())
    print("\nPronto. Nas agencias, defina:")
    print(f"  SNS_TOPICO_ARN={recursos['topicoArn']}")


if __name__ == "__main__":
    main()
