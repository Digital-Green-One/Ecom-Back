import importlib
import shutil
import sys
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.unit

APPS_DIR = Path(settings.BASE_DIR) / "apps"
PROBE = APPS_DIR / "zz_probe"
EXPECTED = [
    "__init__.py",
    "apps.py",
    "models.py",
    "contracts.py",
    "services.py",
    "selectors.py",
    "migrations/__init__.py",
]


def _cleanup():
    shutil.rmtree(PROBE, ignore_errors=True)
    for module in [
        m for m in sys.modules if m == "apps.zz_probe" or m.startswith("apps.zz_probe.")
    ]:
        sys.modules.pop(module, None)


def test_creates_expected_files():
    try:
        call_command("startapp", "zz_probe")
        for rel in EXPECTED:
            assert (PROBE / rel).is_file(), rel
        text = (PROBE / "apps.py").read_text()
        assert 'name = "apps.zz_probe"' in text
        assert 'label = "zz_probe"' in text
        assert "class ZzProbeConfig(AppConfig)" in text
    finally:
        _cleanup()


def test_generated_modules_import():
    try:
        call_command("startapp", "zz_probe")
        importlib.invalidate_caches()
        assert importlib.import_module("apps.zz_probe.contracts")
    finally:
        _cleanup()


@pytest.mark.parametrize(
    "name",
    [
        "config",
        "kernel",
        "identity",
        "Catalog",
        "my-app",
        "django",
        "a",
        "9x",
        "test",
        "tests",
        "auth",
        "sessions",
        "contenttypes",
    ],
)
def test_rejects_bad_names(name):
    existed = (APPS_DIR / name).exists()
    with pytest.raises(CommandError):
        call_command("startapp", name)
    assert (APPS_DIR / name).exists() == existed
    if not existed:
        assert not (APPS_DIR / name).exists()
