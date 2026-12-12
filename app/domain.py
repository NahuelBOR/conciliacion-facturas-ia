import re
import unicodedata
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["order", "invoice"]
KINDS = ("order", "invoice")
SCHEMA_VERSION = "1"
CENT = Decimal("0.01")

HEADER = {
    "number": "Número",
    "date": "Fecha",
    "supplier_id": "Identificador del proveedor",
    "supplier": "Proveedor",
    "order_ref": "Referencia de orden",
    "currency": "Moneda",
    "subtotal": "Subtotal",
    "tax": "Impuestos",
    "total": "Total",
}
LINE = {
    "number": "N.º de renglón",
    "code": "Código",
    "description": "Descripción",
    "quantity": "Cantidad",
    "unit": "Unidad",
    "unit_price": "Precio unitario",
    "amount": "Importe",
}
MONEY = {"subtotal", "tax", "total", "amount"}
MEASURES = MONEY | {"quantity", "unit_price"}
CRITICAL_HEADER = tuple(HEADER)
CRITICAL_LINE = ("description", "quantity", "unit", "unit_price", "amount")


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    raw: str = Field(min_length=1, max_length=500)
    page: int | None = Field(default=None, ge=1, le=3)
    quote: str | None = Field(default=None, min_length=1, max_length=1000)


class Observed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Header(Observed):
    number: Source | None = None
    date: Source | None = None
    supplier_id: Source | None = None
    supplier: Source | None = None
    order_ref: Source | None = None
    currency: Source | None = None
    subtotal: Source | None = None
    tax: Source | None = None
    total: Source | None = None


class Line(Observed):
    number: Source | None = None
    code: Source | None = None
    description: Source | None = None
    quantity: Source | None = None
    unit: Source | None = None
    unit_price: Source | None = None
    amount: Source | None = None


class Extraction(Observed):
    kind: Kind
    header: Header
    lines: list[Line] = Field(max_length=120)


class Datum(BaseModel):
    raw: str
    value: str | int | None = None
    page: int | None = None
    quote: str | None = None
    issue: str | None = None
    manual: bool = False


class Document(BaseModel):
    kind: Kind
    header: dict[str, Datum | None]
    lines: list[dict[str, Datum | None]]


def spaces(value: str) -> str:
    return " ".join(value.split())


def words(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().upper()
    return spaces(re.sub(r"[^A-Z0-9]+", " ", plain))


def identifier(value: str) -> str:
    return words(value).replace(" ", "")


def parse_decimal(raw: str, manual: bool = False) -> Decimal:
    value = re.sub(r"^(?:ARS|\$)\s*", "", raw.strip().upper()).replace("−", "-")
    value = re.sub(r"[\u00a0\u202f]", " ", value).strip()
    if " " in value:
        if not re.fullmatch(r"[+-]?\d{1,3}(?: \d{3})+(?:[,.]\d+)?", value):
            raise ValueError("Formato numérico inválido")
        value = value.replace(" ", "").replace(",", ".")
    elif "," in value and "." in value:
        decimal_sep = "," if value.rfind(",") > value.rfind(".") else "."
        thousands = "." if decimal_sep == "," else ","
        pattern = rf"[+-]?\d{{1,3}}(?:{re.escape(thousands)}\d{{3}})+{re.escape(decimal_sep)}\d+"
        if not re.fullmatch(pattern, value):
            raise ValueError("Formato numérico inválido")
        value = value.replace(thousands, "").replace(decimal_sep, ".")
    else:
        sep = "," if "," in value else "."
        count = value.count(sep)
        if count > 1:
            if not re.fullmatch(rf"[+-]?\d{{1,3}}(?:{re.escape(sep)}\d{{3}})+", value):
                raise ValueError("Formato numérico inválido")
            value = value.replace(sep, "")
        elif count == 1:
            before, after = value.split(sep)
            if len(after) == 3 and 1 <= len(before.lstrip("+-")) <= 3 and before.lstrip("+-") != "0":
                if not manual or sep != ".":
                    raise ValueError("Separador numérico ambiguo")
            value = value.replace(sep, ".")
    if not re.fullmatch(r"[+-]?\d{1,14}(?:\.\d{1,8})?", value):
        raise ValueError("Formato numérico inválido")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Formato numérico inválido") from exc


def cents(amount: Decimal) -> int:
    return int(amount.quantize(CENT, rounding=ROUND_HALF_UP) * 100)


def normalize(key: str, raw: str, manual: bool = False) -> str | int:
    raw = spaces(raw)
    if not raw:
        raise ValueError("Sin valor")
    if key in MEASURES:
        amount = parse_decimal(raw, manual)
        return cents(amount) if key in MONEY else format(amount, "f")
    if key in {"supplier_id", "order_ref", "number", "code"}:
        if ident := identifier(raw):
            return ident
        raise ValueError("Identificador inválido")
    if key == "date":
        for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
            try:
                return datetime.strptime(raw, pattern).date().isoformat()
            except ValueError:
                continue
        raise ValueError("Fecha inválida")
    if key == "currency":
        token = words(raw)
        return {"PESOS": "ARS", "PESOS ARGENTINOS": "ARS", "DOLAR": "USD", "DOLARES": "USD"}.get(
            token, token or raw
        )
    if key == "unit":
        token = words(raw)
        aliases = {
            "U": "UN",
            "UND": "UN",
            "UNIDAD": "UN",
            "UNIDADES": "UN",
            "KILO": "KG",
            "KILOGRAMO": "KG",
            "KILOGRAMOS": "KG",
            "LITRO": "L",
            "LITROS": "L",
            "LT": "L",
        }
        if token:
            return aliases.get(token, token)
        raise ValueError("Unidad inválida")
    if key == "description":
        if desc := words(raw):
            return desc
        raise ValueError("Descripción inválida")
    return raw


def datum(key: str, source: Source | None, pages: list[str], manual: bool = False) -> Datum | None:
    if source is None or not source.raw.strip():
        return None
    item = Datum(raw=source.raw, page=source.page, quote=source.quote, manual=manual)
    try:
        item.value = normalize(key, source.raw, manual)
    except ValueError as exc:
        item.issue = str(exc)
    if not manual and (
        not item.page
        or item.page > len(pages)
        or not item.quote
        or not spaces(item.quote)
        or spaces(item.quote) not in spaces(pages[item.page - 1])
        or spaces(item.raw) not in spaces(item.quote)
    ):
        item.issue = " · ".join(filter(None, (item.issue, "Evidencia sin verificar")))
    return item


def prepare(extraction: Extraction, pages: list[str], manual: bool = False) -> Document:
    return Document(
        kind=extraction.kind,
        header={key: datum(key, getattr(extraction.header, key), pages, manual) for key in HEADER},
        lines=[
            {key: datum(key, getattr(line, key), pages, manual) for key in LINE} for line in extraction.lines
        ],
    )


def get(fields: dict[str, Datum | None], key: str) -> str | int | None:
    item = fields.get(key)
    return item.value if item else None


def fmt_decimal(value: Decimal) -> str:
    return format(value, ",f").translate(str.maketrans(".,", ",."))


def ars(value: int | None) -> str:
    return "—" if value is None else f"ARS {fmt_decimal(Decimal(value).scaleb(-2))}"


def local_date(value: str | None) -> str:
    return date.fromisoformat(value).strftime("%d/%m/%Y") if value else "—"
