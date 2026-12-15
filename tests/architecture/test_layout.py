"""Layout guards: first-party Django apps live under backend/apps/, config holds no apps."""

import importlib.util
from pathlib import Path

import pytest
from django.apps import apps as django_apps
from django.conf import settings

BACKEND = Path(__file__).resolve().parents[2]
THIRD_PARTY_OR_TEST = {
    "django",
    "rest_framework",
    "drf_spectacular",
    "rest_framework_simplejwt",
    "tests",
}


def test_no_legacy_top_level_packages():
    assert not (BACKEND / "modules").exists()
    assert not (BACKEND / "kernel").exists()
    assert importlib.util.find_spec("modules") is None
    assert importlib.util.find_spec("kernel") is None


def test_first_party_apps_live_under_apps():
    offenders = [
        entry
        for entry in settings.INSTALLED_APPS
        if entry.split(".")[0] not in THIRD_PARTY_OR_TEST and not entry.startswith("apps.")
    ]
    assert not offenders, f"first-party apps outside apps/: {offenders}"


@pytest.mark.parametrize("label", ["kernel", "audit", "identity"])
def test_app_labels_unchanged(label):
    assert django_apps.get_app_config(label).name == f"apps.{label}"


def test_config_has_no_business_apps():
    for forbidden in ("models.py", "apps.py"):
        assert not (BACKEND / "config" / forbidden).exists()
