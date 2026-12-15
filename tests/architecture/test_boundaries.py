"""Architecture guard tests: import-linter contracts plus the checks it cannot express."""

import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
CONFIG = BACKEND / ".importlinter"
MODULES_DIR = BACKEND / "apps"
# Temp files created by the violation probes; git-ignored (see the repo .gitignore).
PROBE_NAME = "_tmp_violation.py"


def _module_names() -> list[str]:
    return sorted(
        p.name
        for p in MODULES_DIR.iterdir()
        if p.name != "kernel" and (p / "__init__.py").is_file()
    )


def _lint_imports() -> subprocess.CompletedProcess:
    # The console script lives next to the interpreter of the active (uv) environment.
    script = Path(sys.executable).parent / "lint-imports"
    return subprocess.run(
        [str(script), str(CONFIG)],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _assert_probe_is_rejected(probe: Path, source: str, contract_name: str) -> None:
    assert not probe.exists(), f"stale probe file {probe}: delete it"
    try:
        probe.write_text(source)
        result = _lint_imports()
    finally:
        probe.unlink(missing_ok=True)
    output = result.stdout + result.stderr
    assert result.returncode != 0, f"lint-imports accepted a forbidden import:\n{output}"
    assert contract_name in output, f"expected contract {contract_name!r} in output:\n{output}"
    assert "BROKEN" in output, output
    assert not probe.exists()


def test_every_module_is_covered_by_importlinter():
    assert CONFIG.is_file(), ".importlinter is missing"
    text = CONFIG.read_text()
    names = _module_names()
    assert names, "no modules found under apps/"
    for name in names:
        assert f"apps.{name}" in text, f"module {name!r} is not covered by .importlinter"
        assert re.search(rf"^name\s*=.*\b{name}\b.*$", text, re.MULTILINE), (
            f"module {name!r} has no named contract in .importlinter"
        )
        if (MODULES_DIR / name / "api").is_dir():
            assert f"apps.{name}.api" in text, f"{name!r} has an api/ layer but no api contract"


def test_lint_imports_passes():
    result = _lint_imports()
    assert result.returncode == 0, result.stdout + result.stderr


def test_cross_module_internal_import_is_rejected():
    probe = MODULES_DIR / "identity" / PROBE_NAME
    _assert_probe_is_rejected(
        probe,
        "from apps.audit.models import AuditLog  # noqa: F401\n",
        "audit: other modules may only import audit.contracts",
    )


def test_other_direction_cross_module_import_is_rejected():
    probe = MODULES_DIR / "audit" / PROBE_NAME
    _assert_probe_is_rejected(
        probe,
        "from apps.identity.selectors import get_user  # noqa: F401\n",
        "identity: other modules may only import identity.contracts",
    )


def test_api_layer_cannot_import_own_models():
    probe = MODULES_DIR / "identity" / "api" / PROBE_NAME
    _assert_probe_is_rejected(
        probe,
        "from apps.identity.models import User  # noqa: F401\n",
        "identity: api must not import identity.models",
    )


def test_kernel_cannot_import_modules():
    probe = MODULES_DIR / "kernel" / PROBE_NAME
    _assert_probe_is_rejected(
        probe,
        "from apps.audit import contracts  # noqa: F401\n",
        "kernel must not import modules",
    )


def test_no_objects_access_in_api_layer():
    offenders = [
        f"{path.relative_to(BACKEND)}:{lineno}: {line.strip()}"
        for path in sorted(MODULES_DIR.glob("*/api/*.py"))
        for lineno, line in enumerate(path.read_text().splitlines(), start=1)
        if ".objects." in line
    ]
    assert not offenders, "ORM manager access in the API layer:\n" + "\n".join(offenders)
