import enum
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import String, DateTime, ForeignKey, Numeric, Integer, JSON, Index, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing import Optional, List

from app.core.database import Base


class OrderStatus(str, enum.Enum):
    """Order status enumeration."""
    PENDING = "PENDING"
    PAID = "PAID"
    FAILED = "FAILED"
    REFUNDED = "REFUNDED"
    PROCESSING = "PROCESSING"
    SHIPPING = "SHIPPING"
    CANCELED = "CANCELED"
    COMPLETED = "COMPLETED"


class Order(Base):
    """Order model representing a purchase transaction."""
    
    __tablename__ = "orders"
    
    # Primary key
    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default="gen_random_uuid()"
    )
    tracking_code: Mapped[int] = mapped_column(
        Integer,
        server_default=text("nextval('order_tracking_code_seq'::regclass)"),
        nullable=False,
        unique=True,
    )
    
    # Relationships
    visitor_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    gift_collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("gift_collections.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )
    family_admin_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True  # Denormalized for reporting
    )
    funeral_home_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("funeral_homes.id", ondelete="SET NULL"),
        nullable=True,
        index=True  # Denormalized so orders can be filtered by funeral home
    )
    
    # Stripe information
    stripe_session_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    
    # Order details
    status: Mapped[str] = mapped_column(
        String(50),
        default=OrderStatus.PENDING.value,
        nullable=False,
        index=True
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)

    # Snapshot of the collection's delivery address at checkout time, so later
    # edits to the collection do not change where an existing order is sent.
    delivery_address: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    
    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False
    )
    paid_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        onupdate=datetime.utcnow,
        nullable=True
    )
    
    # Relationships
    visitor: Mapped["User"] = relationship(
        "User",
        foreign_keys=[visitor_id],
        back_populates="orders"
    )
    
    gift_collection: Mapped["GiftCollection"] = relationship(
        "GiftCollection",
        back_populates="orders"
    )
    
    family_admin: Mapped["User"] = relationship(
        "User",
        foreign_keys=[family_admin_id]
    )
    
    funeral_home: Mapped[Optional["FuneralHome"]] = relationship("FuneralHome")
    
    products: Mapped[List["OrderProduct"]] = relationship(
        "OrderProduct",
        back_populates="order",
        cascade="all, delete-orphan"
    )

    commission: Mapped[Optional["OrderCommission"]] = relationship(
        "OrderCommission",
        back_populates="order",
        uselist=False,
        cascade="all, delete-orphan"
    )

    wallet_transactions: Mapped[List["WalletTransaction"]] = relationship(
        "WalletTransaction",
        back_populates="order",
        cascade="all, delete-orphan"
    )

    status_history: Mapped[List["OrderStatusHistory"]] = relationship(
        "OrderStatusHistory",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderStatusHistory.changed_at",
    )
    
    def __repr__(self) -> str:
        return (
            f"<Order(id={self.id}, tracking_code={self.tracking_code}, "
            f"status={self.status}, total={self.total_amount})>"
        )


class OrderStatusHistory(Base):
    """Append-only record of an order status transition."""

    __tablename__ = "order_status_history"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default="gen_random_uuid()",
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    changed_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    order: Mapped["Order"] = relationship("Order", back_populates="status_history")
    changed_by: Mapped[Optional["User"]] = relationship(
        "User",
        foreign_keys=[changed_by_id],
    )


Index("idx_order_status_history_order_id", OrderStatusHistory.order_id)
Index("idx_order_status_history_status", OrderStatusHistory.status)
Index("idx_order_status_history_changed_by_id", OrderStatusHistory.changed_by_id)


class OrderProduct(Base):
    """Order products with snapshot of product details at time of purchase."""
    
    __tablename__ = "order_products"
    
    # Composite primary key
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"),
        primary_key=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"),
        primary_key=True
    )
    
    # Snapshot of product details at time of purchase
    product_name: Mapped[str] = mapped_column(String(255), nullable=False)
    product_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    base_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    
    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        nullable=False
    )
    
    # Relationships
    order: Mapped["Order"] = relationship("Order", back_populates="products")
    product: Mapped["Product"] = relationship("Product", back_populates="order_items")
    
    def __repr__(self) -> str:
        return f"<OrderProduct(order_id={self.order_id}, product={self.product_name}, qty={self.quantity})>"
