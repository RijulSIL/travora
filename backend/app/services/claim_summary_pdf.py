"""The claim summary PDF downloaded from a claim's Review window (Invoices tab), on the company
letterhead Finance supplied (SIMON India logo left, Travora SI logo right, A4):

1. a claim summary page: claim no., who and what it's for (on a travel claim: project or not,
   which project, purpose of travel), the invoices' taxable value, each tax and their total, what
   was claimed / approved (/ paid), and one row per invoice with its taxes;
2. then every bill as it was uploaded, in the same order. (Each invoice used to get its own summary
   page before its bill too; Finance asked for those to go — the row per invoice is enough.)

Generated pages carry a footer with the page number. The uploaded bills are left as they are: a
thin strip is added *below* each bill page (the page is made that much taller, so nothing on the
bill is covered) naming the claim, the invoice and the page. A photo (JPEG, PNG, or an iPhone's
HEIC) goes on a letterhead page of its own. A bill that can't be put in a PDF (a password-protected
or damaged file, a missing file) gets a page saying so, pointing to Travora's own preview.

Amounts are the invoices' line items — stored in INR (a foreign bill's are converted when it's
read) and the same figures the claim's GST summary is built from. render_claim_summary_pdf is
plain data in, bytes out, so it's tested without a database; load_claim_sheet reads the claim."""

from __future__ import annotations

import asyncio
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pillow_heif
from fpdf import FPDF, FontFace
from fpdf.enums import TableBordersLayout, VAlign, XPos, YPos
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.generic import RectangleObject
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.timezone import format_date, format_datetime, now_ist
from app.models.auth import User
from app.models.employee import Employee
from app.models.reimbursement import (
    VEHICLE_AUTO,
    VEHICLE_CAB,
    VEHICLE_FOUR_WHEELER,
    VEHICLE_PUBLIC_TRANSPORT,
    VEHICLE_TWO_WHEELER,
    ClaimDraft,
    ClaimInvoice,
    ClaimStatus,
    Invoice,
    InvoiceField,
    InvoiceLineItem,
    ReimbursementCategory,
)
from app.models.relocation import RelocationRequest
from app.models.travel_request import TravelOptionType, TravelRequestTravelType
from app.services.travel_booking_service import _file_kind
from app.services.travel_request_service import find_travel_option
from app.services.workflow_service import _authoritative_payable_amount

# Lets Pillow open HEIC / HEIF — the photos an iPhone takes — like any JPEG.
pillow_heif.register_heif_opener()

_LETTERHEAD = Path(__file__).resolve().parent.parent / "assets" / "letterhead"
SIMON_LOGO = _LETTERHEAD / "simon_india.png"
TRAVORA_LOGO = _LETTERHEAD / "travora_si.png"

# A4 in mm. The body lines up with the logos' outer edges; the logos sit where the Word format
# has them (SIMON India 25 mm wide, Travora SI 38 mm wide, ~9 mm from the top).
PAGE_W, PAGE_H = 210.0, 297.0
MARGIN = 12.0
BODY_TOP = 30.0
FOOTER_SPACE = 16.0
CONTENT_W = PAGE_W - 2 * MARGIN
PT_PER_MM = 72 / 25.4

INK = (23, 32, 42)
TEXT = (51, 65, 85)
MUTED = (100, 116, 139)
BRAND = (17, 97, 73)
LINE = (217, 222, 231)
SHADE = (244, 246, 249)
BRAND_TINT = (232, 242, 238)

STATUS_LABELS = {
    ClaimStatus.DRAFT: "Draft",
    ClaimStatus.PENDING_EXCEPTION: "Waiting on policy exceptions",
    ClaimStatus.SUBMITTED: "Submitted",
    ClaimStatus.IN_APPROVAL: "In approval",
    ClaimStatus.READY_FOR_PAYMENT: "Ready for payment",
    ClaimStatus.SENT_BACK: "Sent back",
    ClaimStatus.REJECTED: "Rejected",
    ClaimStatus.ON_HOLD: "On hold",
    ClaimStatus.PAID: "Paid",
}
CATEGORY_LABELS = {
    ReimbursementCategory.TRAVEL: "Travel claim",
    ReimbursementCategory.GENERAL: "General reimbursement",
    ReimbursementCategory.RELOCATION: "Relocation claim",
}

# The PDF's built-in Helvetica only has Latin-1 characters: common typographic ones are swapped
# for plain equivalents, anything else becomes "?" rather than failing the whole download.
_PLAIN = str.maketrans(
    {
        "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"',
        "\u201d": '"', "\u2026": "...", "\u2022": "-", "\u2192": "to", "\u20b9": "INR ", "\u00a0": " ",
        "\u200b": "", "\t": " ", "\r": " ",
    }
)


def _t(value) -> str:
    text = "" if value is None else str(value)
    return text.translate(_PLAIN).encode("latin-1", "replace").decode("latin-1")


def inr(value) -> str:
    """12,34,567.89 — Indian digit grouping, as amounts read everywhere else in Travora."""
    amount = Decimal(str(value or 0)).quantize(Decimal("0.01"))
    whole, fraction = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head = ",".join(re.findall(r"\d{1,2}", whole[:-3][::-1]))[::-1]
        whole = f"{head},{whole[-3:]}"
    return f"{'-' if amount < 0 else ''}{whole}.{fraction}"


def _day(value: str | None) -> str:
    """An invoice date as stored ('YYYY-MM-DD') as DD/MM/YYYY; anything else as it was read."""
    if not value:
        return ""
    try:
        return format_date(date.fromisoformat(value.strip()[:10]))
    except ValueError:
        return value


# --------------------------------------------------------------------------------- the data


@dataclass
class BillLine:
    """One line item's amounts (INR) — what an invoice's taxes and total are summed from."""

    taxable_value: Decimal = Decimal("0")
    cgst: Decimal = Decimal("0")
    sgst: Decimal = Decimal("0")
    igst: Decimal = Decimal("0")
    other_tax: Decimal = Decimal("0")
    total: Decimal = Decimal("0")


@dataclass
class Bill:
    """One invoice on the claim: what was read off it (vendor, number, date — the extracted
    fields), its line items' amounts, and the file as uploaded."""

    filename: str
    content: bytes | None
    fields: dict[str, str] = field(default_factory=dict)
    lines: list[BillLine] = field(default_factory=list)
    # The employee's note on the bill, written on review.
    remarks: str = ""

    def sum(self, head: str) -> Decimal:
        return sum((Decimal(str(getattr(line, head) or 0)) for line in self.lines), Decimal("0"))

    @property
    def vendor(self) -> str:
        return self.fields.get("vendor_name") or ""

    @property
    def number(self) -> str:
        return self.fields.get("invoice_number") or ""

    @property
    def day(self) -> str:
        return _day(self.fields.get("invoice_date"))


@dataclass
class VehicleLine:
    """A trip without a bill on the claim: in the employee's own car or two-wheeler, paid km × the
    policy's per-km rate, or an auto, cab or public transport paid in cash (no km, no rate)."""

    from_place: str
    to_place: str
    vehicle: str
    km: Decimal | None
    rate: Decimal | None
    amount: Decimal


VEHICLE_LABELS = {
    VEHICLE_FOUR_WHEELER: "Own car",
    VEHICLE_TWO_WHEELER: "Own two-wheeler",
    VEHICLE_AUTO: "Auto",
    VEHICLE_CAB: "Local Taxi",
    VEHICLE_PUBLIC_TRANSPORT: "Public transport",
}


def km_text(km: Decimal) -> str:
    """12.50 → "12.5", 30.00 → "30"."""
    return f"{km.normalize():f}"


@dataclass
class ClaimSheet:
    reference: str
    kind: str
    status: str
    details: list[tuple[str, str]]
    # (label, value, emphasised) — what was claimed, approved and, once paid, paid.
    amounts: list[tuple[str, str, bool]]
    bills: list[Bill]
    generated_at: datetime
    claimed: Decimal | None = None
    vehicle_trips: list[VehicleLine] = field(default_factory=list)


def _tax_rows(bills: list[Bill]) -> list[tuple[str, str, bool]]:
    def total(head: str) -> Decimal:
        return sum((bill.sum(head) for bill in bills), Decimal("0"))

    taxes = total("cgst") + total("sgst") + total("igst") + total("other_tax")
    return [
        ("Taxable value", inr(total("taxable_value")), False),
        ("CGST", inr(total("cgst")), False),
        ("SGST", inr(total("sgst")), False),
        ("IGST", inr(total("igst")), False),
        ("Other tax", inr(total("other_tax")), False),
        ("Total tax", inr(taxes), True),
        ("Total invoice value", inr(total("total")), True),
    ]


# ----------------------------------------------------------------------------- the drawing


class _Letterhead(FPDF):
    def __init__(self) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_margins(MARGIN, BODY_TOP, MARGIN)
        self.set_auto_page_break(True, margin=FOOTER_SPACE)
        self.set_creator("Travora")

    def header(self) -> None:
        self.image(str(SIMON_LOGO), x=MARGIN, y=8.9, w=25.0)
        self.image(str(TRAVORA_LOGO), x=PAGE_W - MARGIN - 38.0, y=8.5, w=38.0)
        self.set_xy(MARGIN, BODY_TOP)

    def style(self, size: float, emphasis: str = "", color=INK) -> None:
        self.set_font("helvetica", emphasis, size)
        self.set_text_color(*color)

    def eyebrow(self, text: str, color=BRAND) -> None:
        self.style(7.5, "B", color)
        self.set_char_spacing(0.4)
        self.cell(0, 4.5, _t(text.upper()), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_char_spacing(0)

    def rule(self) -> None:
        self.set_draw_color(*LINE)
        self.set_line_width(0.25)
        self.line(MARGIN, self.get_y(), PAGE_W - MARGIN, self.get_y())

    def title_block(self, eyebrow: str, title: str, subtitle: str) -> None:
        self.eyebrow(eyebrow)
        self.style(17, "B")
        self.multi_cell(0, 8, _t(title), align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        if subtitle:
            self.style(9, "", MUTED)
            self.multi_cell(0, 5, _t(subtitle), align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(3)
        self.rule()
        self.ln(3.5)

    def section(self, title: str, needs: float = 30.0) -> None:
        """A section heading, on a new page if the section wouldn't start on this one."""
        if self.will_page_break(needs):
            self.add_page()
        else:
            self.ln(5)
        self.eyebrow(title, MUTED)
        self.ln(1)

    def details(self, pairs: list[tuple[str, str]]) -> None:
        """Label / value pairs, two to a row; a long value gets the whole row."""
        pairs = [(label, str(value)) for label, value in pairs if value]
        if not pairs:
            return
        label_face = FontFace(family="helvetica", emphasis="", size_pt=7.5, color=MUTED)
        value_face = FontFace(family="helvetica", emphasis="B", size_pt=9, color=INK)
        with self.table(
            width=CONTENT_W,
            col_widths=(25, 68, 25, 68),
            first_row_as_headings=False,
            borders_layout=TableBordersLayout.NONE,
            line_height=4.6,
            padding=(0.9, 1.5, 0.9, 0),
            v_align=VAlign.T,
            text_align="LEFT",
        ) as table:
            row_items: list[tuple[str, str]] = []

            def flush() -> None:
                if not row_items:
                    return
                row = table.row()
                for label, value in row_items:
                    row.cell(_t(label), style=label_face)
                    row.cell(_t(value), style=value_face)
                if len(row_items) == 1:
                    row.cell("", colspan=2)
                row_items.clear()

            for label, value in pairs:
                if len(value) > 42:
                    flush()
                    row = table.row()
                    row.cell(_t(label), style=label_face)
                    row.cell(_t(value), style=value_face, colspan=3)
                else:
                    row_items.append((label, value))
                    if len(row_items) == 2:
                        flush()
            flush()

    def money_table(self, headings, widths, aligns, rows, total_row=None) -> None:
        self.style(7.5, "", TEXT)
        self.set_draw_color(*LINE)
        self.set_line_width(0.2)
        heading_face = FontFace(family="helvetica", emphasis="B", size_pt=7, color=MUTED, fill_color=SHADE)
        total_face = FontFace(family="helvetica", emphasis="B", size_pt=7.5, color=INK, fill_color=BRAND_TINT)
        with self.table(
            width=CONTENT_W,
            col_widths=widths,
            text_align=aligns,
            headings_style=heading_face,
            borders_layout=TableBordersLayout.HORIZONTAL_LINES,
            line_height=3.8,
            padding=(1.5, 1.2),
            v_align=VAlign.T,
        ) as table:
            row = table.row()
            for heading in headings:
                row.cell(_t(heading))
            for values in rows:
                row = table.row()
                for value in values:
                    row.cell(_t(value))
            if total_row:
                row = table.row()
                for value in total_row:
                    row.cell(_t(value), style=total_face)

    def figures(self, x: float, width: float, heading: str, rows, top: float) -> float:
        """A column of label / amount rows starting at (x, top); returns where it ends."""
        self.set_xy(x, top)
        self.style(7, "B", MUTED)
        self.cell(width, 5, _t(heading.upper()), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        for label, value, strong in rows:
            if strong:
                self.set_draw_color(*LINE)
                self.set_line_width(0.2)
                self.line(x, self.get_y(), x + width, self.get_y())
            self.set_x(x)
            self.style(9, "B" if strong else "", INK if strong else TEXT)
            self.cell(width * 0.55, 6, _t(label))
            self.cell(width * 0.45, 6, _t(value), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        return self.get_y()


def _claim_page(pdf: _Letterhead, sheet: ClaimSheet) -> None:
    pdf.add_page()
    pdf.title_block("Claim summary", sheet.reference, f"{sheet.kind}  ·  {sheet.status}")
    pdf.details(sheet.details)

    pdf.section("Amounts (INR)", needs=62)
    top = pdf.get_y()
    half = (CONTENT_W - 12) / 2
    left_end = pdf.figures(MARGIN, half, "Taxes on the invoices", _tax_rows(sheet.bills), top)
    right_end = pdf.figures(MARGIN + half + 12, half, "The claim", sheet.amounts, top)
    pdf.set_y(max(left_end, right_end))
    invoice_total = sum((bill.sum("total") for bill in sheet.bills), Decimal("0"))
    vehicle_total = sum((trip.amount for trip in sheet.vehicle_trips), Decimal("0"))
    if sheet.claimed is not None and sheet.claimed != invoice_total + vehicle_total:
        pdf.ln(2)
        pdf.style(7.5, "", MUTED)
        pdf.multi_cell(
            0,
            4,
            "The amount claimed differs from the invoice total: policy limits and items that can't be "
            "claimed are left out of the claim.",
            align="L",
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

    pdf.section("Invoices", needs=30)
    if not sheet.bills:
        pdf.style(9, "", MUTED)
        pdf.cell(0, 6, "No invoices are linked to this claim.", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        _invoices_table(pdf, sheet)
    if sheet.vehicle_trips:
        _vehicle_table(pdf, sheet.vehicle_trips)


def _vehicle_table(pdf: _Letterhead, trips: list[VehicleLine]) -> None:
    """Trips without a bill: where from and to, how, and — own car or two-wheeler — km × the
    policy's rate; a ride paid in cash has only its amount."""
    pdf.section("Travel without a bill", needs=30)
    kms = [trip.km for trip in trips if trip.km is not None]
    pdf.money_table(
        ("#", "From", "To", "Mode", "Km", "Rate / km", "Amount"),
        (6, 46, 46, 30, 15, 18, 25),
        ("LEFT", "LEFT", "LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT"),
        [
            (
                str(n), trip.from_place, trip.to_place, trip.vehicle,
                km_text(trip.km) if trip.km is not None else "-",
                inr(trip.rate) if trip.rate is not None else "-",
                inr(trip.amount),
            )
            for n, trip in enumerate(trips, 1)
        ],
        (
            "", "Total", "", "",
            km_text(sum(kms, Decimal("0"))) if kms else "", "",
            inr(sum((trip.amount for trip in trips), Decimal("0"))),
        ),
    )


def _invoices_table(pdf: _Letterhead, sheet: ClaimSheet) -> None:
    rows = [
        (
            str(n),
            bill.number or "-",
            bill.vendor or bill.filename,
            bill.day or "-",
            inr(bill.sum("taxable_value")),
            inr(bill.sum("cgst")),
            inr(bill.sum("sgst")),
            inr(bill.sum("igst")),
            inr(bill.sum("other_tax")),
            inr(bill.sum("total")),
        )
        for n, bill in enumerate(sheet.bills, 1)
    ]

    def total(head: str) -> str:
        return inr(sum((bill.sum(head) for bill in sheet.bills), Decimal("0")))

    pdf.money_table(
        ("#", "Invoice no.", "Vendor", "Date", "Taxable value", "CGST", "SGST", "IGST", "Other tax", "Total"),
        (6, 29, 35, 17, 19, 15, 15, 15, 15, 20),
        ("LEFT", "LEFT", "LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT", "RIGHT", "RIGHT", "RIGHT"),
        rows,
        ("", "Total", "", "", total("taxable_value"), total("cgst"), total("sgst"), total("igst"),
         total("other_tax"), total("total")),
    )
    noted = [(n, bill) for n, bill in enumerate(sheet.bills, 1) if bill.remarks]
    if noted:
        pdf.section("Employee's remarks on the invoices", needs=16)
        pdf.style(8.5)
        for n, bill in noted:
            pdf.multi_cell(
                0, 4.5, _t(f"#{n}  {bill.vendor or bill.filename}: {bill.remarks}"),
                align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT,
            )
            pdf.ln(1)


def _bill_heading(pdf: _Letterhead, bill: Bill, label: str) -> None:
    """Above a photo / a bill that couldn't be added: which invoice it is (the claim summary's row)."""
    pdf.eyebrow(f"{label}  ·  the bill as uploaded")
    pdf.style(8.5, "", MUTED)
    parts = (bill.vendor, bill.number and f"Invoice no. {bill.number}", bill.filename)
    about = "  ·  ".join(part for part in parts if part)
    pdf.multi_cell(0, 4.5, _t(about), align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)


def _photo_page(pdf: _Letterhead, bill: Bill, label: str, photo: tuple[bytes, int, int]) -> None:
    pdf.add_page()
    _bill_heading(pdf, bill, label)
    data, width_px, height_px = photo
    top = pdf.get_y()
    room_w, room_h = CONTENT_W, PAGE_H - FOOTER_SPACE - top - 2
    scale = min(room_w / width_px, room_h / height_px)
    width, height = width_px * scale, height_px * scale
    x = MARGIN + (room_w - width) / 2
    pdf.image(io.BytesIO(data), x=x, y=top, w=width, h=height)
    pdf.set_draw_color(*LINE)
    pdf.set_line_width(0.2)
    pdf.rect(x, top, width, height)


def _missing_bill_page(pdf: _Letterhead, bill: Bill, label: str, reason: str) -> None:
    pdf.add_page()
    _bill_heading(pdf, bill, label)
    pdf.ln(2)
    pdf.set_fill_color(*SHADE)
    pdf.style(9.5, "", TEXT)
    pdf.multi_cell(
        0,
        5.5,
        _t(
            f"This bill couldn't be added to this PDF: {reason}. Open it from the claim in Travora "
            "(Review, then Invoices, then Preview)."
        ),
        fill=True,
        padding=(5, 6),
        align="L",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )


# ------------------------------------------------------------------------ the uploaded bills


def _photo(content: bytes) -> tuple[bytes, int, int]:
    """A JPEG / PNG / HEIC bill as a JPEG the right way up (phones store the turn in EXIF), on
    white where it was transparent, at most 2200 px a side — plenty for print, and a sane size."""
    with Image.open(io.BytesIO(content)) as source:
        img = ImageOps.exif_transpose(source)
        if img.mode in ("RGBA", "LA", "P", "PA"):
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, "white")
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
        elif img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((2200, 2200))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85, optimize=True)
        return out.getvalue(), img.width, img.height


def _pdf_pages(content: bytes) -> PdfReader:
    """The bill's pages, copied through a fresh writer first so a damaged file fails here (and
    gets the 'couldn't be added' page) rather than halfway through putting the document together."""
    reader = PdfReader(io.BytesIO(content))
    if reader.is_encrypted and not reader.decrypt(""):
        raise PermissionError
    if not reader.pages:
        raise ValueError("no pages")
    copy = PdfWriter()
    for page in reader.pages:
        copy.add_page(page)
    out = io.BytesIO()
    copy.write(out)
    return PdfReader(io.BytesIO(out.getvalue()))


def _open_bill(bill: Bill) -> tuple[str, object]:
    """("pdf", reader) | ("photo", (jpeg, w, h)) | ("missing", why it can't be added)."""
    if not bill.content:
        return "missing", "the file is missing from storage"
    kind = _file_kind(bill.content)
    if kind == "pdf":
        try:
            return "pdf", _pdf_pages(bill.content)
        except PermissionError:
            return "missing", "it's a password-protected PDF"
        except Exception:
            return "missing", "the PDF is damaged and can't be read"
    if kind in ("jpeg", "png", "heic"):
        try:
            return "photo", _photo(bill.content)
        except Exception:
            return "missing", "the photo can't be read"
    return "missing", "it isn't a PDF, JPG, PNG or HEIC file"


# -------------------------------------------------------------------- putting it all together


@dataclass
class _Run:
    """Consecutive pages of the final document: generated ones (`first`..`last` of the
    letterhead document) or an uploaded PDF's (`reader`), with their footer text."""

    footer: str
    first: int = 0
    last: int = 0
    reader: PdfReader | None = None


def _fit(pdf: FPDF, text: str, width: float) -> str:
    text = _t(text)
    if pdf.get_string_width(text) <= width:
        return text
    while text and pdf.get_string_width(text + "...") > width:
        text = text[:-1]
    return text + "..."


def _stamp(pages: list[tuple[object, bool, str]]) -> None:
    """Footers: on generated pages, in the space kept for them; on an uploaded bill's page, in a
    strip added below the page (so the bill itself isn't covered). Page numbers run through the
    whole document."""
    total = len(pages)
    overlay = FPDF(unit="pt")
    overlay.set_auto_page_break(False)
    overlay.set_margins(0, 0, 0)
    origins: list[tuple[float, float]] = []
    for number, (page, generated, footer) in enumerate(pages, 1):
        right = f"Page {number} of {total}"
        if generated:
            width, height = PAGE_W * PT_PER_MM, PAGE_H * PT_PER_MM
            overlay.add_page(format=(width, height))
            margin, line_y = MARGIN * PT_PER_MM, height - 11 * PT_PER_MM
            overlay.set_draw_color(*LINE)
            overlay.set_line_width(0.6)
            overlay.line(margin, line_y, width - margin, line_y)
            overlay.set_font("helvetica", "", 7)
            overlay.set_text_color(*MUTED)
            usable = width - 2 * margin
            overlay.set_xy(margin, line_y + 3)
            overlay.cell(usable, 10, _fit(overlay, footer, usable - overlay.get_string_width(right) - 20))
            overlay.set_xy(margin, line_y + 3)
            overlay.cell(usable, 10, right, align="R")
            origins.append((0.0, 0.0))
            continue
        page.transfer_rotation_to_content()
        box = page.cropbox
        left, bottom, top = float(box.left), float(box.bottom), float(box.top)
        width = float(box.width)
        strip = max(14.0, width * 0.026)
        grown = RectangleObject([left, bottom - strip, left + width, top])
        page.mediabox = grown
        page.cropbox = grown
        overlay.add_page(format=(width, strip))
        overlay.set_fill_color(*SHADE)
        overlay.rect(0, 0, width, strip, style="F")
        overlay.set_font("helvetica", "", strip * 0.48)
        overlay.set_text_color(*MUTED)
        pad = strip * 0.6
        usable = width - 2 * pad
        overlay.set_xy(pad, 0)
        overlay.cell(usable, strip, _fit(overlay, footer, usable - overlay.get_string_width(right) - pad))
        overlay.set_xy(pad, 0)
        overlay.cell(usable, strip, right, align="R")
        origins.append((left, bottom - strip))
    stamps = PdfReader(io.BytesIO(bytes(overlay.output())))
    for (page, _generated, _footer), stamp, (x, y) in zip(pages, stamps.pages, origins, strict=True):
        page.merge_transformed_page(stamp, Transformation().translate(x, y))


def render_claim_summary_pdf(sheet: ClaimSheet) -> bytes:
    pdf = _Letterhead()
    pdf.set_title(f"{sheet.reference} claim summary")
    runs: list[_Run] = []

    def generated(footer: str, draw) -> None:
        first = pdf.page_no() + 1
        draw()
        runs.append(_Run(footer=footer, first=first, last=pdf.page_no()))

    generated(
        f"{sheet.reference}  ·  Claim summary  ·  Generated {format_datetime(sheet.generated_at)}",
        lambda: _claim_page(pdf, sheet),
    )
    count = len(sheet.bills)
    for n, bill in enumerate(sheet.bills, 1):
        label = f"Invoice {n} of {count}"
        footer = f"{sheet.reference}  ·  {label}" + (f"  ·  {bill.number}" if bill.number else "")
        kind, opened = _open_bill(bill)
        if kind == "pdf":
            runs.append(_Run(footer=footer, reader=opened))
        elif kind == "photo":
            generated(footer, lambda bill=bill, label=label, opened=opened: _photo_page(pdf, bill, label, opened))
        else:
            generated(
                footer, lambda bill=bill, label=label, opened=opened: _missing_bill_page(pdf, bill, label, opened)
            )

    letterhead = PdfReader(io.BytesIO(bytes(pdf.output())))
    writer = PdfWriter()
    pages: list[tuple[object, bool, str]] = []
    for run in runs:
        if run.reader is not None:
            for page in run.reader.pages:
                pages.append((writer.add_page(page), False, run.footer))
        else:
            for index in range(run.first - 1, run.last):
                pages.append((writer.add_page(letterhead.pages[index]), True, run.footer))
    _stamp(pages)
    writer.add_metadata({"/Title": f"{sheet.reference} claim summary", "/Creator": "Travora"})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


# ------------------------------------------------------------------------ reading the claim


async def load_claim_sheet(claim: ClaimDraft, db: AsyncSession) -> ClaimSheet:
    owner = await db.get(User, claim.employee_user_id)
    employee_code = claim.employee_id or (owner.employee_id if owner else None)
    employee = await db.get(Employee, employee_code) if employee_code else None

    invoice_ids = list(
        (
            await db.execute(
                select(ClaimInvoice.invoice_id).where(ClaimInvoice.claim_id == claim.id).order_by(ClaimInvoice.id)
            )
        ).scalars()
    )
    invoices: dict[int, Invoice] = {}
    fields: dict[int, dict[str, str]] = defaultdict(dict)
    lines: dict[int, list[BillLine]] = defaultdict(list)
    if invoice_ids:
        invoices = {
            row.id: row
            for row in (await db.execute(select(Invoice).where(Invoice.id.in_(invoice_ids)))).scalars()
        }
        for row in (await db.execute(select(InvoiceField).where(InvoiceField.invoice_id.in_(invoice_ids)))).scalars():
            value = (row.final_value or row.original_value or "").strip()
            if value:
                fields[row.invoice_id][row.field_key] = value
        line_rows = (
            await db.execute(
                select(InvoiceLineItem)
                .where(InvoiceLineItem.invoice_id.in_(invoice_ids))
                .order_by(InvoiceLineItem.id)
            )
        ).scalars()
        for item in line_rows:
            lines[item.invoice_id].append(
                BillLine(
                    taxable_value=item.taxable_value or Decimal("0"),
                    cgst=item.cgst or Decimal("0"),
                    sgst=item.sgst or Decimal("0"),
                    igst=item.igst or Decimal("0"),
                    other_tax=item.other_tax or Decimal("0"),
                    total=item.total_amount or Decimal("0"),
                )
            )
    bills = [
        Bill(
            filename=invoices[iid].original_filename or f"invoice-{iid}",
            content=await file_storage.read(invoices[iid].storage_path),
            fields=fields[iid],
            lines=lines[iid],
            remarks=invoices[iid].remarks or "",
        )
        for iid in invoice_ids
        if iid in invoices
    ]

    name = (owner.full_name or owner.email) if owner else "-"
    details: list[tuple[str, str]] = [
        ("Employee", f"{name} ({employee_code})" if employee_code else name),
        ("Department", employee.department if employee else ""),
        ("Designation", employee.designation if employee else ""),
        ("Submitted on", format_date(claim.submitted_at)),
    ]
    category = claim.reimbursement_category
    if category == ReimbursementCategory.TRAVEL:
        dates = format_date(claim.departure_date)
        if claim.return_date:
            dates = f"{dates} to {format_date(claim.return_date)}"
        details += [
            ("Trip", " to ".join(city for city in (claim.from_city, claim.destination_city) if city)),
            ("Travel dates", dates),
            *project_details(claim.travel_type, await _project_name(claim.travel_type, claim.project_code, db)),
            ("Purpose of travel", await _option_name(TravelOptionType.TRIP_PURPOSE, claim.trip_purpose, db) or "-"),
        ]
    elif category == ReimbursementCategory.GENERAL:
        details += [("Description", claim.description or ""), ("Remarks", claim.remarks or "")]
    elif category == ReimbursementCategory.RELOCATION and claim.relocation_request_id:
        relocation = await db.get(RelocationRequest, claim.relocation_request_id)
        if relocation is not None:
            moved = relocation.details or {}
            details += [
                ("Relocation", f"{relocation.origin_city} to {relocation.destination_city}"),
                *project_details(
                    moved.get("travel_type"),
                    await _project_name(moved.get("travel_type"), moved.get("project_code"), db),
                ),
            ]
    details.append(("Invoices", str(len(bills))))
    vehicle_trips = [
        VehicleLine(
            from_place=trip.from_place,
            to_place=trip.to_place,
            vehicle=VEHICLE_LABELS.get(trip.vehicle_type, trip.vehicle_type),
            km=trip.distance_km,
            rate=trip.rate_per_km,
            amount=trip.amount,
        )
        for trip in await _vehicle_trips(claim.id, db)
    ]
    if vehicle_trips:
        details.append(("Trips without a bill", str(len(vehicle_trips))))

    claimed = claimed_amount(claim)
    return ClaimSheet(
        reference=claim.claim_reference or f"Claim {claim.id}",
        kind=CATEGORY_LABELS.get(category, "Claim"),
        status=STATUS_LABELS.get(claim.status, str(claim.status)),
        details=details,
        amounts=claim_amounts(claim, claimed),
        bills=bills,
        generated_at=now_ist(),
        claimed=claimed,
        vehicle_trips=vehicle_trips,
    )


async def _vehicle_trips(claim_id: int, db: AsyncSession) -> list:
    from app.services.reimbursement_service import claim_vehicle_trips

    return await claim_vehicle_trips(claim_id, db)


def _is_project(travel_type) -> bool:
    return str(getattr(travel_type, "value", travel_type) or "").upper() == TravelRequestTravelType.PROJECT.value


def project_details(travel_type, project: str) -> list[tuple[str, str]]:
    """Project or non-project travel and, on a project trip, which project (always shown)."""
    if _is_project(travel_type):
        return [("Travel type", "Project"), ("Project", project or "-")]
    return [("Travel type", "Non-project")]


async def _option_name(option_type: TravelOptionType, stored: str | None, db: AsyncSession) -> str:
    """An admin-managed option (project code / trip purpose) as it reads now — through a rename,
    as the claim keeps the text it was raised with. A project reads "PRJ-104 - Bokaro Plant" when
    its name adds to the code. The stored text when the option is gone."""
    option = await find_travel_option(option_type, stored, db)
    if option is None:
        return (stored or "").strip()
    label = (option.label or "").strip()
    if option_type == TravelOptionType.PROJECT_CODE:
        return f"{option.value} - {label}" if label and label != option.value else option.value
    return label or option.value


async def _project_name(travel_type, code: str | None, db: AsyncSession) -> str:
    return await _option_name(TravelOptionType.PROJECT_CODE, code, db) if _is_project(travel_type) else ""


def claimed_amount(claim) -> Decimal | None:
    """What the employee claimed (after policy limits), as worked out at submit."""
    try:
        return Decimal(str((claim.compliance_report or {}).get("total_claimed") or "0"))
    except Exception:
        return None


def claim_amounts(claim, claimed: Decimal | None) -> list[tuple[str, str, bool]]:
    """The claim's own figures: claimed, then the approved amount once every approval is done
    (what Finance pays against), and once paid, what was withheld, paid and when."""
    amounts = [("Amount claimed", inr(claimed) if claimed is not None else "-", False)]
    if claim.status in (ClaimStatus.READY_FOR_PAYMENT, ClaimStatus.PAID):
        amounts.append(("Approved amount", inr(_authoritative_payable_amount(claim)), True))
    elif claim.status == ClaimStatus.REJECTED:
        amounts.append(("Approved amount", "Rejected", False))
    else:
        amounts.append(("Approved amount", "Awaiting approval", False))
    if claim.status == ClaimStatus.PAID:
        amounts.append(("TDS & other deductions", inr(claim.tds_deduction), False))
        if claim.advance_received:
            amounts.append(("Advance adjusted", inr(claim.advance_received), False))
        amounts += [
            ("Amount paid", inr(claim.payment_amount), True),
            ("UTR", claim.payment_utr or "-", False),
            ("Paid on", format_date(claim.payment_recorded_at, "-"), False),
        ]
    return amounts


async def build_claim_summary_pdf(claim: ClaimDraft, db: AsyncSession) -> tuple[bytes, str]:
    """The claim summary PDF and the name to download it as."""
    sheet = await load_claim_sheet(claim, db)
    content = await asyncio.to_thread(render_claim_summary_pdf, sheet)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", sheet.reference).strip("-") or f"claim-{claim.id}"
    return content, f"{name}-summary.pdf"
