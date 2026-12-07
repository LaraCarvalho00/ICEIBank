"""Configuração e particionamento de contas entre as agências do ICEIBank.

Cada conta pertence a exatamente UMA agência (partição, não replicação): dado o
número da conta, a agência responsável é ``id_conta % NUMERO_AGENCIAS``. Neste
sprint o número de agências é fixo em 3.

Exemplo: conta 0 -> Agência 0, conta 1 -> Agência 1, conta 2 -> Agência 2,
conta 3 -> Agência 0 (de novo), e assim por diante.
"""
import os

# OFFSET pessoal (dois últimos dígitos da matrícula/RA). Só é necessário para
# rodar em máquina compartilhada do laboratório, evitando conflito de portas.
# Pode ser sobrescrito por variável de ambiente, ex.: OFFSET=42
OFFSET = int(os.environ.get("OFFSET", "0"))

NUMERO_AGENCIAS = 3
PORTA_BASE = 4000 + OFFSET


def _urls_agencias() -> list[str]:
    """URLs das 3 agências.

    Fora de containers, todas rodam na mesma máquina: ``localhost:4000+i``.
    Sprint 4: dentro do ``docker compose`` cada agência é um container com o
    seu próprio nome na rede interna (``http://agencia-0:4000``...), então as
    URLs vêm da variável ``AGENCIA_URLS`` (separadas por vírgula, na ordem dos
    IDs).
    """
    bruto = os.environ.get("AGENCIA_URLS", "").strip()
    if bruto:
        urls = [u.strip().rstrip("/") for u in bruto.split(",") if u.strip()]
        if len(urls) != NUMERO_AGENCIAS:
            raise SystemExit(f"AGENCIA_URLS deve ter {NUMERO_AGENCIAS} URLs separadas por virgula")
        return urls
    return [f"http://localhost:{PORTA_BASE + i}" for i in range(NUMERO_AGENCIAS)]


AGENCIAS = [{"id": i, "url": url} for i, url in enumerate(_urls_agencias())]


def agencia_responsavel(id_conta: int) -> int:
    """Retorna o id da agência dona da conta informada."""
    return id_conta % NUMERO_AGENCIAS


def url_agencia(id_agencia: int) -> str:
    """URL base HTTP de uma agência (o frontend e os scripts de demo a usam)."""
    for agencia in AGENCIAS:
        if agencia["id"] == id_agencia:
            return agencia["url"]
    raise ValueError(f"Agência {id_agencia} não configurada em config.py")


def porta_agencia(id_agencia: int) -> int:
    """Porta TCP em que uma agência escuta."""
    return PORTA_BASE + id_agencia
