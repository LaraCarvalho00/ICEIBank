# Imagem de UMA agência do ICEIBank (Sprint 4). A mesma imagem roda as 3
# agências; o que muda é a variável AGENCIA_ID (ver docker-compose.yml).
FROM python:3.12-slim

# uv: o mesmo gerenciador de dependências usado fora do container.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/dados

# Dependências primeiro (camada em cache enquanto o pyproject/uv.lock não mudam).
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project

COPY src ./src
COPY estado_transacoes.py historico_lideranca.py mesclar_logs.py ./

# Estado persistido (contas, reservas, transações) e logs .jsonl: no VOLUME,
# para sobreviver à recriação do container.
VOLUME ["/dados"]

ENV PATH="/app/.venv/bin:$PATH" \
    AGENCIA_ID=0 \
    PORTA=4000
EXPOSE 4000 4001 4002

HEALTHCHECK --interval=5s --timeout=2s --start-period=5s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORTA\"]}/saude', timeout=2)"

# exec: o uvicorn vira o PID 1 e recebe os sinais do docker stop.
CMD ["sh", "-c", "exec uvicorn src.main:app --host 0.0.0.0 --port ${PORTA}"]
