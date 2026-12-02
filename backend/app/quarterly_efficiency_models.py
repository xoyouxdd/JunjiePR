from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.connection import Base


EFFICIENCY_SOURCE = "quarterly_efficiency"
EFFICIENCY_TYPE = "QUARTERLY_EFFICIENCY"


class QuarterlyEfficiencyMonth(Base):
    __tablename__ = "quarterly_efficiency_months"

    quarter: Mapped[str] = mapped_column(String(7), primary_key=True)
    entry: Mapped[str] = mapped_column(String(16), primary_key=True)
    month: Mapped[str] = mapped_column(String(7))


class QuarterlyEfficiencyBatch(Base):
    __tablename__ = "quarterly_efficiency_batches"
    __table_args__ = (UniqueConstraint("quarter", "entry", "revision"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quarter: Mapped[str] = mapped_column(String(7))
    entry: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(Integer)
    confirmation: Mapped[str] = mapped_column(String(64), unique=True)
    operator_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    operator_name: Mapped[str] = mapped_column(String(100))
    records_json: Mapped[str] = mapped_column(Text)
    adjustment_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class QuarterlyEfficiencyFile(Base):
    __tablename__ = "quarterly_efficiency_files"

    quarter: Mapped[str] = mapped_column(String(7), primary_key=True)
    entry: Mapped[str] = mapped_column(String(16), primary_key=True)
    slot: Mapped[str] = mapped_column(String(16), primary_key=True)
    token: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(240))
    rows_json: Mapped[str] = mapped_column(Text)
    decisions_json: Mapped[str] = mapped_column(Text, default="{}")
    uploader_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    uploader_name: Mapped[str] = mapped_column(String(100))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime)
    reviewer_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    posted_batch_id: Mapped[int | None] = mapped_column(ForeignKey("quarterly_efficiency_batches.id"), nullable=True)
