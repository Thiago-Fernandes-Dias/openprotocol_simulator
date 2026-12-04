# Imagem do simulador de controladoras Open Protocol (Python stdlib, sem dependências externas).
FROM python:3.12-slim

WORKDIR /app

# O pacote é copiado como subdiretório para que `python -m openprotocol_simulator` o resolva.
COPY . /app/openprotocol_simulator

ENV PYTHONPATH=/app
ENV PYTHONDONTWRITEBYTECODE=1

EXPOSE 4545 4546 4547

CMD ["python", "-m", "openprotocol_simulator", "--host", "0.0.0.0"]
