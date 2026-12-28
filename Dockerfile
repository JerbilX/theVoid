# Ref: docs/adr/0004-lightweight-gateway-daemon-runtime.md
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 1000 thevoid \
    && useradd --system --uid 1000 --gid 1000 --create-home --home-dir /home/thevoid thevoid

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src/ ./src/

RUN pip install --no-cache-dir ".[daemon]"

USER thevoid

STOPSIGNAL SIGTERM

ENTRYPOINT ["theVoid", "daemon"]
