from datetime import date, datetime, time
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import NotFoundException, PermissionDenied, ValidationError
from app.dependencies.auth import get_current_user, require_role, require_super_admin
from app.models.order import Order, OrderProduct, OrderStatus
from app.models.user import User, UserRole
from app.schemas.common import (
    FuneralHomeRef,
    GiftCollectionRef,
    PaginatedResponse,
    PaginationParams,
    UserRef,
)
from app.schemas.order import (
    OrderListItemResponse,
    OrderProductResponse,
    OrderResponse,
    OrderStatusEmailRecipient,
    OrderStatusEmailRequest,
    OrderStatusEmailResponse,
    OrderStatusHistoryResponse,
    OrderStatusUpdate,
    OrderUpdate,
)
from app.schemas.vendor import VendorDashboardStats
from app.services.director_scope import (
    director_can_read_order,
    director_data_scope,
    is_main_director,
)
from app.services.email_service import EmailService, order_ready_for_status_email
from app.services.order_service import OrderService
from app.services.payment_service import reconcile_order_status

router = APIRouter()

# Statuses a vendor or main director may move an order to, and the statuses an
# order must currently have for them to change it (i.e. it has been paid).
FULFILLMENT_ALLOWED_STATUSES = {
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPING,
    OrderStatus.COMPLETED,
    OrderStatus.CANCELED,
}
FULFILLMENT_EDITABLE_CURRENT_STATUSES = {
    OrderStatus.PAID,
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPING,
    OrderStatus.COMPLETED,
}
# Backwards-compatible aliases used by older tests/imports.
VENDOR_ALLOWED_STATUSES = FULFILLMENT_ALLOWED_STATUSES
VENDOR_EDITABLE_CURRENT_STATUSES = FULFILLMENT_EDITABLE_CURRENT_STATUSES


def _belongs_to_vendor(order_product: OrderProduct, vendor_id: Optional[UUID]) -> bool:
    """True when this line's gift is currently associated with the vendor."""
    if vendor_id is None or order_product.product is None:
        return False
    return any(
        association.vendor_id == vendor_id
        for association in order_product.product.vendor_associations
    )


def _order_product_response(
    order_product: OrderProduct,
    *,
    include_base_price: bool = False,
) -> OrderProductResponse:
    return OrderProductResponse(
        product_id=order_product.product_id,
        product_name=order_product.product_name,
        product_price=order_product.product_price,
        base_price=order_product.base_price if include_base_price else None,
        quantity=order_product.quantity,
    )


def _order_products(
    order: Order,
    vendor_id: Optional[UUID] = None,
) -> list[OrderProductResponse]:
    return [
        _order_product_response(
            op,
            include_base_price=_belongs_to_vendor(op, vendor_id),
        )
        for op in order.products
    ]


def _include_list_director(current_user: User) -> bool:
    """Regular directors only see their own orders, so director details stay hidden."""
    return current_user.role != UserRole.DIRECTOR.value or is_main_director(current_user)


_RECONCILE_REFRESH_FIELDS = ["status", "paid_at", "status_history"]


async def _sync_orders_with_stripe(db: AsyncSession, orders: list[Order]) -> bool:
    """Ask Stripe about unconfirmed orders so a lost webhook cannot leave them pending.

    Returns True if any order's status changed. Never raises: reconcile logs
    Stripe errors so list/detail reads keep working.
    """
    changed = False
    for order in orders:
        if await reconcile_order_status(order):
            await db.refresh(order, _RECONCILE_REFRESH_FIELDS)
            changed = True
    return changed


def _status_history_entries(order: Order) -> list[OrderStatusHistoryResponse]:
    """Serialize timeline rows, dropping consecutive duplicate statuses."""
    entries: list[OrderStatusHistoryResponse] = []
    previous_status = None
    for item in getattr(order, "status_history", []) or []:
        if item.status == previous_status:
            continue
        changed_by = getattr(item, "changed_by", None)
        entries.append(
            OrderStatusHistoryResponse(
                id=item.id,
                status=item.status,
                changed_at=item.changed_at,
                changed_by=UserRef.model_validate(changed_by) if changed_by else None,
            )
        )
        previous_status = item.status
    return entries


def _build_response(order: Order, vendor_id: Optional[UUID] = None) -> OrderResponse:
    """Serialize an order with its gifts and enriched context blocks."""
    return OrderResponse(
        id=order.id,
        tracking_code=order.tracking_code,
        visitor_id=order.visitor_id,
        gift_collection_id=order.gift_collection_id,
        family_admin_id=order.family_admin_id,
        funeral_home_id=order.funeral_home_id,
        status=order.status,
        total_amount=order.total_amount,
        currency=order.currency,
        created_at=order.created_at,
        paid_at=order.paid_at,
        delivery_address=order.delivery_address or None,
        products=_order_products(order, vendor_id),
        status_history=_status_history_entries(order),
        visitor=UserRef.model_validate(order.visitor) if order.visitor else None,
        family_admin=(
            UserRef.model_validate(order.family_admin) if order.family_admin else None
        ),
        funeral_home=(
            FuneralHomeRef.model_validate(order.funeral_home) if order.funeral_home else None
        ),
        gift_collection=(
            GiftCollectionRef.model_validate(order.gift_collection)
            if order.gift_collection
            else None
        ),
    )


async def _attach_vendor_context(
    order_service: OrderService,
    response: OrderResponse,
    vendor_id: UUID,
) -> OrderResponse:
    vendor_products, vendor_amount = await order_service.get_order_vendor_products(
        response.id, vendor_id
    )
    response.vendor_products = [
        _order_product_response(op, include_base_price=True)
        for op in vendor_products
    ]
    response.vendor_sales_amount = vendor_amount
    return response


@router.get("/vendor/dashboard", response_model=VendorDashboardStats)
async def get_vendor_dashboard(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get vendor dashboard stats: gift count, total sales, order count.
    VENDOR role only.
    """
    if current_user.role != UserRole.VENDOR.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This endpoint is for vendor users only"
        )
    if not current_user.vendor_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Vendor user must be linked to a vendor entity"
        )
    
    order_service = OrderService(db)
    product_count, total_sales = await order_service.get_vendor_order_stats(
        current_user.vendor_id
    )
    orders = await order_service.get_vendor_orders(current_user.vendor_id)
    order_count = len(orders)
    
    return VendorDashboardStats(
        product_count=product_count,
        total_sales_amount=total_sales,
        order_count=order_count
    )


@router.get("", response_model=PaginatedResponse[OrderListItemResponse])
async def list_orders(
    order_status: Optional[OrderStatus] = Query(
        None, alias="status", description="Filter by order status"
    ),
    funeral_home_id: Optional[UUID] = Query(
        None, description="Filter by funeral home (SUPER_ADMIN)"
    ),
    family_admin_id: Optional[UUID] = Query(None, description="Filter by family admin"),
    director_id: Optional[UUID] = Query(None, description="Filter by director (SUPER_ADMIN)"),
    gift_collection_id: Optional[UUID] = Query(None, description="Filter by gift collection"),
    date_from: Optional[datetime | date] = Query(
        None, description="Orders created at or after (date or datetime)"
    ),
    date_to: Optional[datetime] = Query(None, description="Orders created at or before"),
    search: Optional[str] = Query(
        None, description="Search Stripe session id, collection title and slug"
    ),
    pagination: PaginationParams = Depends(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    List orders, scoped by role.

    Each item includes the gift collection's assigned director, if any,
    except for regular (non-main) directors, who do not receive director details.
    
    - SUPER_ADMIN: all orders, filterable by funeral home, family admin and director
    - DIRECTOR: main directors see their funeral home's orders; other directors
      see only orders on collections assigned to them
    - FAMILY_ADMIN: only orders on their own collections
    - VISITOR: only their own orders
    - VENDOR: only orders containing their gifts, enriched with vendor totals.
      Each of the vendor's gifts includes base_price next to product_price.
    """
    order_service = OrderService(db)

    scoped: dict = {
        "funeral_home_id": None,
        "family_admin_id": family_admin_id,
        "director_id": None,
        "visitor_id": None,
        "vendor_id": None,
    }

    if current_user.role == UserRole.SUPER_ADMIN.value:
        scoped["funeral_home_id"] = funeral_home_id
        scoped["director_id"] = director_id
    elif current_user.role == UserRole.DIRECTOR.value:
        scope = director_data_scope(current_user)
        scoped["funeral_home_id"] = scope.funeral_home_id
        scoped["director_id"] = scope.director_id
    elif current_user.role == UserRole.FAMILY_ADMIN.value:
        scoped["family_admin_id"] = current_user.id
    elif current_user.role == UserRole.VISITOR.value:
        scoped["visitor_id"] = current_user.id
    elif current_user.role == UserRole.VENDOR.value:
        if not current_user.vendor_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Vendor user must be linked to a vendor entity"
            )
        scoped["vendor_id"] = current_user.vendor_id
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view orders"
        )

    list_kwargs = dict(
        funeral_home_id=scoped["funeral_home_id"],
        family_admin_id=scoped["family_admin_id"],
        director_id=scoped["director_id"],
        gift_collection_id=gift_collection_id,
        visitor_id=scoped["visitor_id"],
        vendor_id=scoped["vendor_id"],
        status=order_status,
        date_from=(
            datetime.combine(date_from, time.min)
            if isinstance(date_from, date) and not isinstance(date_from, datetime)
            else date_from
        ),
        date_to=date_to,
        search=search,
        offset=pagination.offset,
        limit=pagination.limit,
    )
    orders, total = await order_service.list_orders(**list_kwargs)

    # Same self-heal as order detail: listing used to keep showing Pending /
    # Action Required after payment until the user opened the order.
    # When a status filter is set, re-query so reconciled orders leave that
    # filter (e.g. Action Required = PENDING) and the page can fill back up.
    changed = await _sync_orders_with_stripe(db, orders)
    attempts = 0
    while changed and order_status is not None and attempts < 3:
        orders, total = await order_service.list_orders(**list_kwargs)
        changed = await _sync_orders_with_stripe(db, orders)
        attempts += 1

    vendor_id = (
        current_user.vendor_id
        if current_user.role == UserRole.VENDOR.value and current_user.vendor_id
        else None
    )
    include_director = _include_list_director(current_user)
    items = []
    for order in orders:
        director = order.gift_collection.director if order.gift_collection else None
        response = OrderListItemResponse.model_validate(_build_response(order, vendor_id))
        if include_director and director is not None:
            response.director = UserRef.model_validate(director)
        if vendor_id is not None:
            await _attach_vendor_context(order_service, response, vendor_id)
        items.append(response)

    return PaginatedResponse.build(
        items=items,
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get("/{order_id}", response_model=OrderResponse)
async def get_order(
    order_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get order by ID.
    
    - SUPER_ADMIN: any order
    - DIRECTOR: orders on collections in their funeral home
    - FAMILY_ADMIN: orders on their own collections
    - VISITOR: their own orders
    - VENDOR: orders containing their gifts. Their gifts include base_price
      next to product_price.
    """
    order_service = OrderService(db)
    order = await order_service.get_by_id(order_id, load_products=True)
    
    if not order:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found"
        )
    
    if current_user.role == UserRole.SUPER_ADMIN.value:
        pass
    elif current_user.role == UserRole.DIRECTOR.value:
        if not director_can_read_order(current_user, order):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only view orders you oversee"
            )
    elif current_user.role == UserRole.FAMILY_ADMIN.value:
        if order.family_admin_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only view orders for your own gift collections"
            )
    elif current_user.role == UserRole.VISITOR.value:
        if order.visitor_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only view your own orders"
            )
    elif current_user.role == UserRole.VENDOR.value:
        if not current_user.vendor_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Vendor user must be linked to a vendor entity"
            )
        vendor_products, _ = await order_service.get_order_vendor_products(
            order.id, current_user.vendor_id
        )
        if not vendor_products:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found or does not contain your vendor's gifts"
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view this order"
        )
    
    # Self-heal orders whose Stripe webhook was lost or failed: ask Stripe for
    # the real session state and apply it before answering.
    await _sync_orders_with_stripe(db, [order])

    vendor_id = (
        current_user.vendor_id
        if current_user.role == UserRole.VENDOR.value and current_user.vendor_id
        else None
    )
    response = _build_response(order, vendor_id)

    if vendor_id is not None:
        response = await _attach_vendor_context(
            order_service, response, vendor_id
        )
    
    return response


@router.post("/{order_id}/status-email", response_model=OrderStatusEmailResponse)
async def send_order_status_email(
    order_id: UUID,
    payload: OrderStatusEmailRequest = Body(default_factory=OrderStatusEmailRequest),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(
        require_role(UserRole.SUPER_ADMIN, UserRole.DIRECTOR, UserRole.VENDOR)
    ),
):
    """
    Email the current status of a paid order.

    SUPER_ADMIN, DIRECTOR, and VENDOR may send this manually. The order must
    already be paid (PAID, REFUNDED, or FAILED after a successful payment).
    Recipients are the buyer, family admin, collection director, vendor users,
    and super admins.
    """
    order_service = OrderService(db)
    order = await order_service.get_by_id(order_id, load_products=True)

    if not order:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )

    if current_user.role == UserRole.DIRECTOR.value:
        if not director_can_read_order(current_user, order):
            raise PermissionDenied(
                "You can only send status emails for orders you oversee"
            )
    elif current_user.role == UserRole.VENDOR.value:
        if not current_user.vendor_id:
            raise PermissionDenied("Vendor user must be linked to a vendor entity")
        vendor_products, _amount = await order_service.get_order_vendor_products(
            order.id, current_user.vendor_id
        )
        if not vendor_products:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found or does not contain your vendor's gifts",
            )

    if not order_ready_for_status_email(order):
        raise ValidationError(
            "Status emails can only be sent after an order has been paid"
        )

    email_service = EmailService(db)
    deliveries = await email_service.notify_order_status_changed(
        order,
        current_user,
        note=payload.note,
    )
    return OrderStatusEmailResponse(
        order_id=order.id,
        tracking_code=order.tracking_code,
        status=order.status,
        sent_count=sum(1 for item in deliveries if item.sent),
        recipients=[
            OrderStatusEmailRecipient(
                audience=item.audience,
                email=item.email,
                sent=item.sent,
            )
            for item in deliveries
        ],
    )


@router.patch("/{order_id}/status", response_model=OrderResponse)
async def change_order_status(
    order_id: UUID,
    order_data: OrderStatusUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(
        require_role(UserRole.SUPER_ADMIN, UserRole.VENDOR, UserRole.DIRECTOR)
    ),
):
    """
    Change an order's status and append a timestamped history entry.

    - SUPER_ADMIN: may set any order status.
    - VENDOR: may move paid orders containing their gifts through fulfillment
      statuses.
    - Main DIRECTOR: may move paid orders in their funeral home through the
      same fulfillment statuses (covers funeral-home-wide gifts with no vendor).
    """
    order_service = OrderService(db)

    if current_user.role == UserRole.VENDOR.value:
        if not current_user.vendor_id:
            raise PermissionDenied("Vendor user must be linked to a vendor entity")
        if order_data.status not in FULFILLMENT_ALLOWED_STATUSES:
            allowed = ", ".join(sorted(s.value for s in FULFILLMENT_ALLOWED_STATUSES))
            raise PermissionDenied(f"Vendors can only set the status to: {allowed}")

        existing = await order_service.get_by_id(order_id)
        if not existing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found",
            )
        vendor_products, _amount = await order_service.get_order_vendor_products(
            existing.id, current_user.vendor_id
        )
        if not vendor_products:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found or does not contain your vendor's gifts",
            )
        if existing.status not in {
            item.value for item in FULFILLMENT_EDITABLE_CURRENT_STATUSES
        }:
            raise ValidationError(
                "Only paid orders can be moved through fulfillment statuses"
            )
    elif current_user.role == UserRole.DIRECTOR.value:
        if not is_main_director(current_user):
            raise PermissionDenied(
                "Only the main director can change order status"
            )
        if order_data.status not in FULFILLMENT_ALLOWED_STATUSES:
            allowed = ", ".join(sorted(s.value for s in FULFILLMENT_ALLOWED_STATUSES))
            raise PermissionDenied(
                f"Directors can only set the status to: {allowed}"
            )

        existing = await order_service.get_by_id(order_id)
        if not existing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Order not found",
            )
        if not director_can_read_order(current_user, existing):
            raise PermissionDenied(
                "You can only change status for orders in your funeral home"
            )
        if existing.status not in {
            item.value for item in FULFILLMENT_EDITABLE_CURRENT_STATUSES
        }:
            raise ValidationError(
                "Only paid orders can be moved through fulfillment statuses"
            )

    try:
        order = await order_service.change_status(
            order_id,
            order_data.status,
            changed_by_id=current_user.id,
        )
        await db.commit()

        order = await order_service.get_by_id(order.id, load_products=True)
        vendor_id = (
            current_user.vendor_id
            if current_user.role == UserRole.VENDOR.value
            else None
        )
        response = _build_response(order, vendor_id)
        if vendor_id is not None:
            response = await _attach_vendor_context(
                order_service, response, vendor_id
            )
        return response
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        )


@router.put("/{order_id}", response_model=OrderResponse)
async def update_order(
    order_id: UUID,
    order_data: OrderUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin),
):
    """
    Update non-status order fields (SUPER_ADMIN only).

    Use PATCH /api/orders/{order_id}/status for every status change.
    """
    order_service = OrderService(db)

    try:
        order = await order_service.update(
            order_id=order_id,
            total_amount=order_data.total_amount,
            paid_at=order_data.paid_at,
        )

        await db.commit()

        order = await order_service.get_by_id(order.id, load_products=True)
        return _build_response(order)
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        )


@router.delete("/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_order(
    order_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_super_admin)
):
    """
    Delete order (SUPER_ADMIN only).
    
    WARNING: This is a hard delete and will cascade to order gifts.
    """
    order_service = OrderService(db)
    
    try:
        await order_service.delete(order_id)
        await db.commit()
    except NotFoundException as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e)
        )
