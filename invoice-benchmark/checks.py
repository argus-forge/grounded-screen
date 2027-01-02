"""Shared amount checks and the claim rule for the invoice benchmark.

The amount rules are the invoice flow at b65d403ade45efbda543df518e5ed5eb9ab8a69c.
Net is the subtotal span. Tax is the tax span. The public field list has one
total, so total with tax and amount still to pay are both that span.
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional, Sequence

FLOW_COMMIT = "b65d403ade45efbda543df518e5ed5eb9ab8a69c"

HEADER_FIELDS = (
    "vendor_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
    "subtotal",
    "tax",
    "total",
    "document_type",
)

DESCRIPTIONS = (
    ("vendor_name", "The vendor name as printed."),
    (
        "invoice_number",
        "The invoice number as printed. Leave this empty when no invoice number is printed. An order number in its place is wrong.",
    ),
    ("invoice_date", "The invoice date as printed."),
    (
        "due_date",
        "The due date where one is printed. Leave this empty when no due date is printed.",
    ),
    (
        "currency",
        "The ISO currency code. On a dual-currency invoice, the currency of the amount-payable box.",
    ),
    (
        "subtotal",
        "The net amount before VAT, on a VAT-inclusive layout too. Do not deduct withholding.",
    ),
    ("tax", "The tax amount as printed."),
    (
        "total_amount",
        "The total as printed. On a dual-currency invoice, the amount-payable box. Do not deduct withholding.",
    ),
    (
        "document_type",
        "invoice, credit_note, or other. A supplier statement is other.",
    ),
)

AMOUNT_FIELDS = ("subtotal", "tax", "total_amount")
MAX_DESCRIPTION = 300


def schema() -> dict:
    properties = {}
    required = []
    for name, description in DESCRIPTIONS:
        if len(description) > MAX_DESCRIPTION:
            raise ValueError(name)
        properties[name] = {"type": "string", "description": description}
        required.append(name)
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


def js_round(value: float) -> int:
    """ECMAScript Math.round for a finite number."""
    return math.floor(value + 0.5)


def same(left: float, right: float) -> bool:
    return js_round(left * 100) == js_round(right * 100)


def readings(value: Any) -> list[float]:
    """Numbers the flow can read from one span. An ambiguous span can yield two."""
    text = "" if value is None else str(value)
    text = text.replace("\u00a0", " ").replace("\u202f", " ").replace(" ", "")
    text = re.sub(r"EUR|USD|GBP|CHF|€|\$|£", "", text)
    text = re.sub(r"[A-Za-z]", "", text)
    if text == "":
        return []
    negative = text[0] in ("-", "\u2212")
    if negative:
        text = text[1:]
    text = text.replace("'", "")
    if re.fullmatch(r"\d+(?:[.,]\d+)*", text) is None:
        return []
    found: list[float] = []

    def add(raw: str) -> None:
        number = float(raw)
        if not math.isfinite(number):
            return
        if negative:
            number = -number
        if number not in found:
            found.append(number)

    comma = text.rfind(",")
    dot = text.rfind(".")
    if comma != -1 and dot != -1:
        if comma > dot and re.fullmatch(r"\d{1,3}(?:\.\d{3})*,\d{1,2}", text):
            add(text.replace(".", "").replace(",", "."))
        elif dot > comma and re.fullmatch(r"\d{1,3}(?:,\d{3})*\.\d{1,2}", text):
            add(text.replace(",", ""))
        return found
    if comma != -1:
        if re.fullmatch(r"\d+,\d{1,2}", text):
            add(text.replace(",", "."))
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", text):
            add(text.replace(",", ""))
            if re.fullmatch(r"\d+,\d{3}", text):
                add(text.replace(",", "."))
        return found
    if dot != -1:
        if re.fullmatch(r"\d+\.\d{1,2}", text):
            add(text)
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", text):
            add(text.replace(".", ""))
            if re.fullmatch(r"\d+\.\d{3}", text):
                add(text)
        return found
    if re.fullmatch(r"\d+", text):
        add(text)
    return found


def _blank(value: Any) -> bool:
    return str("" if value is None else value).strip() == ""


def hold_for_person(subtotal: Any, tax: Any, total: Any) -> bool:
    """True when the flow's amount rules would send the document to a person.

    Amount still to pay is the same span as the total. The public list has
    one total. A warning does not call this function.
    """
    if _blank(total):
        return True
    net_list = readings(subtotal)
    tax_list = [] if _blank(tax) else readings(tax)
    total_list = readings(total)
    due_list = list(total_list)
    if (
        _blank(tax)
        and len(net_list) == 1
        and len(total_list) == 1
        and len(due_list) == 1
        and same(net_list[0], total_list[0])
        and same(due_list[0], total_list[0])
    ):
        tax_list = [0.0]
    wins = 0
    for net in net_list:
        for tax_value in tax_list:
            for total_value in total_list:
                for due in due_list:
                    if same(net + tax_value, total_value) and same(due, total_value):
                        wins += 1
    return wins != 1


def one_number(value: Any) -> Optional[float]:
    found = readings(value)
    if len(found) == 1:
        return found[0]
    return None


def _span(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    return text


def prediction(obj: dict) -> dict:
    """One document in the scorer's prediction file. Line items are left out."""
    source = obj or {}
    subtotal = source.get("subtotal")
    tax = source.get("tax")
    total = source.get("total_amount")
    return {
        "vendor_name": _span(source.get("vendor_name")),
        "invoice_number": _span(source.get("invoice_number")),
        "invoice_date": _span(source.get("invoice_date")),
        "due_date": _span(source.get("due_date")),
        "currency": _span(source.get("currency")),
        "subtotal": one_number(subtotal),
        "tax": one_number(tax),
        "total_amount": one_number(total),
        "document_type": _span(source.get("document_type")),
        "flagged": hold_for_person(subtotal, tax, total),
    }


def empty_got(got: Any) -> bool:
    if got is None:
        return True
    if isinstance(got, str) and got.strip() == "":
        return True
    return False


def header_counts(records: Sequence[dict]) -> dict:
    """Counts from one saved scorer file. A field the scorer skipped is not counted."""
    right = 0
    wrong = 0
    empty = 0
    scored = 0
    full = 0
    flag_right = 0
    flag_false = 0
    for record in records:
        fields = record["fields"]
        if record.get("fully_correct"):
            full += 1
        for name in HEADER_FIELDS:
            if name not in fields:
                continue
            item = fields[name]
            scored += 1
            if item["correct"]:
                right += 1
            elif empty_got(item.get("got")):
                empty += 1
            else:
                wrong += 1
        if "flag" in fields:
            if fields["flag"]["correct"]:
                flag_right += 1
            else:
                flag_false += 1
    return {
        "documents": len(records),
        "every_header_field_right": full,
        "header_fields_right": right,
        "header_fields_scored": scored,
        "wrong_answers": wrong,
        "empties": empty,
        "flags_right": flag_right,
        "flags_false": flag_false,
    }


def mcnemar_p(ours_only: int, lx_only: int) -> float:
    """Two-sided exact McNemar. p = min(1, 2 * sum_{i=0}^{min(b,c)} C(n,i) / 2^n)."""
    if ours_only < 0 or lx_only < 0:
        raise ValueError("negative discordant count")
    smaller = min(ours_only, lx_only)
    total = ours_only + lx_only
    if total == 0:
        return 1.0
    ways = sum(math.comb(total, i) for i in range(smaller + 1))
    return min(1.0, 2.0 * ways / (2**total))


def claim(ours: dict, lx: dict, ours_only: int, lx_only: int) -> str:
    """Better only at 3 points on header fields and a paired p under 0.05."""
    ours_scored = ours["header_fields_scored"]
    lx_scored = lx["header_fields_scored"]
    if ours_scored <= 0 or lx_scored <= 0 or ours_scored != lx_scored:
        return "about as good"
    margin = (ours["header_fields_right"] / ours_scored) - (
        lx["header_fields_right"] / lx_scored
    )
    p_value = mcnemar_p(ours_only, lx_only)
    if margin >= 0.03 and p_value < 0.05 and ours_only > lx_only:
        return "better than LangExtract"
    return "about as good"


def discordant(ours_records: Sequence[dict], lx_records: Sequence[dict]) -> tuple[int, int]:
    ours_by_id = {row["doc_id"]: row for row in ours_records}
    lx_by_id = {row["doc_id"]: row for row in lx_records}
    if set(ours_by_id) != set(lx_by_id):
        raise ValueError("the two score files do not list the same documents")
    ours_only = 0
    lx_only = 0
    for doc_id in sorted(ours_by_id):
        left = ours_by_id[doc_id]["fields"]
        right = lx_by_id[doc_id]["fields"]
        names = [name for name in HEADER_FIELDS if name in left or name in right]
        for name in names:
            if name not in left or name not in right:
                raise ValueError("a header field is missing from one score file")
            ours_right = bool(left[name]["correct"])
            lx_right = bool(right[name]["correct"])
            if ours_right and not lx_right:
                ours_only += 1
            elif lx_right and not ours_right:
                lx_only += 1
    return ours_only, lx_only


def _self_test() -> None:
    assert readings("1.234,56") == [1234.56]
    assert readings("1,234.56") == [1234.56]
    assert readings("10.00") == [10.0]
    assert readings("") == []
    assert readings("2.500,00") == [2500.0]
    assert readings("1,234") == [1234.0, 1.234]
    assert hold_for_person("100.00", "20.00", "120.00") is False
    assert hold_for_person("100.00", "20.00", "140.00") is True
    assert hold_for_person("1.234,56", "", "1.234,56") is False
    assert hold_for_person("1.234,56", "0,00", "1.234,56") is False
    assert hold_for_person("", "0", "0") is True
    assert hold_for_person("10", "0", "") is True
    assert one_number("1,234") is None
    assert one_number("1.234,56") == 1234.56
    assert mcnemar_p(0, 0) == 1.0
    tied = {"header_fields_right": 50, "header_fields_scored": 100}
    ahead = {"header_fields_right": 53, "header_fields_scored": 100}
    assert claim(tied, tied, 0, 0) == "about as good"
    assert claim(ahead, tied, 3, 0) == "about as good"
    assert len(DESCRIPTIONS) == 9
    for name, text in DESCRIPTIONS:
        assert 0 < len(text) <= MAX_DESCRIPTION
    built = schema()
    assert built["required"] == [name for name, _text in DESCRIPTIONS]


if __name__ == "__main__":
    _self_test()
    print("checks ok")
