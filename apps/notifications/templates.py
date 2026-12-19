"""Email templates: (subject, text body, one-line HTML paragraph) with `{placeholders}`. Context
values are HTML-escaped in the HTML body only."""

from django.utils.html import escape

TEMPLATES = {
    "order_placed": (
        "Order {number} received",
        "Thanks for your order {number}. Total: {total} {currency}. We will keep you posted.",
    ),
    "order_shipped": ("Order {number} is on its way", "Your order {number} has been shipped."),
    "order_delivered": (
        "Order {number} delivered",
        "Your order {number} was delivered. Thank you for shopping with us.",
    ),
    "order_cancelled": ("Order {number} cancelled", "Your order {number} has been cancelled."),
    "payment_received": (
        "Payment received for order {number}",
        "We received your payment of {amount} {currency} for order {number}.",
    ),
    "password_reset": (
        "Reset your password",
        "Use this link to reset your password: {link}\n"
        "It works once and expires in 30 minutes. If you did not ask for it, ignore this email.",
    ),
    "email_verify": (
        "Confirm your email address",
        "Confirm your email address with this link: {link}\n"
        "It works once and expires in 24 hours. If you did not create an account, ignore this.",
    ),
    "password_changed": (
        "Your password was changed",
        "The password on your account was just changed and every other device was signed out.\n"
        "If this was not you, reset your password right away: {link}",
    ),
}
CATEGORY = {
    "order_placed": "order",
    "order_shipped": "order",
    "order_delivered": "order",
    "order_cancelled": "order",
    "payment_received": "payment",
    "password_reset": "security",
    "email_verify": "security",
    "password_changed": "security",
}


class _Safe(dict):
    def __missing__(self, key):
        return ""


def render(template: str, context: dict) -> tuple[str, str, str]:
    """Returns (subject, text, html). Unknown template: KeyError."""
    subject, body = TEMPLATES[template]
    ctx = _Safe({k: str(v) for k, v in context.items()})
    html_ctx = _Safe({k: escape(v) for k, v in ctx.items()})
    html = "<p>" + body.format_map(html_ctx).replace("\n", "<br>") + "</p>"
    return subject.format_map(ctx), body.format_map(ctx), html
