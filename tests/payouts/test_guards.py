"""Boundary guards for payouts: other modules reach it only through payouts.contracts."""

from tests.architecture.test_boundaries import MODULES_DIR, PROBE_NAME, _assert_probe_is_rejected


def test_other_modules_cannot_import_payouts_internals():
    probe = MODULES_DIR / "accounting" / PROBE_NAME
    _assert_probe_is_rejected(
        probe,
        "from apps.payouts.models import PayoutBatch  # noqa: F401\n",
        "payouts: other modules may only import payouts.contracts",
    )


def test_payouts_cannot_import_other_modules_internals():
    probe = MODULES_DIR / "payouts" / PROBE_NAME
    _assert_probe_is_rejected(
        probe,
        "from apps.wallet.models import Wallet  # noqa: F401\n",
        "wallet: other modules may only import wallet.contracts",
    )


def test_payouts_api_cannot_import_its_models():
    probe = MODULES_DIR / "payouts" / "api" / PROBE_NAME
    _assert_probe_is_rejected(
        probe,
        "from apps.payouts.models import PayoutBatch  # noqa: F401\n",
        "payouts: api must not import payouts.models",
    )
