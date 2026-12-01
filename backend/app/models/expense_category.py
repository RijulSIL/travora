from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ExpenseCategory(Base):
    __tablename__ = "expense_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_category_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_categories.id"), nullable=True, index=True
    )
    bill_mandatory: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    gst_invoice_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    blacklisted_items: Mapped[list | None] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    policy_version_id: Mapped[int] = mapped_column(ForeignKey("policy_versions.id"), nullable=False)


class CompanyProfile(Base):
    __tablename__ = "company_profile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    gstins: Mapped[list | None] = mapped_column(JSON)
    office_locations: Mapped[list | None] = mapped_column(JSON)
    # The company's departments (see department_service); NULL means the built-in default list.
    departments: Mapped[list | None] = mapped_column(JSON)
    bank_details: Mapped[str | None] = mapped_column(Text)
    # The one address the Travel Desk's "Send to agent" button emails ticketing requests to.
    # Who books what (since 01/12/2026): flight legs go to the flight agent, train legs to the train
    # agent; bus legs are booked on the Travel Desk. (The old single travel_agent_email column is
    # still in the table, unused — see migration c7f1d3b8e2a4.)
    flight_agent_email: Mapped[str | None] = mapped_column(String(255))
    train_agent_email: Mapped[str | None] = mapped_column(String(255))
