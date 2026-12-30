"""Both federation builds use an allowlist instead of the full checkout."""
from pathlib import Path
import runpy
import shlex
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script,builder", [
    ("federation-docker.py", "build_context"),
    ("federation-prototype.py", "context"),
])
def test_federation_docker_inputs(script, builder, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    scope = runpy.run_path(str(ROOT / "scripts" / script))
    scope[builder](tmp_path)
    for line in (tmp_path / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY "):
            for source in shlex.split(line)[1:-1]:
                assert (tmp_path / source).exists(), source
    for filename in ("requirements.lock.txt", "requirements-test.lock.txt"):
        assert (tmp_path / filename).read_bytes() == (ROOT / filename).read_bytes()
    if builder == "context":
        assert (tmp_path / "locales/languages.json").is_file()
    assert not (tmp_path / ".env").exists()
