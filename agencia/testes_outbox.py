"""Teste da funcionalidade adicional do Sprint 4: padrão outbox.

Precisa de um endpoint compatível com a AWS no ar (LocalStack ou moto):

    docker compose up -d localstack
    uv run python testes_outbox.py                        # http://localhost:4566
    uv run python testes_outbox.py --endpoint http://127.0.0.1:5566

Cria um tópico SNS e uma fila SQS SÓ do teste (a fila não tem Lambda
consumindo, então dá para ler o que chegou nela) e roda três cenários, cada um
com as 3 agências subindo do zero:

  A  OUTBOX=0: a coordenadora grava o COMMIT e cai antes de publicar
     -> o comprovante se PERDE (o problema da Parte F, Pergunta 3)
  B  OUTBOX=1: a mesma queda -> ao reiniciar, o outbox publica o evento
  C  OUTBOX=1 com o SNS indisponível (tópico ainda não existe)
     -> o evento fica pendente e é publicado quando o tópico passa a existir
"""
import argparse
import json
import os
import shutil
import tempfile
import time

import testes_falhas as t


def preparar_aws(endpoint: str):
    os.environ.update({"AWS_ENDPOINT_URL": endpoint, "AWS_ACCESS_KEY_ID": "test",
                       "AWS_SECRET_ACCESS_KEY": "test", "AWS_DEFAULT_REGION": "us-east-1"})
    import boto3

    return boto3.client("sns"), boto3.client("sqs")


def criar_topico_e_fila(sns, sqs, nome: str) -> tuple[str, str]:
    topico = sns.create_topic(Name=nome)["TopicArn"]
    fila_url = sqs.create_queue(QueueName=nome)["QueueUrl"]
    fila_arn = sqs.get_queue_attributes(QueueUrl=fila_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sns.subscribe(TopicArn=topico, Protocol="sqs", Endpoint=fila_arn, Attributes={"RawMessageDelivery": "true"})
    return topico, fila_url


def ids_na_fila(sqs, fila_url: str, espera: float) -> set[str]:
    ids: set[str] = set()
    fim = time.monotonic() + espera
    while time.monotonic() < fim:
        for m in sqs.receive_message(QueueUrl=fila_url, MaxNumberOfMessages=10, WaitTimeSeconds=1).get("Messages", []):
            corpo = json.loads(m["Body"])
            if "Message" in corpo and "TopicArn" in corpo:
                corpo = json.loads(corpo["Message"])
            ids.add(corpo["idTransacao"])
            sqs.delete_message(QueueUrl=fila_url, ReceiptHandle=m["ReceiptHandle"])
    return ids


def subir_cluster(pasta: str, topico: str, outbox: bool) -> t.Cluster:
    t.AMBIENTE.update({"SNS_TOPICO_ARN": topico, "OUTBOX": "1" if outbox else "0"})
    c = t.Cluster(pasta)
    for i in range(3):
        c.subir(i)
    t.login()
    t.esperar_lider(2)
    for x in (0, 1):
        t.api(x % 3, "POST", "/contas", {"id": x, "nomeAluno": f"Aluno {x}", "saldoInicial": 1000})
    return c


def queda_apos_commit(c: t.Cluster) -> str:
    antes = t.saldo(1)
    t.armar(2, "coord-apos-decidir")
    id_tx = t.novo_id()
    t.transferir(0, 1, 10, id_tx)
    c.esperar_morte(2)
    c.subir(2)
    t.esperar(lambda: t.saldo(1) == antes + 10, 10, "COMMIT aplicado apos a volta da coordenadora")
    return id_tx


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default="http://localhost:4566")
    args = parser.parse_args()
    sns, sqs = preparar_aws(args.endpoint)
    placar = t.Placar()
    sufixo = str(int(time.time()))

    topico, fila = criar_topico_e_fila(sns, sqs, f"iceibank-teste-outbox-{sufixo}")
    ids_na_fila(sqs, fila, 1)

    for outbox in (False, True):
        t.cenario(f"{'B' if outbox else 'A'} OUTBOX={int(outbox)}: coordenadora grava COMMIT e cai antes de publicar")
        pasta = tempfile.mkdtemp(prefix="iceibank-outbox-")
        c = subir_cluster(pasta, topico, outbox)
        try:
            ok = t.transferir(0, 1, 5).json()["idTransacao"]  # transferência normal, sem queda
            # Confere ANTES da queda: sem outbox a publicação roda em segundo
            # plano e morreria junto com o processo.
            placar.checar(ok in ids_na_fila(sqs, fila, 5), "transferencia sem queda: comprovante publicado")
            id_tx = queda_apos_commit(c)
            chegaram = ids_na_fila(sqs, fila, 6)
            if outbox:
                placar.checar(id_tx in chegaram, "com outbox: o comprovante da transacao da queda FOI publicado na volta")
                entrada = next(e for e in t.transacoes(2)["outbox"] if e["idEvento"] == id_tx)
                placar.checar(entrada["publicado"], "entrada do outbox marcada como publicada")
            else:
                placar.checar(id_tx not in chegaram, "sem outbox: o comprovante da transacao da queda se PERDEU")
        finally:
            c.derrubar_tudo()
            shutil.rmtree(pasta, ignore_errors=True)

    t.cenario("C OUTBOX=1 com o SNS indisponivel (topico ainda nao existe)")
    nome_c = f"iceibank-teste-outbox-c-{sufixo}"
    conta_aws = topico.split(":")[4]
    topico_c = f"arn:aws:sns:us-east-1:{conta_aws}:{nome_c}"
    pasta = tempfile.mkdtemp(prefix="iceibank-outbox-")
    c = subir_cluster(pasta, topico_c, True)
    try:
        id_tx = t.transferir(0, 1, 7).json()["idTransacao"]
        t.esperar(lambda: next(e for e in t.transacoes(2)["outbox"] if e["idEvento"] == id_tx)["tentativas"] >= 2,
                  10, "tentativas de publicacao falharem")
        entrada = next(e for e in t.transacoes(2)["outbox"] if e["idEvento"] == id_tx)
        placar.checar(not entrada["publicado"] and entrada["ultimoErro"],
                      f"evento pendente no outbox ({entrada['tentativas']} tentativas, erro registrado)")
        _, fila_c = criar_topico_e_fila(sns, sqs, nome_c)  # "a nuvem voltou"
        placar.checar(id_tx in ids_na_fila(sqs, fila_c, 8), "quando o SNS voltou, o evento pendente foi publicado")
    finally:
        c.derrubar_tudo()
        shutil.rmtree(pasta, ignore_errors=True)

    print(f"\n{placar.ok} verificacoes ok, {len(placar.falhas)} falha(s)")
    for f in placar.falhas:
        print("   -", f)
    raise SystemExit(1 if placar.falhas else 0)


if __name__ == "__main__":
    main()
