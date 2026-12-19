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
    "newsletter_confirm": (
        "Confirm your subscription",
        "Please confirm your newsletter subscription: {link}\n"
        "If you did not ask for it, ignore this email.",
    ),
    "newsletter_welcome": (
        "You are subscribed",
        "Thanks for subscribing to our newsletter.\nUnsubscribe any time: {link}",
    ),
    "inquiry_received": (
        "We received your message {number}",
        'Hi {name}, thanks for contacting us. Your message "{subject}" ({number}) reached '
        "our team and we will reply soon.",
    ),
    "inquiry_staff_alert": (
        "New inquiry {number}: {subject}",
        "{name} ({contact}) wrote in: {subject}. Open the admin inbox to read and reply.",
    ),
    "topup_approved": (
        "Wallet top-up approved",
        "Your top-up of {amount} {currency} was approved and added to your wallet.",
    ),
    "topup_rejected": (
        "Wallet top-up not approved",
        "We could not approve your top-up of {amount} {currency}. Reason: {reason}",
    ),
    "topup_received": (
        "Wallet top-up received",
        "Your online top-up of {amount} {currency} was received and added to your wallet.",
    ),
    "withdrawal_approved": (
        "Withdrawal {number} approved",
        "Your withdrawal request {number} of {amount} {currency} was approved and is queued "
        "for payout. We will email you again once it is paid.",
    ),
    "withdrawal_rejected": (
        "Withdrawal {number} not approved",
        "We could not approve your withdrawal request {number} of {amount} {currency}. "
        "Reason: {reason}\nThe amount is back in your available wallet balance.",
    ),
    "withdrawal_paid": (
        "Withdrawal {number} paid",
        "Your withdrawal {number} of {amount} {currency} was paid out. "
        "Transaction reference: {txn_ref}",
    ),
    "withdrawal_failed": (
        "Withdrawal {number} could not be paid",
        "The payout for your withdrawal {number} of {amount} {currency} failed. "
        "Reason: {reason}\nThe amount is back in your available wallet balance.",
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
    "newsletter_confirm": "security",
    "newsletter_welcome": "promotion",
    "inquiry_received": "security",
    "inquiry_staff_alert": "security",
    "topup_approved": "payment",
    "topup_rejected": "payment",
    "topup_received": "payment",
    "withdrawal_approved": "payment",
    "withdrawal_rejected": "payment",
    "withdrawal_paid": "payment",
    "withdrawal_failed": "payment",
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
