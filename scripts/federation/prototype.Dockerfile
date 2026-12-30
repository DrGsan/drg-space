FROM python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS deps
WORKDIR /check
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.lock.txt requirements-test.lock.txt ./
RUN pip install --no-cache-dir -r requirements.lock.txt -r requirements-test.lock.txt
FROM deps
COPY app ./app
COPY VERSION CHANGELOG.md ./
COPY locales ./locales
COPY scripts/federation/prototype_node.py scripts/federation/prototype_client.py scripts/federation/call_media_bridge.py ./scripts/federation/
COPY scripts/federation/prototype_gateway.py ./scripts/federation/
COPY scripts/federation/database_scenario.py ./scripts/federation/
COPY scripts/federation-smoke.py ./scripts/
COPY tests ./tests
CMD ["python", "scripts/federation/prototype_node.py", "serve"]
