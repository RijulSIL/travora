from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ReferenceCounter(Base):
    """Each person's running count for one kind of number (app/core/references.py):
    kind CLAIM or TRAVEL_REQUEST, owner = the digits of their employee ID, last_number = the last
    one handed out. Keyed by the digits rather than the person so two IDs with the same digits
    (EMP102 and 102) can never print the same number."""

    __tablename__ = "reference_counters"

    kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
