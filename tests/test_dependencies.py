"""Direct imports must be declared dependencies, not only transitive ones."""

import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_redis_is_a_direct_dependency():
    deps = tomllib.loads(PYPROJECT.read_text())["project"]["dependencies"]
    assert any(d.replace(" ", "").lower().startswith("redis>") for d in deps)
