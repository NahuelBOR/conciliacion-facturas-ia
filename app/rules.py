from collections import Counter
from decimal import Decimal
from difflib import SequenceMatcher

from .domain import (
    CRITICAL_HEADER,
    CRITICAL_LINE,
    HEADER,
    LINE,
    Document,
    ars,
    cents,
    fmt_decimal,
    get,
)

RULES_VERSION = "1.0"


def candidates(order: Document, invoice: Document, links: dict[int, int]) -> dict[int, list[int]]:
    used = set(links.values())
    groups = {}
    for invoice_index, row in enumerate(invoice.lines):
        if invoice_index in links or not get(row, "description"):
            continue
        ranked = []
        for order_index, expected in enumerate(order.lines):
            if order_index in used or not get(expected, "description"):
                continue
            score = SequenceMatcher(None, get(expected, "description"), get(row, "description")).ratio()
            if get(row, "unit") and get(expected, "unit") == get(row, "unit"):
                score += 0.15
            if score >= 0.35:
                ranked.append((-score, order_index))
        if ranked:
            groups[invoice_index] = [index for _, index in sorted(ranked)[:5]]
    return groups


def match_lines(order: Document, invoice: Document, confirmed: dict[int, int]) -> dict[int, int]:
    links = dict(confirmed)
    used = set(links.values())
    counts_order = Counter(get(row, "code") for row in order.lines)
    counts_invoice = Counter(get(row, "code") for row in invoice.lines)
    order_codes = {get(row, "code"): index for index, row in enumerate(order.lines)}
    for index, row in enumerate(invoice.lines):
        code = get(row, "code")
        if not code or index in links or counts_invoice[code] != 1 or counts_order[code] != 1:
            continue
        other = order_codes[code]
        if other not in used:
            links[index] = other
            used.add(other)
    possible = {}
    for index, row in enumerate(invoice.lines):
        description, unit = get(row, "description"), get(row, "unit")
        if index in links or not description or not unit:
            continue
        possible[index] = [
            other
            for other, expected in enumerate(order.lines)
            if other not in used
            and description == get(expected, "description")
            and unit == get(expected, "unit")
            and not (get(row, "code") and get(expected, "code") and get(row, "code") != get(expected, "code"))
        ]
    rivals = Counter(other for choices in possible.values() for other in choices)
    for index, choices in possible.items():
        if len(choices) == 1 and rivals[choices[0]] == 1:
            links[index] = choices[0]
    return links


def reconcile(
    docs: dict[str, Document],
    confirmed: dict[int, int] | None = None,
    duplicates: list[dict] | None = None,
    tolerance: int = 1,
    deferred: set[int] | None = None,
) -> dict:
    findings = []

    def finding(
        code,
        label,
        kind=None,
        line=None,
        key=None,
        expected=None,
        actual=None,
        delta=None,
        severity="difference",
        prior=None,
    ):
        findings.append(
            {
                "id": ":".join(str(value) for value in (code, kind, line, key, prior) if value is not None),
                "code": code,
                "label": label,
                "severity": severity,
                "kind": kind,
                "line": line,
                "key": key,
                "expected": expected,
                "actual": actual,
                "delta": delta,
                "prior": prior,
            }
        )

    def money(code, label, expected, actual, **context):
        if expected is not None and actual is not None and abs(actual - expected) > tolerance:
            finding(
                code,
                label,
                expected=ars(expected),
                actual=ars(actual),
                delta=ars(actual - expected),
                **context,
            )

    def check_fields(kind, fields, required, labels, index=None):
        for key, label in labels.items():
            item = fields.get(key)
            if key not in required:
                if item and item.issue:
                    finding("unverified", f"{label} · {item.issue}", kind, index, key, severity="review")
                continue
            if not item or item.value is None:
                message = item.issue if item else "Falta el dato"
                finding("missing", f"{label} · {message}", kind, index, key, severity="missing")
            elif item.issue:
                finding("unverified", f"{label} · {item.issue}", kind, index, key, severity="missing")

    for kind in ("order", "invoice"):
        doc = docs.get(kind)
        if doc is None:
            finding("document_missing", "Falta la extracción del documento", kind, severity="missing")
            continue
        required = [key for key in CRITICAL_HEADER if key != "order_ref" or kind == "invoice"]
        check_fields(kind, doc.header, required, HEADER)
        currency = get(doc.header, "currency")
        if currency and currency != "ARS":
            finding(
                "currency",
                "Moneda fuera del alcance (ARS)",
                kind,
                key="currency",
                expected="ARS",
                actual=currency,
                severity="review",
            )
        if not doc.lines:
            finding("lines_missing", "El documento no tiene renglones", kind, severity="missing")
        amounts = []
        for index, row in enumerate(doc.lines):
            check_fields(kind, row, CRITICAL_LINE, LINE, index)
            quantity, price, amount = (get(row, key) for key in ("quantity", "unit_price", "amount"))
            amounts.append(amount)
            if quantity is not None and price is not None:
                money(
                    "line_amount",
                    "El importe no coincide con cantidad × precio",
                    cents(Decimal(quantity) * Decimal(price)),
                    amount,
                    kind=kind,
                    line=index,
                    key="amount",
                )
        subtotal, tax, total = (get(doc.header, key) for key in ("subtotal", "tax", "total"))
        if amounts and all(amount is not None for amount in amounts):
            money(
                "line_sum",
                "El subtotal no coincide con la suma de renglones",
                sum(amounts),
                subtotal,
                kind=kind,
                key="subtotal",
            )
        if subtotal is not None and tax is not None:
            money(
                "document_total",
                "El total no coincide con subtotal más impuestos",
                subtotal + tax,
                total,
                kind=kind,
                key="total",
            )

    for duplicate in duplicates or []:
        reason = "PDF idéntico" if duplicate["reason"] == "hash" else "Mismo proveedor y número de factura"
        finding(
            "duplicate_" + duplicate["reason"],
            f"Posible duplicado · {reason}",
            "invoice",
            prior=duplicate["id"],
            severity="review",
        )

    links, choices, comparisons = {}, {}, []
    total_delta, subtotal_delta = None, None
    if "order" in docs and "invoice" in docs:
        order, invoice = docs["order"], docs["invoice"]
        for order_key, invoice_key, label in (
            ("supplier_id", "supplier_id", "El identificador de proveedor difiere"),
            ("number", "order_ref", "La referencia no corresponde a la orden"),
            ("currency", "currency", "Las monedas difieren"),
        ):
            expected, actual = get(order.header, order_key), get(invoice.header, invoice_key)
            if expected is not None and actual is not None and expected != actual:
                finding(
                    "header_mismatch", label, "invoice", key=invoice_key, expected=expected, actual=actual
                )
        same_currency = get(order.header, "currency") == get(invoice.header, "currency") == "ARS"
        if same_currency:
            deltas = {}
            for key in ("subtotal", "tax", "total"):
                expected, actual = get(order.header, key), get(invoice.header, key)
                money(
                    "header_amount",
                    f"{HEADER[key]} diferente entre documentos",
                    expected,
                    actual,
                    kind="invoice",
                    key=key,
                )
                deltas[key] = actual - expected if expected is not None and actual is not None else None
            total_delta, subtotal_delta = deltas["total"], deltas["subtotal"]

        confirmed = confirmed or {}
        links = match_lines(order, invoice, confirmed)
        for index in deferred or ():
            links.pop(index, None)
        choices = candidates(order, invoice, links)
        for index, row in enumerate(invoice.lines):
            if index not in links:
                finding(
                    "unlinked",
                    "Renglón de factura sin vínculo",
                    "invoice",
                    index,
                    key="description",
                    severity="review",
                )
                continue
            other = links[index]
            expected_row = order.lines[other]
            comparison = {"order": other, "invoice": index, "manual": index in confirmed, "values": []}
            for key in ("quantity", "unit", "unit_price", "amount"):
                expected, actual = get(expected_row, key), get(row, key)
                if key == "amount":
                    delta = actual - expected if None not in (expected, actual) and same_currency else None
                    if same_currency:
                        money(
                            "line_mismatch",
                            "Importe del renglón diferente",
                            expected,
                            actual,
                            kind="invoice",
                            line=index,
                            key=key,
                        )
                    rendered = [
                        ars(value)
                        if same_currency
                        else (str(value) + " centavos" if value is not None else "—")
                        for value in (expected, actual, delta)
                    ]
                elif key == "unit":
                    if expected and actual and expected != actual:
                        finding(
                            "line_mismatch", "Unidad incompatible", "invoice", index, key, expected, actual
                        )
                    rendered = [
                        expected,
                        actual,
                        "Distinta" if expected and actual and expected != actual else "—",
                    ]
                else:
                    delta = Decimal(actual) - Decimal(expected) if None not in (expected, actual) else None
                    if key == "unit_price" and not same_currency:
                        delta = None
                    limit = Decimal(tolerance).scaleb(-2) if key == "unit_price" else Decimal(0)
                    rendered = [
                        fmt_decimal(Decimal(value)) if value is not None else "—"
                        for value in (expected, actual, delta)
                    ]
                    if delta is not None and abs(delta) > limit:
                        label = "Precio unitario diferente"
                        if key == "quantity":
                            label = "Cantidad cobrada de más" if delta > 0 else "Cantidad faltante"
                        finding("line_mismatch", label, "invoice", index, key, *rendered)
                comparison["values"].append(
                    {"label": LINE[key], "key": key, **dict(zip(("expected", "actual", "delta"), rendered))}
                )
            comparisons.append(comparison)
        for index in set(range(len(order.lines))) - set(links.values()):
            finding(
                "unbilled",
                "Renglón de orden sin vínculo",
                "order",
                index,
                key="description",
                severity="review",
            )

    findings.sort(key=lambda item: {"difference": 0, "missing": 1, "review": 2}[item["severity"]])
    result = (
        "insufficient"
        if any(item["severity"] == "missing" for item in findings)
        else ("differences" if findings else "compatible")
    )
    return {
        "result": result,
        "findings": findings,
        "links": links,
        "candidates": choices,
        "comparisons": comparisons,
        "total_delta": total_delta,
        "subtotal_delta": subtotal_delta,
    }
