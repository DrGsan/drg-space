FROM python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
WORKDIR /check
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.lock.txt requirements-test.lock.txt ./
RUN pip install --no-cache-dir -c requirements.lock.txt -c requirements-test.lock.txt Flask PyJWT cryptography pydantic httpx pytest
COPY app/federation ./app/federation
COPY scripts/federation-smoke.py ./scripts/federation-smoke.py
COPY scripts/federation/docker_node.py ./scripts/federation/docker_node.py
COPY tests/test_federation_protocol.py tests/test_federation_probe.py ./tests/
CMD ["python", "scripts/federation/docker_node.py", "serve"]
