"""The claim summary PDF downloaded from a claim's Review window (Invoices tab), on the company
letterhead Finance supplied (SIMON India logo left, Travora SI logo right, A4):

1. the claim summary, laid out like Finance's Travel Expense Statement / Payment Voucher (from
   11/12/2026): the company, name, designation, grade, department, cost centre, EPR no. (employee
   code), head quarters, date, purpose, advance, total days and night halts; the statement — a row
   per bill (date, what it's for, vendor and invoice no.) and per trip without a bill, its amount
   split into Travel fare / Bhatta / Hotel / Taxi-Tips / Telephone / Others, with totals; the
   declaration, payment mode and UTR; and "For accounts use only": each account head's debit, the
   credits (reduced on approval, TDS, advance), net payable, and boxes to sign. What Travora
   doesn't hold (bank details, account / budget codes, voucher no.) is left blank, as on paper;
2. the invoice details for Finance: the invoices' taxable value, each tax and their total, and one
   row per invoice with what it's for, vendor and invoice no., date and its taxes;
3. then every bill as it was uploaded, in the same order. (Each invoice used to get its own summary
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
from fpdf.enums import MethodReturnValue, TableBordersLayout, VAlign, XPos, YPos
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.generic import RectangleObject
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.timezone import format_date, format_datetime, now_ist
from app.models.auth import User
from app.models.employee import Employee
from app.models.policy import ImpactLevel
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
STATEMENT_TITLES = {
    ReimbursementCategory.TRAVEL: "TRAVEL EXPENSES",
    ReimbursementCategory.GENERAL: "GENERAL EXPENSES",
    ReimbursementCategory.RELOCATION: "RELOCATION EXPENSES",
}

# The company block and declaration, as on Finance's Travel Expense Statement format.
COMPANY_NAME = "SIMON INDIA LIMITED"
COMPANY_ADDRESS = "Global Business Park, Tower A, 8th Floor, M.G. Road, Sector 26, Gurugram, Haryana 122002"
DECLARATION = "I hereby declare that all expenses including bhatta are spent for official use."
FORM_LINE = (150, 160, 172)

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
    # The expense category the line was put under on review (Hotel, Food, Local Conveyance...).
    category: str = ""
    # Can't be claimed (blacklisted on review): left out of the claim, so out of the statement too.
    excluded: bool = False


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

    @property
    def expense(self) -> str:
        """What the bill is for: its lines' expense categories (the claimable lines', when there
        are any), and a hotel bill's nights."""
        names: list[str] = []
        claimable = [line for line in self.lines if not line.excluded]
        for line in claimable or self.lines:
            name = (line.category or "").strip()
            if name and name not in names:
                names.append(name)
        text = ", ".join(names)
        nights = self.nights
        if nights:
            text = f"{text} ({nights} night{'' if nights == 1 else 's'})" if text else f"{nights} nights"
        return text

    @property
    def nights(self) -> int:
        """A hotel bill's nights, as reviewed; 0 when it has none."""
        try:
            nights = int(Decimal(self.fields.get("nights") or "0"))
        except Exception:
            return 0
        return max(nights, 0)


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


# The statement's expense columns, in the order of Finance's Travel Expense Statement format:
# (key, column heading, account head under "For accounts use only").
TRAVEL_FARE, BHATTA, HOTEL, TAXI, TELEPHONE, OTHERS = "fare", "bhatta", "hotel", "taxi", "telephone", "others"
HEADS = (
    (TRAVEL_FARE, "TRAVEL\nFARE", "TRAVEL FARE"),
    (BHATTA, "BHATTA", "BHATTA"),
    (HOTEL, "HOTEL", "HOTEL"),
    (TAXI, "TAXI/TIPS", "TAXI - TIPS"),
    (TELEPHONE, "TELEPHONE", "TELEPHONE"),
    (OTHERS, "OTHERS", "GENERAL EXPENSES"),
)
# Which column an expense category goes under, first match wins; anything else is Others. Food &
# Meals and Day Visit Expenses are Others, as on Finance's sample statement; Incidental Expenses
# (the policy's per-night allowance) is Bhatta.
_HEAD_RULES = (
    (HOTEL, r"hotel|accommodation|lodg|room rent|\bstay"),
    (TAXI, r"taxi|\bcabs?\b|conveyance|\bride|\bauto|metro|public transport|vehicle|uber|\bola\b|fuel|parking|toll"),
    (TRAVEL_FARE, r"\bair\b|airfare|flight|\btrain\b|\brail|\bbus\b|\bfare\b|ticket"),
    (TELEPHONE, r"phone|mobile|communication|internet"),
    (BHATTA, r"incidental|bhatta|allowance|per diem"),
)


def expense_head(category: str | None) -> str:
    """The statement column (and account head) a bill line's expense category goes under."""
    name = (category or "").lower()
    for head, pattern in _HEAD_RULES:
        if re.search(pattern, name):
            return head
    return OTHERS


@dataclass
class StatementRow:
    """One line of the expense statement: a bill (its claimable lines, split by column) or a trip
    without a bill."""

    day: str
    particulars: str
    amounts: dict[str, Decimal]

    @property
    def total(self) -> Decimal:
        return sum(self.amounts.values(), Decimal("0"))


def statement_rows(bills: list[Bill], trips: list[VehicleLine]) -> list[StatementRow]:
    """A row per expense on each bill, as the paper statement lists each particular on its own line:
    a hotel bill with room rent, food and incidentals is three rows (the nights on the room's), each
    with the bill's date, vendor and invoice no., its amount under its column. Bills in the order
    they follow (bill n = "Invoice n of N" further on). Then a row per trip without a bill, under
    Taxi/Tips."""
    rows: list[StatementRow] = []
    for n, bill in enumerate(bills, 1):
        invoice_no = f"Inv. {bill.number}" if bill.number else ""
        source = f"{', '.join(part for part in (bill.vendor or bill.filename, invoice_no) if part)} (bill {n})"
        if not bill.lines:
            rows.append(StatementRow(bill.day or "-", f"Not read yet\n{source}", {}))
            continue
        # Each category on the bill, in the order its lines come: what's claimed, what's left out.
        claimed: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        left_out: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        for line in bill.lines:
            name = (line.category or "").strip() or "Uncategorised"
            (left_out if line.excluded else claimed)[name] += line.total or Decimal("0")
            claimed.setdefault(name, Decimal("0"))
        nights = bill.nights
        for name, amount in claimed.items():
            head = expense_head(name)
            title = f"{name} ({nights} night{'' if nights == 1 else 's'})" if nights and head == HOTEL else name
            particulars = [title, source]
            if left_out.get(name):
                particulars.append(f"{inr(left_out[name])} can't be claimed, left out")
            rows.append(StatementRow(bill.day or "-", "\n".join(particulars), {head: amount} if amount else {}))
    for trip in trips:
        how = (
            f"{km_text(trip.km)} km x {inr(trip.rate)}/km"
            if trip.km is not None and trip.rate is not None
            else "paid in cash, no bill"
        )
        rows.append(
            StatementRow("-", f"{trip.vehicle}: {trip.from_place} to {trip.to_place}\n{how}", {TAXI: trip.amount})
        )
    return rows


@dataclass
class Settlement:
    """What's payable on the claim, for the voucher: the advance and TDS taken off, and the net
    payable — the approved amount (net of any advance) once approved, what was paid once paid,
    None once rejected. `note` says which."""

    advance: Decimal = Decimal("0")
    tds: Decimal = Decimal("0")
    net: Decimal | None = None
    note: str = "awaiting approval"
    paid: bool = False
    utr: str = ""
    paid_on: str = ""

    def credits(self, debit: Decimal) -> list[tuple[str, Decimal]]:
        """The voucher's credit lines, so debit - credits = net payable: what approval took off the
        claimed amount, TDS & other deductions (once paid) and the advance."""
        lines: list[tuple[str, Decimal]] = []
        if self.net is not None:
            reduced = debit - self.advance - self.tds - self.net
            if reduced > Decimal("0.004"):
                lines.append(("REDUCED ON APPROVAL", reduced))
        if self.tds:
            lines.append(("TDS & OTHER DEDUCTIONS", self.tds))
        lines.append(("ADVANCE", self.advance))
        return lines


@dataclass
class Person:
    """Who the claim is for, as the statement's top boxes show them. Blank when not known."""

    name: str
    code: str = ""
    designation: str = ""
    department: str = ""
    grade: str = ""
    cost_centre: str = ""
    head_quarters: str = ""


@dataclass
class ClaimSheet:
    reference: str
    kind: str
    status: str
    # The statement's title (TRAVEL EXPENSES / GENERAL EXPENSES / RELOCATION EXPENSES).
    title: str
    person: Person
    # The statement's date (submitted on), DD/MM/YYYY.
    date: str
    purpose: str
    bills: list[Bill]
    settlement: Settlement
    generated_at: datetime
    total_days: int | None = None
    night_halts: int | None = None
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

    def wrap(self, text: str, width: float, size: float, emphasis: str = "B") -> list[str]:
        """The lines `text` takes at this size in this width."""
        self.style(size, emphasis)
        return self.multi_cell(width, 4, _t(text), dry_run=True, output=MethodReturnValue.LINES) or [""]

    def form_box(self, x: float, y: float, w: float, h: float, label: str, value="", size: float = 8.0) -> None:
        """One box of the statement form: a small label at the top, the value under it (cut short
        with "..." if it doesn't fit). An empty value leaves the box blank, as on paper."""
        self.set_draw_color(*FORM_LINE)
        self.set_line_width(0.25)
        self.rect(x, y, w, h)
        if label:
            self.style(5.8, "B", MUTED)
            self.set_xy(x + 1.3, y + 0.9)
            self.cell(w - 2.6, 3, _t(label.upper()))
        text = str(value if value is not None else "").strip()
        if not text:
            return
        step = size * 0.45
        lines = self.wrap(text, w - 2.6, size)
        room = max(int((h - 4.4) // step), 1)
        if len(lines) > room:
            lines = lines[:room]
            lines[-1] = _fit(self, lines[-1] + "...", w - 2.6)
        self.style(size, "B", INK)
        for i, line in enumerate(lines):
            self.set_xy(x + 1.3, y + 4.1 + i * step)
            self.cell(w - 2.6, step, line)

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


def _statement_page(pdf: _Letterhead, sheet: ClaimSheet, rows: list[StatementRow]) -> None:
    """Page 1, laid out like Finance's Travel Expense Statement / Payment Voucher: who and what
    for, the expense statement (a row per bill, split into its columns), the payment part and
    "For accounts use only" with each account head's debit, the credits and the net payable."""
    pdf.add_page()
    x0, y = MARGIN, BODY_TOP
    person = sheet.person

    # The company (left) and which claim this is (right).
    pdf.set_xy(x0, y)
    pdf.style(9, "B")
    pdf.cell(110, 4.5, COMPANY_NAME)
    pdf.set_xy(x0, y + 4.6)
    pdf.style(7, "", MUTED)
    pdf.multi_cell(112, 3.3, _t(COMPANY_ADDRESS), align="L")
    pdf.set_xy(x0, y)
    pdf.style(7.5, "B", BRAND)
    pdf.cell(CONTENT_W, 4.5, "CLAIM SUMMARY", align="R")
    pdf.set_xy(x0, y + 4.4)
    pdf.style(12, "B")
    pdf.cell(CONTENT_W, 5.5, _t(sheet.reference), align="R")
    pdf.set_xy(x0, y + 10)
    pdf.style(7.5, "", MUTED)
    pdf.cell(CONTENT_W, 4, _t(f"{sheet.kind}  ·  {sheet.status}"), align="R")

    # Title, head quarters, date.
    top = y + 16
    pdf.set_draw_color(*FORM_LINE)
    pdf.set_line_width(0.25)
    pdf.rect(x0, top, 126, 13)
    pdf.style(15, "B")
    pdf.set_xy(x0 + 2, top + 3)
    pdf.cell(pdf.get_string_width(sheet.title) + 1, 7, _t(sheet.title))
    tag_x = pdf.get_x() + 4
    pdf.style(6.5, "B", TEXT)
    pdf.set_xy(tag_x, top + 3.6)
    pdf.cell(40, 3, "STATEMENT")
    pdf.set_xy(tag_x, top + 6.8)
    pdf.cell(40, 3, "PAYMENT VOUCHER")
    pdf.form_box(x0 + 126, top, 35, 13, "Head quarters", person.head_quarters)
    pdf.form_box(x0 + 161, top, 25, 13, "Date", sheet.date)

    # Who.
    r = top + 13
    pdf.form_box(x0, r, 64, 10, "Name", person.name)
    pdf.form_box(x0, r + 10, 64, 10, "Bank details", "")
    pdf.form_box(x0 + 64, r, 32, 10, "Designation", person.designation)
    pdf.form_box(x0 + 64, r + 10, 32, 10, "Grade", person.grade)
    pdf.form_box(x0 + 96, r, 30, 20, "Deptt/Section", person.department)
    pdf.form_box(x0 + 126, r, 23, 20, "Cost centre", person.cost_centre)
    pdf.form_box(x0 + 149, r, 37, 20, "EPR no.", person.code)

    # What for.
    r += 20
    lines = pdf.wrap(sheet.purpose, 96 - 2.6, 8)
    height = min(max(12.0, 5.4 + len(lines) * 3.6), 34.0)
    pdf.form_box(x0, r, 96, height, "Purpose", sheet.purpose)
    pdf.form_box(x0 + 96, r, 30, height, "Advance", inr(sheet.settlement.advance))
    pdf.form_box(x0 + 126, r, 23, height, "Total days", sheet.total_days)
    pdf.form_box(x0 + 149, r, 37, height, "Night halts", sheet.night_halts)
    pdf.set_xy(x0, r + height + 3)

    _statement_table(pdf, rows)
    _voucher(pdf, sheet, rows)


def _column_totals(rows: list[StatementRow]) -> dict[str, Decimal]:
    return {key: sum((row.amounts.get(key, Decimal("0")) for row in rows), Decimal("0")) for key, _c, _a in HEADS}


def _statement_table(pdf: _Letterhead, rows: list[StatementRow]) -> None:
    heading = FontFace(family="helvetica", emphasis="B", size_pt=6.3, color=TEXT, fill_color=SHADE)
    total_face = FontFace(family="helvetica", emphasis="B", size_pt=7, color=INK, fill_color=BRAND_TINT)
    bold = FontFace(family="helvetica", emphasis="B", size_pt=7, color=INK)
    pdf.style(7, "", INK)
    pdf.set_draw_color(*FORM_LINE)
    pdf.set_line_width(0.25)
    totals = _column_totals(rows)
    with pdf.table(
        width=CONTENT_W,
        col_widths=(16, 47, 17, 17, 17, 17, 17, 17, 21),
        text_align=("CENTER", "LEFT", *("RIGHT",) * 7),
        headings_style=heading,
        borders_layout=TableBordersLayout.ALL,
        line_height=3.4,
        padding=(1.2, 1.0),
        v_align=VAlign.M,
    ) as table:
        head = table.row()
        for title in ("DATE", "PARTICULARS", *(column for _k, column, _a in HEADS), "TOTAL"):
            head.cell(title, align="CENTER")
        for row in rows:
            cells = table.row()
            cells.cell(_t(row.day))
            cells.cell(_t(row.particulars))
            for key, _c, _a in HEADS:
                amount = row.amounts.get(key)
                cells.cell(inr(amount) if amount else "")
            cells.cell(inr(row.total) if row.total else "-", style=bold)
        if not rows:
            cells = table.row()
            cells.cell("")
            cells.cell("No expenses on this claim.")
            for _ in range(len(HEADS) + 1):
                cells.cell("")
        cells = table.row()
        cells.cell("", style=total_face)
        cells.cell("TOTAL", style=total_face)
        for key, _c, _a in HEADS:
            cells.cell(inr(totals[key]) if totals[key] else "-", style=total_face)
        cells.cell(inr(sum(totals.values(), Decimal("0"))), style=total_face)


def _voucher(pdf: _Letterhead, sheet: ClaimSheet, rows: list[StatementRow]) -> None:
    """The payment part (declaration, EPR no., mode, voucher / UTR no., date) and "For accounts use
    only": each account head's debit, the credits, the total, the net payable and the signatures."""
    s = sheet.settlement
    debits = _column_totals(rows)
    debit = sum(debits.values(), Decimal("0"))
    credits = s.credits(debit)
    row_h, head_h, net_h, sign_h = 5.0, 7.0, 7.0, 15.0
    accounts_h = head_h + (len(HEADS) + 1 + len(credits) + 1) * row_h + net_h + sign_h
    if pdf.will_page_break(4 + 16 + 3 + accounts_h):
        pdf.add_page()
    x0, y = MARGIN, pdf.get_y() + 3

    # Payment.
    pdf.form_box(x0, y, 96, 16, "Payment instruction / DD mailing address", "")
    pdf.set_xy(x0 + 1.3, y + 5)
    pdf.style(7.5, "", TEXT)
    pdf.multi_cell(93, 3.6, DECLARATION, align="L")
    pdf.form_box(x0 + 96, y, 26, 8, "EPR no.", sheet.person.code)
    pdf.form_box(x0 + 122, y, 40, 8, "Mode", "")
    _mode_choices(pdf, x0 + 123.3, y + 4.4, paid=s.paid)
    pdf.form_box(x0 + 162, y, 24, 8, "Voucher no.", "")
    pdf.form_box(x0 + 96, y + 8, 26, 8, "A/C no.", "")
    pdf.form_box(x0 + 122, y + 8, 40, 8, "Chq./DD/UTR no.", s.utr, size=7)
    pdf.form_box(x0 + 162, y + 8, 24, 8, "Date", s.paid_on, size=7)

    # For accounts use only.
    top = y + 16 + 3
    band = 9.0
    ax = x0 + band
    widths = (36, 22, 22, 22, 21, 27, 27)
    starts = [ax + sum(widths[:i]) for i in range(len(widths))]
    pdf.set_draw_color(*FORM_LINE)
    pdf.set_line_width(0.25)
    pdf.rect(x0, top, band, accounts_h)
    label = "FOR ACCOUNTS USE ONLY"
    pdf.style(7, "B", TEXT)
    cx, cy = x0 + band / 2, top + accounts_h / 2
    with pdf.rotation(90, cx, cy):
        pdf.text(cx - pdf.get_string_width(label) / 2, cy + 1.2, label)

    def cell(i: int, yy: float, h: float, text: str = "", align: str = "L", size: float = 7, emphasis: str = "",
             span: int = 1) -> None:
        w = sum(widths[i:i + span])
        pdf.set_draw_color(*FORM_LINE)
        pdf.rect(starts[i], yy, w, h)
        if text:
            pdf.style(size, emphasis, INK)
            pdf.set_xy(starts[i] + 1.2, yy)
            pdf.cell(w - 2.4, h, _t(text), align=align)

    yy = top
    headings = ("ACCOUNT HEAD", "ACCOUNT\nCODE", "COST\nCENTRE", "BUDGET\nCODE", "X REF.", "DEBIT", "CREDIT")
    for i, title in enumerate(headings):
        pdf.rect(starts[i], yy, widths[i], head_h)
        pdf.style(6, "B", MUTED)
        parts = title.split("\n")
        for n, part in enumerate(parts):
            pdf.set_xy(starts[i], yy + (head_h - 3 * len(parts)) / 2 + n * 3)
            pdf.cell(widths[i], 3, part, align="C")
    yy += head_h
    lines = [(account, debits[key], None) for key, _c, account in HEADS]
    lines.append(("", None, None))
    lines += [(account, None, amount) for account, amount in credits]
    for account, dr, cr in lines:
        cell(0, yy, row_h, account, size=6.5, emphasis="B")
        for i in range(1, 5):
            cell(i, yy, row_h)
        cell(5, yy, row_h, "" if dr is None else (inr(dr) if dr else "-"), align="R")
        cell(6, yy, row_h, "" if cr is None else (inr(cr) if cr else "-"), align="R")
        yy += row_h
    credit = sum((amount for _a, amount in credits), Decimal("0"))
    cell(0, yy, row_h, span=4)
    cell(4, yy, row_h, "TOTAL", align="R", emphasis="B")
    cell(5, yy, row_h, inr(debit), align="R", emphasis="B")
    cell(6, yy, row_h, inr(credit), align="R", emphasis="B")
    yy += row_h
    if s.net is None:
        net = "NET PAYABLE : NIL (claim rejected)"
    else:
        net = f"NET PAYABLE : {inr(s.net)}" + (f"  ({s.note})" if s.note else "")
    cell(0, yy, net_h, net, align="R", size=8.5, emphasis="B", span=len(widths))
    yy += net_h
    sign_w = sum(widths) / 5
    for n, title in enumerate(("Prepared by", "Authorised by", "Checked by", "Amount received", "Cashier")):
        pdf.rect(ax + n * sign_w, yy, sign_w, sign_h)
        pdf.style(6.5, "B", MUTED)
        pdf.set_xy(ax + n * sign_w + 1.2, yy + 1)
        pdf.cell(sign_w - 2.4, 3, title)
    pdf.set_xy(x0, yy + sign_h)


def _mode_choices(pdf: _Letterhead, x: float, y: float, *, paid: bool) -> None:
    """CHQ / DD / CASH / BANK tick boxes; Travora pays by bank transfer (UTR), ticked once paid."""
    for choice in ("CHQ", "DD", "CASH", "BANK"):
        pdf.set_draw_color(*TEXT)
        pdf.set_line_width(0.2)
        pdf.rect(x, y, 2.2, 2.2)
        if choice == "BANK" and paid:
            pdf.line(x + 0.3, y + 0.3, x + 1.9, y + 1.9)
            pdf.line(x + 0.3, y + 1.9, x + 1.9, y + 0.3)
        pdf.style(6, "B", TEXT)
        pdf.set_xy(x + 2.7, y - 0.4)
        width = pdf.get_string_width(choice)
        pdf.cell(width + 0.5, 3, choice)
        x += 2.7 + width + 1.9


def _invoice_page(pdf: _Letterhead, sheet: ClaimSheet, rows: list[StatementRow]) -> None:
    """Page 2, for Finance: the invoices' taxes, the claim's figures, and each invoice's row with
    what it's for, vendor, date and taxes."""
    if not sheet.bills:
        return
    pdf.add_page()
    pdf.title_block("Claim summary  ·  invoice details", sheet.reference, f"{sheet.kind}  ·  {sheet.status}")
    claimed = sum((row.total for row in rows), Decimal("0"))
    s = sheet.settlement
    net = "Nil (rejected)" if s.net is None else inr(s.net)
    # The voucher's credits, so these figures add up the same way: claimed less them is net payable.
    names = {"REDUCED ON APPROVAL": "Reduced on approval", "TDS & OTHER DEDUCTIONS": "TDS & other deductions"}
    claim_rows = [("Amount claimed", inr(claimed), False)] + [
        (names.get(label, label.capitalize()), inr(amount), False) for label, amount in s.credits(claimed)
    ]
    claim_rows.append((f"Net payable ({s.note})" if s.net is not None and s.note else "Net payable", net, True))

    pdf.section("Amounts (INR)", needs=62)
    top = pdf.get_y()
    half = (CONTENT_W - 12) / 2
    left_end = pdf.figures(MARGIN, half, "Taxes on the invoices", _tax_rows(sheet.bills), top)
    right_end = pdf.figures(MARGIN + half + 12, half, "The claim", claim_rows, top)
    pdf.set_y(max(left_end, right_end))
    if any(line.excluded for bill in sheet.bills for line in bill.lines):
        pdf.ln(2)
        pdf.style(7.5, "", MUTED)
        pdf.multi_cell(
            0, 4, "Invoice lines that can't be claimed count in the taxes and invoice totals here, but not in the "
            "amount claimed or the statement on page 1.", align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT,
        )

    pdf.section("Invoices", needs=30)
    _invoices_table(pdf, sheet)


def _invoices_table(pdf: _Letterhead, sheet: ClaimSheet) -> None:
    def vendor(bill: Bill) -> str:
        name = bill.vendor or bill.filename
        return f"{name}\nNo. {bill.number}" if bill.number else name

    rows = [
        (
            str(n),
            bill.expense or "-",
            vendor(bill),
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
        ("#", "Expense", "Vendor / invoice no.", "Date", "Taxable value", "CGST", "SGST", "IGST", "Other tax", "Total"),
        (6, 28, 36, 17, 19, 15, 15, 15, 15, 20),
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

    rows = statement_rows(sheet.bills, sheet.vehicle_trips)

    def summary_pages() -> None:
        _statement_page(pdf, sheet, rows)
        _invoice_page(pdf, sheet, rows)

    generated(f"{sheet.reference}  ·  Claim summary  ·  Generated {format_datetime(sheet.generated_at)}", summary_pages)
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
                    category=item.category_name or "",
                    excluded=bool(item.is_blacklisted),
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
    level = await db.get(ImpactLevel, employee.impact_level_id) if employee and employee.impact_level_id else None
    person = Person(
        name=name,
        code=employee_code or "",
        designation=(employee.designation if employee else "") or "",
        department=(employee.department if employee else "") or "",
        grade=level.level_code if level else "",
        cost_centre=(employee.cost_centre if employee else "") or "",
        head_quarters=(employee.office_location if employee else "") or "",
    )

    # What it's for: on a travel claim the purpose of travel, the trip and its dates, project or
    # not (and which project); on a general reimbursement its description and remarks; on a
    # relocation claim the move, project or not.
    category = claim.reimbursement_category
    purpose: list[str] = []
    total_days = night_halts = None
    if category == ReimbursementCategory.TRAVEL:
        purpose.append(await _option_name(TravelOptionType.TRIP_PURPOSE, claim.trip_purpose, db) or "-")
        trip = " to ".join(city for city in (claim.from_city, claim.destination_city) if city)
        dates = format_date(claim.departure_date)
        if claim.return_date and claim.return_date != claim.departure_date:
            dates = f"{dates} to {format_date(claim.return_date)}"
        purpose.append(", ".join(part for part in (trip, dates) if part))
        project = await _project_name(claim.travel_type, claim.project_code, db)
        purpose.append(project_text(claim.travel_type, project))
        if claim.departure_date:
            night_halts = max(((claim.return_date or claim.departure_date) - claim.departure_date).days, 0)
            total_days = night_halts + 1
    elif category == ReimbursementCategory.GENERAL:
        purpose.append(claim.description or "-")
        if claim.remarks:
            purpose.append(f"Remarks: {claim.remarks}")
    elif category == ReimbursementCategory.RELOCATION and claim.relocation_request_id:
        relocation = await db.get(RelocationRequest, claim.relocation_request_id)
        if relocation is not None:
            moved = relocation.details or {}
            purpose.append(f"Relocation: {relocation.origin_city} to {relocation.destination_city}")
            project = await _project_name(moved.get("travel_type"), moved.get("project_code"), db)
            purpose.append(project_text(moved.get("travel_type"), project))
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

    return ClaimSheet(
        reference=claim.claim_reference or f"Claim {claim.id}",
        kind=CATEGORY_LABELS.get(category, "Claim"),
        status=STATUS_LABELS.get(claim.status, str(claim.status)),
        title=STATEMENT_TITLES.get(category, "EXPENSES"),
        person=person,
        date=format_date(claim.submitted_at) or format_date(now_ist()),
        purpose="\n".join(line for line in purpose if line) or "-",
        bills=bills,
        settlement=settlement_for(claim),
        generated_at=now_ist(),
        total_days=total_days,
        night_halts=night_halts,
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


def project_text(travel_type, project: str) -> str:
    """"Travel type: Project  ·  Project: PRJ-104 - Bokaro Plant" / "Travel type: Non-project"."""
    return "  ·  ".join(f"{label}: {value}" for label, value in project_details(travel_type, project))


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


def _money(value) -> Decimal:
    try:
        return Decimal(str(value or 0)).quantize(Decimal("0.01"))
    except Exception:
        return Decimal("0.00")


def settlement_for(claim) -> Settlement:
    """What's payable on the claim. Until it's paid: the approved amount once approved, else what
    was claimed less any advance (the approved amount is already net of it), and the advance.
    Once paid: what was paid, with the TDS and advance taken off it. Nothing once rejected."""
    advance = _money(claim.advance_received)
    if claim.status == ClaimStatus.PAID:
        return Settlement(
            advance=advance,
            tds=_money(claim.tds_deduction),
            net=_money(claim.payment_amount),
            note="paid",
            paid=True,
            utr=claim.payment_utr or "",
            paid_on=format_date(claim.payment_recorded_at),
        )
    if claim.status == ClaimStatus.REJECTED:
        return Settlement(advance=advance, net=None, note="rejected")
    approved = claim.status == ClaimStatus.READY_FOR_PAYMENT
    return Settlement(
        advance=advance,
        net=_authoritative_payable_amount(claim),
        note="approved" if approved else "awaiting approval",
    )


async def build_claim_summary_pdf(claim: ClaimDraft, db: AsyncSession) -> tuple[bytes, str]:
    """The claim summary PDF and the name to download it as."""
    sheet = await load_claim_sheet(claim, db)
    content = await asyncio.to_thread(render_claim_summary_pdf, sheet)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", sheet.reference).strip("-") or f"claim-{claim.id}"
    return content, f"{name}-summary.pdf"
