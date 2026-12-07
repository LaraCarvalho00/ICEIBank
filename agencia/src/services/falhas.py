"""Injeção de falhas em pontos exatos do 2PC (Sprint 4, testes de falha).

Derrubar o processo "na mão" (Ctrl+C, ``docker stop``) em um instante preciso
do protocolo é impossível de reproduzir. Aqui cada ponto crítico do 2PC chama
``falhas.ponto("<nome>")``; se aquele ponto estiver ARMADO nesta agência, o
processo morre na hora com ``os._exit(1)`` - sem ``finally``, sem fechar
arquivos, sem responder à requisição: o mais parecido possível com um
``kill -9`` ou uma queda de energia. No ``docker compose`` a política
``restart: unless-stopped`` sobe o container de novo sozinha.

Como armar (só uma vez - o processo morre e, ao reiniciar, nada está armado):

- variável de ambiente na subida: ``FALHA_2PC=part-apos-votar``;
- em tempo de execução: ``POST /2pc/falhas {"ponto": "coord-apos-decidir"}``
  (rota interna, exige o segredo entre agências).
"""
import os
import sys
import threading

PONTOS = {
    # --- coordenador ---
    "coord-antes-decidir": "coordenador recebeu os votos mas cai ANTES de gravar a decisao (aborto presumido)",
    "coord-apos-decidir": "coordenador grava a decisao e cai ANTES de avisar os participantes (bloqueio do 2PC)",
    "coord-durante-fase2": "coordenador avisa so o PRIMEIRO participante da decisao e cai",
    # --- participante ---
    "part-antes-votar": "participante recebe o PREPARAR e cai antes de gravar/votar",
    "part-apos-votar": "participante grava o voto SIM (reserva) e cai antes de responder",
    "part-antes-aplicar": "participante recebe a decisao e cai antes de aplica-la",
}

_lock = threading.Lock()
_armado: str | None = os.environ.get("FALHA_2PC") or None

if _armado and _armado not in PONTOS:
    raise SystemExit(f"FALHA_2PC={_armado!r} desconhecido. Validos: {', '.join(PONTOS)}")


def armar(nome: str | None) -> None:
    global _armado
    if nome is not None and nome not in PONTOS:
        raise ValueError(f"ponto de falha desconhecido: {nome}")
    with _lock:
        _armado = nome


def armado() -> str | None:
    with _lock:
        return _armado


def ponto(nome: str, contexto: dict | None = None) -> None:
    """Morre aqui se ``nome`` estiver armado nesta agência."""
    assert nome in PONTOS, nome
    with _lock:
        if _armado != nome:
            return
    # Import tardio: evita import circular (estado -> registro -> ...).
    from ..estado import registro, relogio

    registro.registrar("FALHA_INJETADA", relogio.evento_local(), {"ponto": nome, **(contexto or {})})
    print(f"[falhas] *** QUEDA INJETADA em {nome}: {PONTOS[nome]} ***", file=sys.stderr, flush=True)
    os._exit(1)
