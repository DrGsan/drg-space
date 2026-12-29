"""Keep development and the server and federation images on the same Python."""
from pathlib import Path
import re

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("dockerfile", [
    "Dockerfile",
    "scripts/federation/Dockerfile",
    "scripts/federation/prototype.Dockerfile",
])
def test_python_base_matches_project_version(dockerfile):
    version = (ROOT / ".python-version").read_text().strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    bases = re.findall(r"^FROM\s+python:([\d.]+)\b", (ROOT / dockerfile).read_text(), re.M)
    assert bases and set(bases) == {version}
