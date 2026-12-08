# Imagem do simulador de controladoras Open Protocol.
FROM python:3.12-slim

WORKDIR /app/openprotocol_simulator

RUN pip install --no-cache-dir poetry && \
    poetry config virtualenvs.create false

COPY pyproject.toml poetry.lock* ./
RUN poetry install --only main --no-interaction --no-ansi

# O pacote é copiado como subdiretório para que `python -m openprotocol_simulator` o resolva.
COPY . /app/openprotocol_simulator

WORKDIR /app
ENV PYTHONPATH=/app
ENV PYTHONDONTWRITEBYTECODE=1

EXPOSE 4545 4546 4547

CMD ["python", "-m", "openprotocol_simulator", "--host", "0.0.0.0"]
