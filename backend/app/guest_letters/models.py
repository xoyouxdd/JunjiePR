from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base

if TYPE_CHECKING:
    from app.v2_models import RecognitionRecord


class GuestLetterManager(Base):
    __tablename__ = "guest_letter_managers"

    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True)
    granted_by_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class GuestLetter(Base):
    __tablename__ = "guest_letters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(Text)
    teams_json: Mapped[str] = mapped_column(Text)
    recognition_date: Mapped[str] = mapped_column(String(10))
    occurred_attraction_id: Mapped[int | None] = mapped_column(ForeignKey("attractions.id"))
    publisher_employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    publisher_name: Mapped[str] = mapped_column(String(100))
    published_at: Mapped[datetime] = mapped_column(DateTime)


class GuestLetterEngagement(Base):
    __tablename__ = "guest_letter_engagements"

    letter_id: Mapped[int] = mapped_column(ForeignKey("guest_letters.id", ondelete="CASCADE"), primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True, index=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    liked_at: Mapped[datetime | None] = mapped_column(DateTime)
    saved_at: Mapped[datetime | None] = mapped_column(DateTime)


class GuestLetterPrize(Base):
    __tablename__ = "guest_letter_prizes"
    __table_args__ = (CheckConstraint("on_hand >= 0", name="ck_guest_prize_on_hand"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    on_hand: Mapped[int] = mapped_column(Integer, default=0)


class GuestLetterStockChange(Base):
    __tablename__ = "guest_letter_stock_changes"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_guest_prize_stock_change_positive"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    prize_id: Mapped[int] = mapped_column(ForeignKey("guest_letter_prizes.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class GuestLetterReward(Base):
    __tablename__ = "guest_letter_rewards"
    __table_args__ = (
        UniqueConstraint("letter_id", "employee_id", name="uq_guest_reward_letter_employee"),
        Index("ix_guest_reward_employee_status", "employee_id", "status"),
        CheckConstraint("status in ('waiting_stock','ready','drawn','issued','cancelled')", name="ck_guest_reward_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    letter_id: Mapped[int] = mapped_column(ForeignKey("guest_letters.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    employee_name: Mapped[str] = mapped_column(String(100))
    employee_no: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    pr_json: Mapped[str] = mapped_column(Text)
    recognition_record_id: Mapped[int | None] = mapped_column(ForeignKey("recognition_records.id"), unique=True)
    prize_id: Mapped[int | None] = mapped_column(ForeignKey("guest_letter_prizes.id"), index=True)
    prize_name: Mapped[str | None] = mapped_column(String(100))
    drawn_at: Mapped[datetime | None] = mapped_column(DateTime)
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    code_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_by_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    cancelled_by_name: Mapped[str | None] = mapped_column(String(100))
    cancel_reason: Mapped[str | None] = mapped_column(Text)

    letter: Mapped[GuestLetter] = relationship()
    receipt: Mapped[GuestLetterReceipt | None] = relationship(back_populates="reward")
    recognition_record: Mapped[RecognitionRecord | None] = relationship()


class GuestLetterReceipt(Base):
    __tablename__ = "guest_letter_receipts"
    __table_args__ = (CheckConstraint("quantity = 1", name="ck_guest_receipt_single_prize"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    receipt_no: Mapped[str] = mapped_column(String(30), unique=True)
    reward_id: Mapped[int] = mapped_column(ForeignKey("guest_letter_rewards.id"), unique=True)
    operator_employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    operator_name: Mapped[str] = mapped_column(String(100))
    employee_name: Mapped[str] = mapped_column(String(100))
    employee_no: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(100))
    prize_name: Mapped[str] = mapped_column(String(100))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    issued_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    reward: Mapped[GuestLetterReward] = relationship(back_populates="receipt")
