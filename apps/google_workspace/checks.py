"""Fail closed at boot: Google enabled without a usable token encryption key is a config error."""

from django.conf import settings
from django.core.checks import Error, register

from apps.google_workspace import crypto


@register()
def google_encryption_key_check(app_configs, **kwargs):
    enabled = bool(
        settings.GOOGLE_OAUTH_CLIENT_ID
        or settings.GOOGLE_OAUTH_CLIENT_SECRET
        or settings.GOOGLE_OAUTH_REDIRECT_URI
    )
    if not enabled:
        return []
    errors = []
    if not (
        settings.GOOGLE_OAUTH_CLIENT_ID
        and settings.GOOGLE_OAUTH_CLIENT_SECRET
        and settings.GOOGLE_OAUTH_REDIRECT_URI
    ):
        errors.append(
            Error(
                "GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET and GOOGLE_OAUTH_REDIRECT_URI "
                "must all be set, or all be blank.",
                id="google_workspace.E001",
            )
        )
    problem = crypto.validate_key_setting()
    if problem:
        errors.append(Error(problem, id="google_workspace.E002"))
    return errors
