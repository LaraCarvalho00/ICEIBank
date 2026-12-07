"""Controller de transferências (MVC: Controller).

- Transferência LOCAL (origem e destino na mesma agência): débito e crédito na
  mesma agência, sob a mesma trava e gravados em disco de uma vez só
  (``estado.salvar()`` atômico) - não precisa de protocolo distribuído.
- Transferência ENTRE AGÊNCIAS (Sprint 4): passa pelo **Two-Phase Commit**.
  Esta agência (a de entrada, dona da conta de origem) não debita nada: ela
  pede à LÍDER eleita pelo Bully que coordene a transação
  (``POST /2pc/coordenar``) e devolve ao cliente o resultado:

  - 200 ``CONFIRMADA``: débito e crédito vão acontecer os dois (a decisão
    COMMIT está gravada no disco da coordenadora);
  - 422 ``ABORTADA``: nenhum dos dois acontece (saldo insuficiente, conta de
    destino inexistente, participante fora do ar...);
  - 503: não há líder no momento (eleição em andamento);
  - 504: a coordenadora caiu no meio - o resultado é INCERTO para o cliente,
    que pode reenviar a mesma transferência com o mesmo ``idTransacao``
    (idempotente) depois que ela voltar.

Até o Sprint 3 o débito era local e o crédito ia por mensagem no RabbitMQ, e
uma queda entre as duas etapas fazia o dinheiro sumir. Esse caminho foi
substituído pelo 2PC; ``processar_credito_remoto`` continua só para drenar
mensagens antigas da fila quando a mensageria estiver habilitada.
"""
import httpx
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from .. import config, estado
from ..esquemas import MensagemCredito, TransferenciaIn
from ..estado import ID_AGENCIA, contas, registro, relogio, trava_contas
from ..seguranca import cabecalho_interno
from ..services import bully, dois_pc, mensageria

# A coordenadora pode levar até ~ prazo do voto + envio da decisão.
TIMEOUT_COORDENACAO = dois_pc.PRAZO_VOTO + 2 * dois_pc.TIMEOUT_DECISAO + 3


def transferir(dados: TransferenciaIn):
    ag_origem = config.agencia_responsavel(dados.idOrigem)
    if ag_origem != ID_AGENCIA:
        raise HTTPException(404, f"Conta de origem nao encontrada nesta agencia (pertence a agencia {ag_origem}).")
    if config.agencia_responsavel(dados.idDestino) == ID_AGENCIA:
        with trava_contas:
            return _transferir_local(dados)
    return _transferir_2pc(dados)


def _transferir_local(dados: TransferenciaIn) -> dict:
    conta_origem = contas.get(dados.idOrigem)
    if conta_origem is None:
        raise HTTPException(404, "Conta de origem nao encontrada nesta agencia.")
    conta_destino = contas.get(dados.idDestino)
    if conta_destino is None:
        raise HTTPException(404, "Conta de destino nao encontrada.")
    # Saldo DISPONÍVEL: dinheiro reservado por um 2PC em andamento não pode sair.
    if conta_origem["saldo"] - estado.saldo_reservado(dados.idOrigem) < dados.valor:
        raise HTTPException(400, "Saldo insuficiente.")

    ts_debito = relogio.evento_local()
    conta_origem["saldo"] -= dados.valor
    conta_origem["vetor"] = ts_debito
    ts_credito = relogio.evento_local()
    conta_destino["saldo"] += dados.valor
    conta_destino["vetor"] = ts_credito
    estado.salvar()  # os dois lados no disco de uma vez (gravação atômica)

    detalhes = {"idOrigem": dados.idOrigem, "idDestino": dados.idDestino, "valor": dados.valor}
    registro.registrar("TRANSFERENCIA_DEBITO", ts_debito, detalhes)
    registro.registrar("TRANSFERENCIA_CREDITO", ts_credito, detalhes)
    return {
        "status": "CONFIRMADA",
        "mensagem": "Transferencia concluida (mesma agencia).",
        "saldoOrigem": conta_origem["saldo"],
        "saldoDestino": conta_destino["saldo"],
    }


def _transferir_2pc(dados: TransferenciaIn):
    if dados.idOrigem not in contas:
        raise HTTPException(404, "Conta de origem nao encontrada nesta agencia.")

    id_tx = dados.idTransacao or dois_pc.novo_id_transacao()
    lider = bully.lider_atual()
    if lider is None:
        raise HTTPException(503, "Sem lider no momento (eleicao em andamento); tente de novo em instantes.")

    registro.registrar(
        "TRANSFERENCIA_ENVIADA_AO_COORDENADOR",
        relogio.evento_local(),
        {"idTransacao": id_tx, "coordenador": lider, "idOrigem": dados.idOrigem,
         "idDestino": dados.idDestino, "valor": dados.valor},
    )

    if lider == ID_AGENCIA:
        try:
            status, corpo = dois_pc.coordenar(id_tx, dados.idOrigem, dados.idDestino, dados.valor)
        except dois_pc.ErroProtocolo as erro:
            raise HTTPException(erro.status, erro.detalhe)
    else:
        try:
            resposta = httpx.post(
                config.url_agencia(lider) + "/2pc/coordenar",
                json={"idTransacao": id_tx, "idOrigem": dados.idOrigem,
                      "idDestino": dados.idDestino, "valor": dados.valor},
                headers=cabecalho_interno(ID_AGENCIA),
                timeout=TIMEOUT_COORDENACAO,
            )
        except httpx.HTTPError as erro:
            return JSONResponse(
                status_code=504,
                content={
                    "status": "INCERTA",
                    "detail": f"A coordenadora (agencia {lider}) nao respondeu ({type(erro).__name__}). "
                              "O resultado sera resolvido na recuperacao; reenvie com o mesmo idTransacao para consultar.",
                    "idTransacao": id_tx,
                    "coordenador": lider,
                },
            )
        status = resposta.status_code
        try:
            corpo = resposta.json()
        except ValueError:
            corpo = {"detail": resposta.text}

    if status == 200:
        with trava_contas:
            conta = contas.get(dados.idOrigem)
            if conta is not None:
                corpo["saldoOrigem"] = conta["saldo"]
                corpo["saldoDisponivelOrigem"] = conta["saldo"] - estado.saldo_reservado(dados.idOrigem)
    return JSONResponse(status_code=status, content=corpo)


# --- legado (Sprint 2): crédito por mensagem no RabbitMQ ---------------------------

def processar_credito_remoto(conteudo: dict) -> None:
    """Consumidor de créditos que ainda estejam na fila do RabbitMQ (publicados
    por versões anteriores). Só roda com a mensageria habilitada."""
    try:
        msg = MensagemCredito.model_validate(conteudo)
    except ValidationError as erro:
        registro.registrar(
            "MENSAGEM_INVALIDA",
            relogio.evento_local(),
            {"conteudo": conteudo, "camposInvalidos": [".".join(map(str, e["loc"])) for e in erro.errors()]},
        )
        raise mensageria.MensagemRecusada("mensagem invalida")

    with trava_contas:
        ts = relogio.ao_receber(msg.vetorEnvio)
        conta = contas.get(msg.idConta)
        if conta is None:
            registro.registrar(
                "CREDITO_REMOTO_FALHOU",
                ts,
                {"idMensagem": msg.idMensagem, "idConta": msg.idConta, "valor": msg.valor,
                 "origemAgencia": msg.origemAgencia, "motivo": "conta nao encontrada"},
            )
            raise mensageria.MensagemRecusada(f"conta {msg.idConta} nao encontrada")
        conta["saldo"] += msg.valor
        conta["vetor"] = ts
        estado.salvar()
        registro.registrar(
            "TRANSFERENCIA_CREDITO_REMOTO",
            ts,
            {"idMensagem": msg.idMensagem, "idOrigem": msg.idOrigem, "idConta": msg.idConta,
             "valor": msg.valor, "origemAgencia": msg.origemAgencia, "novoSaldo": conta["saldo"]},
        )
