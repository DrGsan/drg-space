FROM python:3.15.2-slim-trixie@sha256:63bb298d2b7b88f176f51b5189f54ce6535c997682ea70885d2132f5d473a8a5
WORKDIR /check
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.lock.txt ./constraints.txt
RUN pip install --no-cache-dir --constraint constraints.txt Flask PyJWT cryptography pydantic httpx pytest
COPY app/federation ./app/federation
COPY scripts/federation-smoke.py ./scripts/federation-smoke.py
COPY scripts/federation/docker_node.py ./scripts/federation/docker_node.py
COPY tests/test_federation_protocol.py tests/test_federation_probe.py ./tests/
CMD ["python", "scripts/federation/docker_node.py", "serve"]
