from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class RequestAdminEdit(Base):
    """One change an IT admin made to someone's travel request or claim ("edit_requests"
    permission, admin_edit_service). The request keeps its status and approval route: this row
    says what changed (`changes`: [{"field", "label", "before", "after", "seq", "agent"}], values as
    shown, dates DD/MM/YYYY), why, and the optional proof (an image or PDF) the admin attached.

    Everyone who sees the request sees only that it was edited with permission and which fields
    (`changed_fields`); the reason and the proof are for the audit log (IT admin). A travel agent's
    and the admins' booking links show the changes that matter for booking (`agent`), and a switch
    between company and self booking (`switched_to_self` / `switched_to_company`)."""

    __tablename__ = "request_admin_edits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # TRAVEL_REQUEST or CLAIM; entity_id is travel_requests.id / claim_drafts.id (no FK: one table
    # for both, and the deletion services remove these rows with the request / claim).
    entity_type: Mapped[str] = mapped_column(String(24), nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    actor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    changes: Mapped[list] = mapped_column(JSON, nullable=False)
    switched_to_self: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    switched_to_company: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    proof_storage_path: Mapped[str | None] = mapped_column(String(512))
    proof_filename: Mapped[str | None] = mapped_column(String(255))
    proof_content_type: Mapped[str | None] = mapped_column(String(128))
    proof_size_bytes: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    @property
    def changed_fields(self) -> list[str]:
        """The changed fields' names, in order, each once — what everyone else is shown."""
        seen: list[str] = []
        for change in self.changes or []:
            label = str((change or {}).get("label") or "").strip()
            if label and label not in seen:
                seen.append(label)
        return seen

    @property
    def edited_at(self) -> datetime:
        return self.created_at
