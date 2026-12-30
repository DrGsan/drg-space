"""Check the production dependency closure using the CI environment's wheel metadata."""
from importlib.metadata import requires
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


ROOT = Path(__file__).resolve().parents[1]


def requirements(filename):
    for line in (ROOT / filename).read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            yield Requirement(line)


def pins(filename):
    versions = {}
    for requirement in requirements(filename):
        name = canonicalize_name(requirement.name)
        assert name not in versions
        pin, = requirement.specifier
        assert pin.operator == "==" and "*" not in pin.version
        versions[name] = pin.version
    return versions


def test_runtime_dependencies_are_pinned_separately_from_test_tools():
    runtime = pins("requirements.lock.txt")
    tools = pins("requirements-test.lock.txt")
    assert not runtime.keys() & tools.keys()
    assert {"pytest", "websockets"} <= tools.keys()
    pending = list(requirements("requirements.txt"))
    visited = set()
    while pending:
        requirement = pending.pop()
        name = canonicalize_name(requirement.name)
        assert name in runtime, f"Missing runtime pin for {requirement}"
        assert runtime[name] in requirement.specifier, requirement
        key = name, frozenset(requirement.extras)
        if key in visited:
            continue
        visited.add(key)
        for dependency in map(Requirement, requires(name) or []):
            marker = dependency.marker
            if not marker or any(marker.evaluate({"extra": extra}) for extra in requirement.extras | {""}):
                pending.append(dependency)
    assert set(runtime) == {name for name, _ in visited}
