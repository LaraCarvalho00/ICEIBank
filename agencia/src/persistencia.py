"""Persistência do estado da agência em disco, com gravação ATÔMICA (Sprint 4).

Até o Sprint 3 as contas viviam só em memória: reiniciar o processo zerava
tudo. O 2PC não funciona assim - um participante que votou SIM fez uma
PROMESSA ("se o coordenador mandar confirmar, eu confirmo") e precisa lembrar
dela depois de uma queda. Por isso o estado inteiro da agência (contas,
reservas/transações de participante, transações de coordenador e o outbox)
passa a ser gravado em ``<DATA_DIR>/estado-agencia-<id>.json``.

Gravação atômica - o arquivo nunca fica "pela metade":

1. escreve o JSON completo em um arquivo temporário na MESMA pasta;
2. ``flush`` + ``os.fsync`` no temporário: os bytes estão no disco, não só no
   cache do sistema operacional;
3. ``os.replace(temporario, definitivo)``: renomear dentro do mesmo sistema de
   arquivos é atômico no POSIX (e no Windows, com ``os.replace``). Quem ler o
   arquivo vê OU a versão antiga inteira OU a nova inteira;
4. ``fsync`` na pasta, para o próprio rename sobreviver a uma queda de energia
   (no Windows não é possível abrir pasta e esse passo é ignorado).

Se o processo morrer no meio do passo 1 ou 2, sobra só um ``.tmp`` órfão, que
é ignorado na leitura - o estado anterior continua íntegro.

Simplificação didática (declarada no roteiro): regravar o arquivo inteiro a
cada mudança é O(tamanho do estado). Um banco real usaria write-ahead log.
"""
import json
import os
import tempfile


def pasta_dados() -> str:
    """``DATA_DIR`` do ambiente (o volume do container) ou ``agencia/data``."""
    padrao = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
    pasta = os.path.abspath(os.environ.get("DATA_DIR") or padrao)
    os.makedirs(pasta, exist_ok=True)
    return pasta


def ler_json(caminho: str) -> dict | None:
    """Conteúdo do arquivo, ou ``None`` se ele ainda não existe."""
    try:
        with open(caminho, encoding="utf-8") as arquivo:
            return json.load(arquivo)
    except FileNotFoundError:
        return None


def gravar_json_atomico(caminho: str, dados: dict) -> None:
    pasta = os.path.dirname(caminho)
    descritor, temporario = tempfile.mkstemp(
        prefix=os.path.basename(caminho) + ".", suffix=".tmp", dir=pasta
    )
    try:
        with os.fdopen(descritor, "w", encoding="utf-8") as arquivo:
            json.dump(dados, arquivo, ensure_ascii=False, indent=1)
            arquivo.flush()
            os.fsync(arquivo.fileno())
        os.replace(temporario, caminho)
    except BaseException:
        try:
            os.unlink(temporario)
        except FileNotFoundError:
            pass
        raise
    _fsync_pasta(pasta)


def _fsync_pasta(pasta: str) -> None:
    try:
        fd = os.open(pasta, os.O_RDONLY)
    except OSError:
        return  # Windows: não dá para abrir uma pasta como arquivo
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
