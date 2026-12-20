"""Default seed content and preview samples for Beyond Flowers email templates."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from app.models.email_template import EmailTemplateSlug

SIGN_IN_URL = "https://zendora.gift/sign-in"
SUPPORT_EMAIL = "beyondflowers@zendora.gift"
BRAND_NAME = "Beyond Flowers by Zendora™"

_SPEC_PATH = Path(__file__).with_name("beyond_flowers_spec.json")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_GIFT_BLOCK_RE = re.compile(
    r"\[Use one applicable paragraph only\]\n"
    r"Physical: (?P<physical>.+)\n"
    r"Digital: (?P<digital>.+)\n"
    r"Personalized: (?P<personalized>.+)\n"
    r"Memorial tribute: (?P<memorial>.+)\n"
    r"Practical service: (?P<practical>.+)"
)
_URL_RE = re.compile(r"(https://[^\s<]+)")

FALLBACKS = {
    "funeral_home_name": "your funeral home",
    "funeral_home_manager": "Funeral Home Manager",
    "account_email": "your account email",
    "account_password": "Use your existing password, or reset it from the sign-in page.",
    "director_first_name": "there",
    "director_account_email": "your account email",
    "director_account_password": "Use your existing password, or reset it from the sign-in page.",
    "deceased_name": "your loved one",
    "family_full_name": "the family",
    "family_first_name": "there",
    "family_collection_link": SIGN_IN_URL,
    "collection_sharing_tools": SIGN_IN_URL,
    "family_access_link": SIGN_IN_URL,
    "order_id": "pending",
    "gift_name": "your gift",
    "recipient_full_name": "the recipient",
    "recipient_first_name": "there",
    "sender_display_name": "A friend",
    "tracking_link_if_available": "Tracking will be shared when it is available.",
    "reset_link": SIGN_IN_URL,
    "link_expiry": "in 1 hour",
    "gift_message_if_provided": "No personal message was included.",
    "recipient_safe_destination": "the selected delivery destination",
    "delivery_estimate_if_known": "",
    "redemption_link_if_ready": "",
    "recipient_gift_link": SIGN_IN_URL,
    "delivery_estimate": "The provider will confirm timing.",
    "confirmed_delivery_or_pickup_status": "updated",
    "pickup_or_delivery_instructions": "Please check your gift details for the latest instructions.",
    "recipient_safe_issue_summary": "There is an update on this gift.",
    "recipient_next_steps": "We will share the next step as soon as it is confirmed.",
    "vendor_name": "your business",
    "vendor_contact_first_name": "there",
    "vendor_contact_name": "Vendor contact",
    "vendor_contact_email": "the vendor contact email",
    "vendor_order_link": SIGN_IN_URL,
    "acknowledgement_due": "as soon as possible",
    "order_status": "updated",
    "authorized_change_summary": "The order details were updated.",
    "vendor_next_steps": "Please review the order before proceeding.",
    "expected_milestone": "the next fulfillment update",
    "milestone_due": "as soon as possible",
    "reporting_period": "the current period",
    "payment_amount_currency": "the confirmed amount",
    "payment_status": "issued",
    "payment_reference": "pending",
    "statement_link": SIGN_IN_URL,
    "purchaser_first_name": "there",
    "purchaser_full_name": "the purchaser",
    "total_paid_currency": "the confirmed total",
    "purchaser_order_link": SIGN_IN_URL,
    "receipt_link": SIGN_IN_URL,
    "payment_date": "the payment date",
    "confirmed_fulfillment_status": "updated",
    "purchaser_safe_next_steps": "We will share the next confirmed step.",
    "purchaser_safe_issue_summary": "There is an update on this order.",
    "confirmed_cancellation_or_refund_status": "updated",
    "refund_amount_currency": "not applicable",
    "refund_timing": "not applicable",
    "checkout_retry_link": SIGN_IN_URL,
    "feedback_link": SIGN_IN_URL,
    "director_full_name": "the funeral home contact",
    "registration_status": "registered",
    "admin_funeral_home_link": SIGN_IN_URL,
    "admin_vendor_link": SIGN_IN_URL,
    "collection_id": "pending",
    "collection_status": "created",
    "admin_collection_link": SIGN_IN_URL,
    "fulfillment_route": "standard",
    "admin_next_steps": "Review the record in the admin panel.",
    "admin_order_link": SIGN_IN_URL,
    "vendor_order_method": "the vendor's agreed process",
    "exception_type": "order exception",
    "exception_status": "open",
    "refund_status_and_amount": "not applicable",
    "message_id": "unknown",
    "stakeholder_type": "unknown",
    "related_record_id": "unknown",
    "sanitized_failure_reason": "delivery failed",
    "admin_delivery_log_link": SIGN_IN_URL,
    "report_date": "today",
    "collection_count": "0",
    "paid_order_count": "0",
    "pending_manual_count": "0",
    "open_exception_count": "0",
    "overdue_count": "0",
    "admin_dashboard_link": SIGN_IN_URL,
    "commission_earned": "0.00",
    "commission_paid": "0.00",
    "gift_type": "physical",
}


def _load_spec() -> list[dict]:
    payload = json.loads(_SPEC_PATH.read_text(encoding="utf-8"))
    return list(payload["templates"])


def apply_gift_type_conditionals(body: str) -> str:
    """Replace the spec's one-of gift paragraphs with a Jinja conditional."""

    def _replace(match: re.Match) -> str:
        return (
            '{% if gift_type == "digital" %}Digital: ' + match.group("digital") + "\n"
            '{% elif gift_type == "personalized" %}Personalized: ' + match.group("personalized") + "\n"
            '{% elif gift_type == "memorial" %}Memorial tribute: ' + match.group("memorial") + "\n"
            '{% elif gift_type == "service" %}Practical service: ' + match.group("practical") + "\n"
            "{% else %}Physical: " + match.group("physical") + "\n"
            "{% endif %}"
        )

    return _GIFT_BLOCK_RE.sub(_replace, body)


def _escape_keeping_jinja(text: str) -> str:
    parts: list[str] = []
    last = 0
    for match in re.finditer(r"(\{\{.*?\}\}|\{%.*?%\})", text, flags=re.DOTALL):
        parts.append(html.escape(text[last:match.start()]))
        parts.append(match.group(0))
        last = match.end()
    parts.append(html.escape(text[last:]))
    return "".join(parts)


def spec_body_to_html(body: str) -> str:
    """Turn approved plain-text copy into a branded HTML email."""
    prepared = apply_gift_type_conditionals(body)
    escaped = _escape_keeping_jinja(prepared)
    linked = _URL_RE.sub(r'<a href="\1">\1</a>', escaped)
    html_body = linked.replace("\n", "<br>\n")
    return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{html.escape(BRAND_NAME)}</title>
</head>
<body style="margin:0;padding:0;background:#FFFDFF;color:#373234;font-family:Arial,sans-serif;line-height:1.6;">
    <div style="max-width:600px;margin:0 auto;padding:24px;">
        <div style="background:#4B2A3D;color:#FFFDFF;padding:20px 24px;border-radius:12px 12px 0 0;">
            <div style="font-size:18px;font-weight:700;">{html.escape(BRAND_NAME)}</div>
        </div>
        <div style="background:#FFFFFF;border:1px solid #D5C9C0;border-top:0;padding:28px 24px;border-radius:0 0 12px 12px;">
            {html_body}
        </div>
        <div style="text-align:center;margin-top:16px;color:#37323480;font-size:12px;">
            Questions? Email <a href="mailto:{SUPPORT_EMAIL}">{SUPPORT_EMAIL}</a>
        </div>
    </div>
</body>
</html>"""


def placeholders_in(*texts: str) -> list[str]:
    found: list[str] = []
    for text in texts:
        for name in _PLACEHOLDER_RE.findall(text or ""):
            if name not in found:
                found.append(name)
    return found


def variables_for(subject: str, body: str) -> list[dict]:
    names = placeholders_in(subject, body)
    if "gift_type" not in names and "[Use one applicable paragraph only]" in body:
        names.append("gift_type")
    return [
        {"name": name, "description": name.replace("_", " ")}
        for name in names
    ]


def sample_context_for(subject: str, body: str) -> dict[str, str]:
    context = dict(FALLBACKS)
    context.update(
        {
            "funeral_home_name": "Riverside Chapel",
            "funeral_home_manager": "Morgan Hale",
            "account_email": "family@example.com",
            "account_password": "TempPass123",
            "director_first_name": "Dana",
            "director_account_email": "director@example.com",
            "director_account_password": "TempPass123",
            "deceased_name": "John Doe",
            "family_full_name": "Jane Family",
            "family_first_name": "Jane",
            "family_collection_link": "https://zendora.gift/w/abc123",
            "collection_sharing_tools": "https://zendora.gift/sign-in",
            "family_access_link": "https://zendora.gift/w/abc123",
            "order_id": "1001",
            "gift_name": "Sympathy flowers",
            "recipient_full_name": "Jane Family",
            "recipient_first_name": "Jane",
            "sender_display_name": "Alex Buyer",
            "tracking_link_if_available": "https://zendora.gift/order/1001",
            "reset_link": "https://zendora.gift/reset-password?token=sample",
            "vendor_name": "Bloom Vendor",
            "vendor_contact_first_name": "Riley",
            "vendor_contact_name": "Riley Vendor",
            "vendor_contact_email": "vendor@example.com",
            "purchaser_first_name": "Alex",
            "purchaser_full_name": "Alex Buyer",
            "total_paid_currency": "$24.50",
            "gift_type": "physical",
            "collection_id": "abc123",
            "director_full_name": "Dana Director",
        }
    )
    for name in placeholders_in(subject, body):
        context.setdefault(name, FALLBACKS.get(name, "sample"))
    return context


def _build_defaults() -> tuple[list[dict], dict[str, dict]]:
    defaults: list[dict] = []
    samples: dict[str, dict] = {}
    for row in _load_spec():
        html_body = spec_body_to_html(row["body"])
        defaults.append(
            {
                "slug": row["slug"],
                "name": f"{row['code']} — {row['name']}",
                "subject": row["subject"],
                "body": html_body,
                "description": f"{row['recipient']}. Trigger: {row['trigger']}",
                "available_variables": variables_for(row["subject"], row["body"]),
                "is_active": bool(row["is_active"]),
                "code": row["code"],
                "stakeholder": row["stakeholder"],
                "recipient": row["recipient"],
                "approval_status": row["approval_status"],
                "trigger_event": row["trigger"],
            }
        )
        samples[row["slug"]] = sample_context_for(row["subject"], row["body"])
    return defaults, samples


DEFAULT_EMAIL_TEMPLATES, SAMPLE_EMAIL_CONTEXTS = _build_defaults()
DEFAULT_EMAIL_TEMPLATES_BY_SLUG = {row["slug"]: row for row in DEFAULT_EMAIL_TEMPLATES}

# Kept so older migrations that import this name continue to load.
ORDER_STATUS_EMAIL_SLUGS = frozenset()

REJECTED_EMAIL_SLUGS = frozenset(
    {EmailTemplateSlug.FD_07.value, EmailTemplateSlug.FD_08.value}
)
