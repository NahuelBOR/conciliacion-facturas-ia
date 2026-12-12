import json
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.domain import HEADER, LINE

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "corpus"


def cash(value, variant):
    text = f"{Decimal(value):,.2f}"
    if variant == 0:
        return text.translate(str.maketrans(".,", ",."))
    if variant == 2:
        return text.translate(str.maketrans(".,", ", "))
    return text


def item(code, desc, quantity, unit, price):
    return {
        "code": code,
        "description": desc,
        "quantity": quantity,
        "unit": unit,
        "unit_price": price,
        "amount": quantity * price,
    }


def header(number, index):
    return {
        "number": number,
        "date": f"{1 + index % 27:02d}/12/2026",
        "supplier_id": f"PX-{210 + index % 6}",
        "supplier": [
            "Suministros Delta Ficción",
            "Compras Horizonte Ficción",
            "Talleres Mistral Ficción",
            "Componentes Álamo Ficción",
            "Logística Junco Ficción",
            "Insumos Sur Ficción",
        ][index % 6],
        "currency": "ARS",
        "order_ref": None,
    }


def totals(head, rows):
    head["subtotal"] = sum(row["amount"] for row in rows)
    head["tax"] = head["subtotal"] * Decimal("0.21")
    head["total"] = head["subtotal"] + head["tax"]


def write_pdf(path, kind, head, rows, variant, two_pages=False, broken=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if broken == "damaged":
        path.write_bytes(b"%PDF-1.7\nDocumento sintetico incompleto\n")
        return None
    width, height = A4
    pdf = canvas.Canvas(str(path), pagesize=A4, invariant=True)
    title = "ORDEN DE COMPRA" if kind == "order" else "FACTURA"
    accent = colors.HexColor(["#24466d", "#13665e", "#594465"][variant])
    extracted = {"kind": kind, "header": {}, "lines": []}
    page = 1

    def font(size=11, bold=False, color="#172033"):
        pdf.setFillColor(colors.HexColor(color))
        pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)

    def page_start():
        pdf.setFillColor(accent)
        pdf.rect(0, height - 132, width, 132, fill=1, stroke=0)
        font(22, True, "#FFFFFF")
        pdf.drawString(42, height - 67, title)
        font(10, False, "#FFFFFF")
        pdf.drawString(42, height - 93, "DOCUMENTO SINTÉTICO · USO DE DEMOSTRACIÓN")
        font(9, False, "#475569")
        pdf.drawString(42, 42, "Documento ficticio sin validez fiscal")
        pdf.drawRightString(width - 42, 42, f"Página {page} de {2 if two_pages else 1}")

    def pair(container, key, label, raw, x, y):
        if raw is None:
            return
        if key in {"subtotal", "tax", "total", "unit_price", "amount"}:
            raw = cash(raw, variant)
        raw = str(raw)
        fragment = f"{label}: {raw}" if label else raw
        pdf.drawString(x, y, fragment)
        container[key] = {"raw": raw, "page": page, "quote": fragment}

    if broken == "blank":
        pdf.setFillColor(accent)
        pdf.rect(42, height - 165, 180, 95, fill=1, stroke=0)
        pdf.save()
        return None

    page_start()
    font()
    extracted_head = extracted["header"]
    labels = [
        ("number", ("N.º", "Comprobante", "Número")[variant]),
        ("date", "Fecha de emisión"),
        ("supplier", "Proveedor"),
        ("supplier_id", ("ID proveedor", "Identificación fiscal", "Registro proveedor")[variant]),
        ("order_ref", ("Orden asociada", "Referencia OC", "Pedido vinculado")[variant]),
        ("currency", "Moneda"),
    ]
    for position, (key, label) in enumerate(labels):
        x = 42 if variant == 0 or position % 2 == 0 else 315
        step = position if variant == 0 else position // 2
        pair(extracted_head, key, label, head[key], x, height - 169 - step * 22)

    row_y = height - (325 if variant == 0 else 260)
    if two_pages:
        font(11, True)
        pdf.drawString(42, row_y, "Los renglones y los importes se detallan en la página siguiente.")
        pdf.showPage()
        page = 2
        page_start()
        row_y = height - 180

    font(11, True)
    pdf.drawString(42, row_y, "DETALLE")
    row_y -= 23
    if variant < 2:
        x_values = [44, 72, 139, 321, 365, 421, 498]
        pdf.setFillColor(accent)
        pdf.rect(40, row_y - 7, width - 80, 21, fill=1, stroke=0)
        font(9, True, "#FFFFFF")
        for x, label in zip(
            x_values, ("N.º", "Código", "Descripción", "Cantidad", "Unidad", "P. unitario", "Importe")
        ):
            pdf.drawString(x, row_y, label)
        row_y -= 23
        for number, row in enumerate(rows, 1):
            pdf.setFillColor(colors.HexColor("#eef3f7"))
            pdf.rect(40, row_y - 7, width - 80, 20, fill=1, stroke=0)
            font(9)
            source = {}
            for x, key in zip(x_values, LINE):
                pair(source, key, "", number if key == "number" else row[key], x, row_y)
            extracted["lines"].append(source)
            row_y -= 22
    else:
        for number, row in enumerate(rows, 1):
            source = {}
            pdf.setFillColor(colors.HexColor("#f0edf5"))
            pdf.roundRect(40, row_y - 61, width - 80, 79, 6, fill=1, stroke=0)
            font(10, True)
            pair(source, "description", "", row["description"], 57, row_y)
            font(9)
            for x, key, label in (
                (57, "number", "Línea"),
                (140, "code", "Código"),
                (298, "unit", "Unidad"),
                (424, "quantity", "Cantidad"),
            ):
                pair(source, key, label, number if key == "number" else row[key], x, row_y - 22)
            pair(source, "unit_price", "Precio unitario", row["unit_price"], 57, row_y - 44)
            pair(source, "amount", "Importe", row["amount"], 298, row_y - 44)
            extracted["lines"].append(source)
            row_y -= 88
    font(11, True)
    subtotal_y = min(row_y - 20, 228)
    for pos, key in enumerate(("subtotal", "tax", "total")):
        pair(extracted_head, key, HEADER[key], head[key], 340, subtotal_y - pos * 25)
    pdf.save()
    if broken == "encrypted":
        writer = PdfWriter(clone_from=PdfReader(path))
        writer.encrypt("clave-de-prueba")
        with path.open("wb") as stream:
            writer.write(stream)
        return None
    return extracted


SCENARIOS = {
    "adjust": [
        "over_demo",
        "exact",
        "exact",
        "abbrev",
        "reordered",
        "price",
        "bad_total",
        "bad_subtotal",
        "duplicate_hash",
        "ambiguous",
        "missing_ref",
        "encrypted",
    ],
    "holdout": [
        "exact",
        "exact",
        "exact",
        "exact",
        "abbrev",
        "reordered",
        "abbrev",
        "reordered",
        "quantity",
        "price",
        "unit",
        "quantity",
        "bad_total",
        "bad_subtotal",
        "bad_tax",
        "bad_line",
        "duplicate_hash",
        "duplicate_id",
        "missing_ref",
        "ambiguous",
        "supplier",
        "currency",
        "blank",
        "damaged",
    ],
}
EXPECT = {
    "over_demo": ("differences", ["header_amount", "unlinked", "unbilled"]),
    "exact": ("compatible", []),
    "abbrev": ("differences", ["unlinked", "unbilled"]),
    "reordered": ("compatible", []),
    "quantity": ("differences", ["header_amount", "line_mismatch"]),
    "price": ("differences", ["header_amount", "line_mismatch"]),
    "unit": ("differences", ["line_mismatch"]),
    "bad_total": ("differences", ["header_amount", "document_total"]),
    "bad_subtotal": ("differences", ["header_amount", "line_sum", "document_total"]),
    "bad_tax": ("differences", ["header_amount", "document_total"]),
    "bad_line": ("differences", ["line_amount", "line_sum", "line_mismatch"]),
    "duplicate_hash": ("differences", ["duplicate_hash", "duplicate_identity"]),
    "duplicate_id": ("differences", ["duplicate_identity"]),
    "missing_ref": ("insufficient", ["missing"]),
    "ambiguous": ("differences", ["unlinked", "unbilled"]),
    "supplier": ("differences", ["header_mismatch"]),
    "currency": ("differences", ["currency", "header_mismatch"]),
    "blank": ("insufficient", ["document_missing"]),
    "encrypted": ("insufficient", ["document_missing"]),
    "damaged": ("insufficient", ["document_missing"]),
}


def generate_case(identifier, split, scenario, index):
    folder = OUT / identifier
    variant = index % 3
    two_pages = index % 5 == 0
    order_number = "OC-0042" if scenario == "over_demo" else f"OC-{300 + index:04}"
    ohead = header(order_number, index)
    ihead = header(f"A-0004-{420 + index:08}", index)
    ihead["order_ref"] = order_number
    if scenario == "over_demo":
        order = [item(None, "Filtro industrial de aceite", 10, "UN", 5000)]
    elif scenario == "ambiguous":
        order = [
            item(None, "Junta plana industrial", 10, "UN", 800),
            item(None, "Junta plana reforzada", 10, "UN", 800),
        ]
    else:
        order = [
            item("FX-18", "Filtro industrial de aceite", 10, "UN", 5000),
            item("GX-24", "Guante resistente al corte", 4, "PAR", Decimal("2400.65")),
        ]
    invoice = deepcopy(order)
    mapping = {str(i): i for i in range(len(order))}
    confirmed = {}
    if scenario in {"over_demo", "abbrev"}:
        order[0]["code"] = invoice[0]["code"] = None
        invoice[0]["description"] = "Filt. ind. aceite"
        confirmed[0] = mapping.pop("0")
    if scenario in {"quantity", "over_demo"}:
        invoice[0]["quantity"] += 2
    if scenario == "price":
        invoice[0]["unit_price"] += Decimal("125.37")
    if scenario == "unit":
        invoice[0]["unit"] = "CAJA"
    if scenario == "reordered":
        invoice.reverse()
        mapping = {"0": 1, "1": 0}
        order[0]["code"] = invoice[1]["code"] = None
    if scenario == "ambiguous":
        invoice[0]["description"] = "Junta plana"
        invoice[1]["description"] = "Junta plana"
        mapping = {}
    if scenario == "missing_ref":
        ihead["order_ref"] = None
    if scenario == "supplier":
        ihead.update(supplier_id="PX-999", supplier="Otro proveedor ficticio")
    if scenario == "currency":
        ihead["currency"] = "USD"
    for row in invoice:
        row["amount"] = row["quantity"] * row["unit_price"]
    totals(ohead, order)
    totals(ihead, invoice)
    if scenario == "bad_total":
        ihead["total"] += 300
    if scenario == "bad_tax":
        ihead["tax"] += 500
    if scenario == "bad_subtotal":
        ihead["subtotal"] += 1000
    if scenario == "bad_line":
        invoice[0]["amount"] += 800
    broken = scenario if scenario in {"blank", "damaged", "encrypted"} else None
    if broken:
        mapping = {}

    order_ground = write_pdf(folder / "orden.pdf", "order", ohead, order, variant)
    invoice_ground = write_pdf(
        folder / "factura.pdf",
        "invoice",
        ihead,
        invoice,
        (variant + 1) % 3,
        two_pages=two_pages,
        broken=broken,
    )
    previous = None
    if scenario.startswith("duplicate"):
        previous_variant = (variant + 1) % 3 if scenario == "duplicate_hash" else (variant + 2) % 3
        previous = write_pdf(
            folder / "factura-previa.pdf", "invoice", ihead, invoice, previous_variant, two_pages=two_pages
        )
    result, codes = EXPECT[scenario]
    return {
        "id": identifier,
        "split": split,
        "scenario": scenario,
        "critical": scenario not in {"exact", "abbrev", "reordered"},
        "documents": {"order": order_ground, "invoice": invoice_ground},
        "previous": previous,
        "hashes": {path.name: sha256(path.read_bytes()).hexdigest() for path in sorted(folder.glob("*.pdf"))},
        "expected": {
            "result": result,
            "codes": codes,
            "links": mapping,
            "suggestions": confirmed,
            "valid_documents": not broken,
            "delta_before_tax": 1000000 if scenario == "over_demo" else None,
        },
    }


def main():
    entries = []
    for split, scenarios in SCENARIOS.items():
        for number, scenario in enumerate(scenarios, 1):
            sequence = len(entries)
            entries.append(generate_case(f"{split}-{number:02}", split, scenario, sequence))
    (OUT / "ground-truth.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"{len(entries)} casos en {OUT}")


if __name__ == "__main__":
    main()
