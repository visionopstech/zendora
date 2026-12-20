import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import PASSWORD_RESET_TOKEN_EXPIRE_HOURS
from app.core.database import AsyncSessionLocal
from app.models.email_template import EmailTemplateSlug
from app.models.gift_collection import GiftCollection
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.models.vendor import Vendor
from app.services.email_context import (
    beyond_flowers_collection_context,
    beyond_flowers_order_context,
    first_name,
    group_order_products_by_vendor,
    is_funeral_home_destination,
    user_name,
    active_vendor_users,
)
from app.services.email_template_defaults import (
    DEFAULT_EMAIL_TEMPLATES_BY_SLUG,
    REJECTED_EMAIL_SLUGS,
    SIGN_IN_URL,
)
from app.services.email_template_service import EmailTemplateService

logger = logging.getLogger(__name__)

POST_PAYMENT_STATUSES = frozenset(
    {
        OrderStatus.PAID.value,
        OrderStatus.REFUNDED.value,
        OrderStatus.PROCESSING.value,
        OrderStatus.SHIPPING.value,
        OrderStatus.COMPLETED.value,
    }
)

_PAID_ONLY_STATUSES = frozenset(
    {OrderStatus.FAILED.value, OrderStatus.CANCELED.value}
)


def order_ready_for_status_email(order: Order) -> bool:
    """True when the order has been paid, so a later status email is allowed."""
    if order.status in POST_PAYMENT_STATUSES:
        return True
    return order.status in _PAID_ONLY_STATUSES and order.paid_at is not None


@dataclass
class StatusEmailDelivery:
    audience: str
    email: str
    sent: bool

template_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates", "emails")
jinja_env = Environment(
    loader=FileSystemLoader(template_dir),
    autoescape=select_autoescape(["html", "xml"]),
)


def _ses_client():
    kwargs: dict[str, Any] = {
        "region_name": settings.aws_region,
        "config": Config(
            connect_timeout=5,
            read_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    }
    if settings.aws_access_key_id and settings.aws_secret_access_key:
        kwargs["aws_access_key_id"] = settings.aws_access_key_id
        kwargs["aws_secret_access_key"] = settings.aws_secret_access_key
    return boto3.client("ses", **kwargs)


def _from_address() -> str:
    from_name = settings.ses_from_name or "Beyond Flowers by Zendora"
    return f"{from_name} <{settings.ses_from_email}>"


class EmailService:
    """Send emails via Amazon SES, optionally rendered from DB templates."""

    def __init__(self, db: Optional[AsyncSession] = None):
        self.db = db
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = _ses_client()
        return self._client

    async def send_email(
        self,
        to_email: str,
        subject: str,
        html_content: str,
        plain_content: Optional[str] = None,
    ) -> bool:
        """Send an email via Amazon SES."""
        try:
            body: dict[str, Any] = {
                "Html": {"Data": html_content, "Charset": "UTF-8"},
            }
            if plain_content:
                body["Text"] = {"Data": plain_content, "Charset": "UTF-8"}

            await asyncio.to_thread(
                self.client.send_email,
                Source=_from_address(),
                Destination={"ToAddresses": [to_email]},
                Message={
                    "Subject": {"Data": subject, "Charset": "UTF-8"},
                    "Body": body,
                },
            )
            return True
        except (BotoCoreError, ClientError, Exception) as exc:
            logger.error("Error sending email to %s: %s", to_email, exc)
            return False

    async def send_templated_email(
        self,
        slug: str,
        to_email: str,
        context: dict[str, Any],
        *,
        related_record_id: str = "",
        stakeholder_type: str = "",
    ) -> bool:
        """Load a DB template by slug, render it, and send."""
        if slug in REJECTED_EMAIL_SLUGS:
            logger.info("Skipping rejected email template %s", slug)
            return False
        if not to_email:
            logger.warning("Skipping templated email %s: empty recipient", slug)
            return False

        template_service = EmailTemplateService(self.db) if self.db else None
        template = await template_service.get_by_slug(slug) if template_service else None
        default = DEFAULT_EMAIL_TEMPLATES_BY_SLUG.get(slug)
        if template:
            if template.approval_status == "rejected":
                logger.info("Skipping rejected email template %s", slug)
                return False
            if not template.is_active:
                logger.warning("Skipping inactive email template %s", slug)
                return False
            subject, body = template.subject, template.body
        elif default:
            if default.get("approval_status") == "rejected" or not default.get("is_active", True):
                logger.warning("Skipping inactive default email template %s", slug)
                return False
            subject, body = default["subject"], default["body"]
        else:
            logger.error("Email template %s not found", slug)
            return False

        renderer = template_service or EmailTemplateService.__new__(EmailTemplateService)
        rendered_subject, html_content = renderer.render(subject, body, context)
        sent = await self.send_email(to_email, rendered_subject, html_content)
        if not sent and slug != EmailTemplateSlug.ADM_08.value:
            await self.notify_delivery_failure(
                message_id=slug,
                stakeholder_type=stakeholder_type or slug.split("-")[0],
                related_record_id=related_record_id,
                reason="The automated email could not be delivered.",
            )
        return sent

    async def _super_admin_emails(self) -> list[str]:
        if not self.db:
            return []
        result = await self.db.execute(
            select(User.email).where(
                User.role == UserRole.SUPER_ADMIN.value,
                User.is_active.is_(True),
            )
        )
        return [email for email in result.scalars().all() if email]

    async def _send_to_admins(self, slug: str, context: dict[str, Any], related_id: str = "") -> None:
        for email in await self._super_admin_emails():
            await self.send_templated_email(
                slug,
                email,
                context,
                related_record_id=related_id,
                stakeholder_type="administration",
            )

    async def notify_order_created(self, order: Order) -> None:
        """Send Beyond Flowers order-created emails to each stakeholder."""
        context = beyond_flowers_order_context(order)
        related = str(order.tracking_code or order.id)

        vendor_groups = group_order_products_by_vendor(order)
        manual_fulfillment = False
        for vendor, vendor_products in vendor_groups.values():
            vendor_context = dict(context)
            vendor_context["vendor_name"] = vendor.name or ""
            vendor_context["gift_name"] = ", ".join(
                item.product_name for item in vendor_products if item.product_name
            ) or context["gift_name"]
            users = active_vendor_users(vendor)
            if not users:
                manual_fulfillment = True
            for user in users:
                vendor_context["vendor_contact_first_name"] = first_name(user)
                await self.send_templated_email(
                    EmailTemplateSlug.VEN_03.value,
                    user.email,
                    vendor_context,
                    related_record_id=related,
                    stakeholder_type="vendors",
                )

        if order.family_admin and order.family_admin.email:
            await self.send_templated_email(
                EmailTemplateSlug.FAM_04.value,
                order.family_admin.email,
                context,
                related_record_id=related,
                stakeholder_type="families",
            )

        if order.visitor and order.visitor.email:
            await self.send_templated_email(
                EmailTemplateSlug.PUR_01.value,
                order.visitor.email,
                context,
                related_record_id=related,
                stakeholder_type="purchasers",
            )

        director = order.gift_collection.director if order.gift_collection else None
        if director and director.email:
            await self.send_templated_email(
                EmailTemplateSlug.FD_05.value,
                director.email,
                context,
                related_record_id=related,
                stakeholder_type="funeral_directors",
            )

        admin_context = dict(context)
        admin_context["fulfillment_route"] = (
            "manual" if manual_fulfillment else "vendor"
        )
        admin_context["admin_next_steps"] = (
            "Submit this order to the supplier manually."
            if manual_fulfillment
            else "Monitor vendor fulfillment."
        )
        await self._send_to_admins(EmailTemplateSlug.ADM_04.value, admin_context, related)
        if manual_fulfillment:
            await self._send_to_admins(EmailTemplateSlug.ADM_05.value, admin_context, related)

    async def _record_status_email(
        self,
        deliveries: list[StatusEmailDelivery],
        audience: str,
        slug: str,
        to_email: Optional[str],
        context: dict[str, Any],
    ) -> None:
        if not to_email:
            return
        sent = await self.send_templated_email(slug, to_email, context)
        deliveries.append(StatusEmailDelivery(audience=audience, email=to_email, sent=sent))

    def _status_slugs(self, order: Order) -> dict[str, Optional[str]]:
        status = order.status
        mapping = {
            "family_admin": None,
            "buyer": None,
            "vendor": None,
            "director": None,
            "super_admin": None,
        }
        if status == OrderStatus.SHIPPING.value:
            mapping.update(
                family_admin=EmailTemplateSlug.FAM_06.value,
                buyer=EmailTemplateSlug.PUR_03.value,
                director=(
                    EmailTemplateSlug.FD_06.value
                    if is_funeral_home_destination(order)
                    else None
                ),
            )
        elif status == OrderStatus.COMPLETED.value:
            mapping.update(
                family_admin=EmailTemplateSlug.FAM_07.value,
                buyer=EmailTemplateSlug.PUR_04.value,
            )
        elif status in {OrderStatus.CANCELED.value, OrderStatus.REFUNDED.value}:
            mapping.update(
                family_admin=EmailTemplateSlug.FAM_08.value,
                buyer=EmailTemplateSlug.PUR_06.value,
                vendor=EmailTemplateSlug.VEN_05.value,
                super_admin=EmailTemplateSlug.ADM_07.value,
            )
        elif status in {OrderStatus.FAILED.value, OrderStatus.PROCESSING.value}:
            mapping.update(
                family_admin=EmailTemplateSlug.FAM_08.value,
                buyer=EmailTemplateSlug.PUR_05.value
                if status == OrderStatus.FAILED.value
                else EmailTemplateSlug.PUR_03.value,
                super_admin=EmailTemplateSlug.ADM_06.value,
            )
        else:
            mapping.update(
                family_admin=EmailTemplateSlug.FAM_08.value,
                buyer=EmailTemplateSlug.PUR_03.value,
            )
        return mapping

    async def notify_order_status_changed(
        self,
        order: Order,
        sender: User,
        note: Optional[str] = None,
    ) -> list[StatusEmailDelivery]:
        """Email stakeholders using the Beyond Flowers status templates."""
        deliveries: list[StatusEmailDelivery] = []
        context = beyond_flowers_order_context(order)
        note_text = (note or "").strip()
        context["purchaser_safe_next_steps"] = note_text or context.get("purchaser_safe_next_steps")
        context["recipient_next_steps"] = note_text or "We will share the next confirmed step."
        context["recipient_safe_issue_summary"] = note_text or f"Order status is now {order.status}."
        context["purchaser_safe_issue_summary"] = note_text or f"Order status is now {order.status}."
        context["confirmed_fulfillment_status"] = (order.status or "updated").lower()
        context["confirmed_delivery_or_pickup_status"] = (
            "ready for pickup"
            if is_funeral_home_destination(order)
            else "delivered"
        )
        context["confirmed_cancellation_or_refund_status"] = (
            "refunded" if order.status == OrderStatus.REFUNDED.value else "cancelled"
        )
        context["refund_amount_currency"] = (
            context["total_paid_currency"]
            if order.status == OrderStatus.REFUNDED.value
            else "not applicable"
        )
        context["authorized_change_summary"] = note_text or f"Status changed to {order.status}."
        context["vendor_next_steps"] = "Review the order before proceeding."
        context["exception_type"] = order.status or "exception"
        context["exception_status"] = "open"
        context["admin_next_steps"] = note_text or "Review the order in the admin panel."
        context["refund_status_and_amount"] = (
            f"{order.status} {context['total_paid_currency']}"
        )
        slugs = self._status_slugs(order)

        vendor_groups = group_order_products_by_vendor(order)
        if slugs["vendor"]:
            for vendor, vendor_products in vendor_groups.values():
                vendor_context = dict(context)
                vendor_context["vendor_name"] = vendor.name or ""
                vendor_context["gift_name"] = ", ".join(
                    item.product_name for item in vendor_products if item.product_name
                ) or context["gift_name"]
                for user in active_vendor_users(vendor):
                    vendor_context["vendor_contact_first_name"] = first_name(user)
                    await self._record_status_email(
                        deliveries,
                        "vendor",
                        slugs["vendor"],
                        user.email,
                        vendor_context,
                    )

        if slugs["family_admin"] and order.family_admin and order.family_admin.email:
            await self._record_status_email(
                deliveries,
                "family_admin",
                slugs["family_admin"],
                order.family_admin.email,
                context,
            )

        if slugs["buyer"] and order.visitor and order.visitor.email:
            await self._record_status_email(
                deliveries,
                "buyer",
                slugs["buyer"],
                order.visitor.email,
                context,
            )

        director = order.gift_collection.director if order.gift_collection else None
        funeral_home = (
            (order.gift_collection.funeral_home if order.gift_collection else None)
            or order.funeral_home
        )
        director_email = None
        if slugs["director"] == EmailTemplateSlug.FD_06.value:
            director_email = (
                (funeral_home.email if funeral_home and funeral_home.email else None)
                or (director.email if director else None)
            )
        elif director and director.email:
            director_email = director.email if slugs["director"] else None
        if slugs["director"] and director_email:
            await self._record_status_email(
                deliveries,
                "director",
                slugs["director"],
                director_email,
                context,
            )

        if slugs["super_admin"]:
            for email in await self._super_admin_emails():
                await self._record_status_email(
                    deliveries,
                    "super_admin",
                    slugs["super_admin"],
                    email,
                    context,
                )

        return deliveries

    async def notify_collection_created(
        self,
        collection: GiftCollection,
        password: Optional[str] = None,
    ) -> None:
        """Send collection-created emails to family, director, and admins."""
        context = beyond_flowers_collection_context(collection, password=password)

        if collection.family_admin and collection.family_admin.email:
            await self.send_templated_email(
                EmailTemplateSlug.FAM_01.value,
                collection.family_admin.email,
                context,
                related_record_id=str(collection.id),
                stakeholder_type="families",
            )

        if collection.director and collection.director.email:
            await self.send_templated_email(
                EmailTemplateSlug.FD_03.value,
                collection.director.email,
                context,
                related_record_id=str(collection.id),
                stakeholder_type="funeral_directors",
            )

        await self._send_to_admins(
            EmailTemplateSlug.ADM_03.value, context, str(collection.id)
        )

    async def notify_collection_personalized(self, collection: GiftCollection) -> None:
        """Notify the responsible director when a family personalizes a collection."""
        context = beyond_flowers_collection_context(collection)
        if collection.director and collection.director.email:
            await self.send_templated_email(
                EmailTemplateSlug.FD_04.value,
                collection.director.email,
                context,
                related_record_id=str(collection.id),
                stakeholder_type="funeral_directors",
            )

    async def send_family_admin_credentials_email(
        self,
        family_admin: User,
        password: str,
        collection: Optional[GiftCollection] = None,
    ) -> bool:
        """Send FAM-01 credentials when a family account is created."""
        if collection:
            context = beyond_flowers_collection_context(collection, password=password)
        else:
            context = {
                "family_first_name": first_name(family_admin),
                "family_full_name": user_name(family_admin),
                "deceased_name": "your loved one",
                "funeral_home_name": (
                    family_admin.funeral_home.name
                    if getattr(family_admin, "funeral_home", None)
                    else "your funeral home"
                ),
                "family_collection_link": SIGN_IN_URL,
                "account_email": family_admin.email,
                "account_password": password,
            }
        return await self.send_templated_email(
            EmailTemplateSlug.FAM_01.value,
            family_admin.email,
            context,
            related_record_id=str(family_admin.id),
            stakeholder_type="families",
        )

    async def send_password_reset_email(
        self,
        to_email: str,
        user_name_value: str,
        reset_url: str,
        *,
        role: Optional[str] = None,
        account_email: Optional[str] = None,
        first_name_value: Optional[str] = None,
    ) -> bool:
        """Send a role-specific password-reset email."""
        slug = EmailTemplateSlug.FD_09.value
        if role == UserRole.FAMILY_ADMIN.value:
            slug = EmailTemplateSlug.FAM_09.value
        elif role == UserRole.VENDOR.value:
            slug = EmailTemplateSlug.VEN_08.value
        context = {
            "director_first_name": first_name_value or user_name_value or "there",
            "family_first_name": first_name_value or user_name_value or "there",
            "vendor_contact_first_name": first_name_value or user_name_value or "there",
            "account_email": account_email or to_email,
            "reset_link": reset_url,
            "link_expiry": f"in {PASSWORD_RESET_TOKEN_EXPIRE_HOURS} hour"
            + ("" if PASSWORD_RESET_TOKEN_EXPIRE_HOURS == 1 else "s"),
        }
        return await self.send_templated_email(
            slug,
            to_email,
            context,
            related_record_id=to_email,
            stakeholder_type=role or "account",
        )

    async def send_gift_collection_published_email(
        self,
        gift_collection: GiftCollection,
        director: Optional[User] = None,
    ) -> bool:
        """Notify the director and family when a collection is published."""
        context = beyond_flowers_collection_context(gift_collection)
        sent = False
        director = director or gift_collection.director
        if director and director.email:
            sent = await self.send_templated_email(
                EmailTemplateSlug.FD_04.value,
                director.email,
                context,
                related_record_id=str(gift_collection.id),
                stakeholder_type="funeral_directors",
            )
        if gift_collection.family_admin and gift_collection.family_admin.email:
            await self.send_templated_email(
                EmailTemplateSlug.FAM_02.value,
                gift_collection.family_admin.email,
                context,
                related_record_id=str(gift_collection.id),
                stakeholder_type="families",
            )
        return sent

    async def notify_funeral_home_created(
        self,
        funeral_home,
        *,
        manager_name: str,
        account_email: str,
        password: Optional[str],
    ) -> None:
        context = {
            "funeral_home_name": funeral_home.name or "",
            "funeral_home_manager": manager_name or funeral_home.name or "Funeral Home Manager",
            "account_email": account_email,
            "account_password": password or "",
            "director_full_name": manager_name,
            "registration_status": "active" if funeral_home.is_active else "inactive",
            "admin_funeral_home_link": f"{settings.frontend_url}/funeral-homes",
        }
        if account_email:
            await self.send_templated_email(
                EmailTemplateSlug.FD_01.value,
                account_email,
                context,
                related_record_id=str(funeral_home.id),
                stakeholder_type="funeral_directors",
            )
        await self._send_to_admins(
            EmailTemplateSlug.ADM_01.value, context, str(funeral_home.id)
        )

    async def notify_director_created(
        self,
        director: User,
        password: str,
    ) -> None:
        context = {
            "director_first_name": first_name(director),
            "director_account_email": director.email,
            "director_account_password": password,
            "account_email": director.email,
        }
        await self.send_templated_email(
            EmailTemplateSlug.FD_02.value,
            director.email,
            context,
            related_record_id=str(director.id),
            stakeholder_type="funeral_directors",
        )

    async def notify_vendor_created(
        self,
        vendor: Vendor,
        *,
        contact_first_name: str,
        contact_name: str,
        contact_email: str,
        password: str,
    ) -> None:
        context = {
            "vendor_name": vendor.name or "",
            "vendor_contact_first_name": contact_first_name or "there",
            "vendor_contact_name": contact_name,
            "vendor_contact_email": contact_email,
            "account_email": contact_email,
            "account_password": password,
            "admin_vendor_link": f"{settings.frontend_url}/vendors",
        }
        if contact_email:
            await self.send_templated_email(
                EmailTemplateSlug.VEN_01.value,
                contact_email,
                context,
                related_record_id=str(vendor.id),
                stakeholder_type="vendors",
            )
        await self._send_to_admins(EmailTemplateSlug.ADM_02.value, context, str(vendor.id))

    async def notify_vendor_user_created(self, user: User, password: str) -> None:
        context = {
            "vendor_contact_first_name": first_name(user),
            "account_email": user.email,
            "account_password": password,
        }
        await self.send_templated_email(
            EmailTemplateSlug.VEN_02.value,
            user.email,
            context,
            related_record_id=str(user.id),
            stakeholder_type="vendors",
        )

    async def notify_payment_failed(self, order: Order) -> None:
        context = beyond_flowers_order_context(order)
        if order.visitor and order.visitor.email:
            await self.send_templated_email(
                EmailTemplateSlug.PUR_07.value,
                order.visitor.email,
                context,
                related_record_id=str(order.id),
                stakeholder_type="purchasers",
            )
        context["exception_type"] = "payment"
        context["exception_status"] = "failed"
        context["admin_next_steps"] = "Confirm whether the purchaser should retry checkout."
        await self._send_to_admins(EmailTemplateSlug.ADM_06.value, context, str(order.id))

    async def notify_delivery_failure(
        self,
        *,
        message_id: str,
        stakeholder_type: str,
        related_record_id: str,
        reason: str,
    ) -> None:
        if not self.db:
            return
        context = {
            "message_id": message_id,
            "stakeholder_type": stakeholder_type,
            "related_record_id": related_record_id or "unknown",
            "sanitized_failure_reason": reason,
            "admin_delivery_log_link": f"{settings.frontend_url}/email-templates",
        }
        for email in await self._super_admin_emails():
            # Avoid recursive failure handling.
            template_service = EmailTemplateService(self.db)
            template = await template_service.get_by_slug(EmailTemplateSlug.ADM_08.value)
            default = DEFAULT_EMAIL_TEMPLATES_BY_SLUG.get(EmailTemplateSlug.ADM_08.value)
            source = template or default
            if not source:
                return
            is_active = template.is_active if template else default.get("is_active", True)
            approval = (
                template.approval_status
                if template
                else default.get("approval_status", "pending")
            )
            if not is_active or approval == "rejected":
                return
            subject = template.subject if template else default["subject"]
            body = template.body if template else default["body"]
            rendered_subject, html_content = template_service.render(subject, body, context)
            await self.send_email(email, rendered_subject, html_content)


async def send_collection_created_notifications(
    collection_id: UUID,
    password: Optional[str] = None,
) -> None:
    """Background task: reload the collection and send created emails."""
    from app.services.gift_collection_service import GiftCollectionService

    async with AsyncSessionLocal() as db:
        try:
            collection_service = GiftCollectionService(db)
            collection = await collection_service.get_by_id(collection_id)
            if not collection:
                logger.error(
                    "Could not load gift collection %s for created emails",
                    collection_id,
                )
                return
            email_service = EmailService(db)
            await email_service.notify_collection_created(collection, password=password)
        except Exception:
            logger.exception(
                "Error sending collection-created emails for %s", collection_id
            )


async def send_collection_personalized_notifications(collection_id: UUID) -> None:
    """Background task: reload the collection and send personalized emails."""
    from app.services.gift_collection_service import GiftCollectionService

    async with AsyncSessionLocal() as db:
        try:
            collection_service = GiftCollectionService(db)
            collection = await collection_service.get_by_id(collection_id)
            if not collection:
                logger.error(
                    "Could not load gift collection %s for personalized emails",
                    collection_id,
                )
                return
            await EmailService(db).notify_collection_personalized(collection)
        except Exception:
            logger.exception(
                "Error sending collection-personalized emails for %s", collection_id
            )


async def send_collection_published_notifications(collection_id: UUID) -> None:
    """Background task: reload the collection and send published emails."""
    from app.services.gift_collection_service import GiftCollectionService

    async with AsyncSessionLocal() as db:
        try:
            collection_service = GiftCollectionService(db)
            collection = await collection_service.get_by_id(collection_id)
            if not collection:
                logger.error(
                    "Could not load gift collection %s for published emails",
                    collection_id,
                )
                return
            await EmailService(db).send_gift_collection_published_email(
                collection,
                collection.director,
            )
        except Exception:
            logger.exception(
                "Error sending collection-published emails for %s", collection_id
            )


async def run_with_email_service(callback) -> None:
    """Open a fresh session and run an EmailService callback."""
    async with AsyncSessionLocal() as db:
        try:
            await callback(EmailService(db))
        except Exception:
            logger.exception("Background email task failed")
