import csv
import json
from contextlib import asynccontextmanager
from datetime import datetime
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from threading import Lock
from typing import Annotated
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pypdfium2 as pdfium
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from filelock import FileLock
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import services
from .domain import HEADER, LINE, Kind, ars, get, local_date, words
from .openrouter import Router
from .pdf import MAX_BYTES
from .settings import ROOT, Settings
from .store import Conflict, Store, decode, encode, now
from .worker import Worker

RESULT = {"compatible": "Compatible", "differences": "Con diferencias", "insufficient": "Datos insuficientes"}
REVIEW = {"pending": "Pendiente", "confirmed": "Confirmada", "rejected": "Rechazada"}
STATUS = {"pending": "Pendiente", "running": "Procesando", "ready": "Listo", "error": "Error recuperable"}
KIND = services.KIND_LABEL
TEMPLATE_ROOT = ROOT / "app" / "templates"
render_lock = Lock()


def local_time(value):
    if not value:
        return "—"
    dt = datetime.fromisoformat(value)
    try:
        tz = ZoneInfo("America/Argentina/Buenos_Aires")
    except ZoneInfoNotFoundError:
        return dt.strftime("%d/%m/%Y %H:%M UTC")
    return dt.astimezone(tz).strftime("%d/%m/%Y %H:%M")


def byte_size(value):
    return (
        f"{value / 1048576:.2f} MB".replace(".", ",")
        if value >= 1048576
        else f"{value / 1024:.1f} KB".replace(".", ",")
    )


def safe_csv(value):
    if isinstance(value, str) and value.lstrip()[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def name_of(name):
    return Path((name or "archivo.pdf").replace("\\", "/")).name[:180] or "archivo.pdf"


async def upload_content(file):
    if file is None or not file.filename:
        raise Conflict("Seleccioná un archivo PDF.")
    name = name_of(file.filename)
    try:
        contents = await file.read(MAX_BYTES + 1)
    finally:
        await file.close()
    if len(contents) > MAX_BYTES:
        raise Conflict("El PDF supera los 5 MB.")
    if not contents:
        raise Conflict("El archivo está vacío.")
    return name, contents


def list_cases(store, filters):
    with store.tx() as db:
        cases = db.execute("SELECT * FROM cases ORDER BY id DESC").fetchall()
        rows = []
        for case in cases:
            _, extracted = store.case_data(db, case["id"])
            invoice = extracted["invoice"].header if "invoice" in extracted else {}
            order = extracted["order"].header if "order" in extracted else {}
            report = decode(case["report"], {})
            row = {
                "id": case["id"],
                "invoice": raw_value(invoice, "number"),
                "order": raw_value(order, "number"),
                "supplier": raw_value(invoice, "supplier") or raw_value(order, "supplier"),
                "date": get(invoice, "date"),
                "currency": get(invoice, "currency"),
                "invoice_total": get(invoice, "total"),
                "order_total": get(order, "total"),
                "mode": case["mode"],
                "status": case["status"],
                "review": case["review"],
                "delta": report.get("total_delta"),
                "result": report.get("result"),
                "findings": report.get("findings", []),
            }
            if filters.get("supplier") and words(filters["supplier"]) not in words(row["supplier"] or ""):
                continue
            if filters.get("from") and (not row["date"] or row["date"] < filters["from"]):
                continue
            if filters.get("to") and (not row["date"] or row["date"] > filters["to"]):
                continue
            if filters.get("result") and row["result"] != filters["result"]:
                continue
            if filters.get("review") and row["review"] != filters["review"]:
                continue
            if filters.get("status") and row["status"] != filters["status"]:
                continue
            rows.append(row)
    return rows


def raw_value(fields, key):
    return fields[key].raw if fields.get(key) else None


def money(value, currency):
    if value is None:
        return "—"
    return ars(value).replace("ARS", currency or "Moneda s/d", 1)


def create_app(settings=None, transport=None):
    settings = settings or Settings.load()
    store = Store(settings.data_dir, settings.tolerance)
    router = Router(store, settings.api_key, settings.model, transport)
    worker = Worker(store, router)

    @asynccontextmanager
    async def lifespan(_):
        with FileLock(str(store.root / "worker.lock"), timeout=0):
            worker.start()
            try:
                yield
            finally:
                worker.close()

    app = FastAPI(title="Conciliación de facturas", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.store = store
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver", "[::1]"])
    app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
    templates = Jinja2Templates(directory=TEMPLATE_ROOT)
    templates.env.globals.update(
        result_labels=RESULT,
        review_labels=REVIEW,
        status_labels=STATUS,
        kind_labels=KIND,
        ars=ars,
        money=money,
        local_date=local_date,
        local_time=local_time,
        byte_size=byte_size,
        raw_value=raw_value,
        get=get,
        header_fields=HEADER,
        line_fields=LINE,
        examples=services.EXAMPLES,
    )

    @app.middleware("http")
    async def browser_guard(request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return HTMLResponse("La solicitud debe originarse en la aplicación local.", status_code=403)
            length = request.headers.get("content-length")
            if length and length.isdecimal() and int(length) > 2 * MAX_BYTES + 131072:
                return HTMLResponse("Los archivos superan el tamaño máximo permitido.", status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    def render(request, template, status=200, **context):
        return templates.TemplateResponse(
            request=request,
            name=template,
            context={
                "router_enabled": bool(settings.api_key),
                "response_status": status,
                "model": settings.model,
                **context,
            },
            status_code=status,
        )

    def lookup(db, case_id):
        case = store.case(db, case_id)
        if not case:
            raise HTTPException(404, "El caso no existe.")
        return case

    def filters_for(request):
        return {
            key: request.query_params.get(key, "").strip()
            for key in ("supplier", "from", "to", "result", "review", "status")
        }

    @app.get("/", response_class=HTMLResponse)
    def inbox(request: Request):
        filters = filters_for(request)
        rows = list_cases(store, filters)
        return render(
            request,
            "inbox.html",
            active="inbox",
            rows=rows,
            filters=filters,
            export_query=urlencode({key: val for key, val in filters.items() if val}),
            counts={
                "total": len(rows),
                "pending": sum(row["review"] == "pending" for row in rows),
                "issues": sum(row["result"] in {"differences", "insufficient"} for row in rows),
                "closed": sum(row["review"] != "pending" for row in rows),
            },
        )

    @app.get("/casos.csv")
    def export_csv(request: Request):
        csvfile = StringIO(newline="")
        writer = csv.writer(csvfile)
        writer.writerow(
            [
                "ID",
                "Proveedor",
                "Factura",
                "Orden",
                "Fecha",
                "Moneda",
                "Total factura",
                "Total orden",
                "Diferencia",
                "Resultado",
                "Motivos",
                "Revisión",
                "Procesamiento",
            ]
        )
        for row in list_cases(store, filters_for(request)):
            values = [
                row["id"],
                row["supplier"],
                row["invoice"],
                row["order"],
                row["date"],
                row["currency"],
                money(row["invoice_total"], row["currency"]),
                money(row["order_total"], row["currency"]),
                ars(row["delta"]),
                RESULT.get(row["result"]),
                " · ".join(item["label"] for item in row["findings"]),
                REVIEW[row["review"]],
                STATUS[row["status"]],
            ]
            writer.writerow([safe_csv(value) for value in values])
        return Response(
            "\ufeff" + csvfile.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=conciliaciones.csv"},
        )

    @app.get("/casos/nuevo", response_class=HTMLResponse)
    def new_case(request: Request):
        return render(request, "new.html", active="inbox", errors={})

    @app.post("/casos")
    async def create_case(
        request: Request,
        order: Annotated[UploadFile | None, File()] = None,
        invoice: Annotated[UploadFile | None, File()] = None,
        synthetic: str = Form(""),
    ):
        uploads, errors = {}, {}
        for kind, file in (("order", order), ("invoice", invoice)):
            try:
                uploads[kind] = await upload_content(file)
            except Conflict as exc:
                errors[kind] = str(exc)
        if errors:
            return render(request, "new.html", 422, active="inbox", errors=errors)
        case_id = store.create(uploads, "live" if synthetic == "yes" else "manual", settings.reviewer)
        worker.wake.set()
        return RedirectResponse(f"/casos/{case_id}", status_code=303)

    @app.post("/ejemplos")
    def example(example_id: str = Form("adjust-01")):
        try:
            case_id = services.load_example(store, example_id, settings.reviewer)
        except Conflict as exc:
            raise HTTPException(422, str(exc)) from exc
        return RedirectResponse(f"/casos/{case_id}", status_code=303)

    def detail_view(request, case_id, kind=None, page=1, message=None, http_status=200):
        with store.tx() as db:
            case = lookup(db, case_id)
            docs, extracts = store.case_data(db, case_id)
            report = decode(case["report"], {})
            events = [
                dict(row) | {"detail": decode(row["detail"])}
                for row in db.execute("SELECT * FROM events WHERE case_id=? ORDER BY id DESC", (case_id,))
            ]
        kind = kind or ("invoice" if "invoice" in docs else "order")
        page_texts = {doc_kind: decode(doc["pages"], []) for doc_kind, doc in docs.items()}
        docs = {
            doc_kind: dict(doc) | {"page_count": len(page_texts[doc_kind]) or 1}
            for doc_kind, doc in docs.items()
        }
        pages = page_texts.get(kind, [])
        page = max(1, min(page, len(pages) or 1))
        return render(
            request,
            "detail.html",
            http_status,
            active="inbox",
            case=case,
            docs=docs,
            extracts=extracts,
            report=report,
            events=events,
            view_kind=kind,
            page=page,
            page_count=len(pages) or 1,
            page_text=pages[page - 1] if pages else None,
            page_texts=page_texts,
            message=message,
            suggestions=decode(case["suggestions"]),
            exceptions=decode(case["exceptions"]),
            confirmed=decode(case["confirmed"]),
            deferred=decode(case["deferred"]),
            busy=case["status"] in ("pending", "running"),
        )

    @app.get("/casos/{case_id}", response_class=HTMLResponse)
    def detail(request: Request, case_id: int, doc: Kind | None = None, page: int = 1, change: str = ""):
        messages = {
            "saved": "Se guardó el cambio.",
            "queued": "Acción en cola.",
            "closed": "Se registró la decisión.",
        }
        return detail_view(request, case_id, doc, page, messages.get(change))

    @app.get("/casos/{case_id}/estado")
    def status(case_id: int):
        with store.tx() as db:
            case = lookup(db, case_id)
            return JSONResponse(
                {
                    "status": case["status"],
                    "label": STATUS[case["status"]],
                    "stage": case["stage"],
                    "version": case["version"],
                },
                headers={"Cache-Control": "no-store"},
            )

    def document_for(case_id, kind):
        with store.tx() as db:
            lookup(db, case_id)
            doc = store.documents(db, case_id).get(kind)
            if not doc:
                raise HTTPException(404, "Documento inexistente.")
            return doc

    @app.get("/casos/{case_id}/documentos/{kind}/original")
    def download(case_id: int, kind: Kind):
        doc = document_for(case_id, kind)
        return FileResponse(store.pdf_path(doc), filename=doc["name"], media_type="application/pdf")

    @app.get("/casos/{case_id}/documentos/{kind}/paginas/{page}.png")
    def preview(case_id: int, kind: Kind, page: int, rev: str = ""):
        if not 1 <= page <= 3:
            raise HTTPException(404)
        doc = document_for(case_id, kind)
        if rev and rev != doc["hash"]:
            raise HTTPException(404)
        try:
            with render_lock, pdfium.PdfDocument(store.pdf_path(doc)) as pdf:
                if page > len(pdf):
                    raise HTTPException(404)
                sheet = pdf[page - 1]
                try:
                    scale = min(2.0, 1500 / max(sheet.get_size()))
                    bitmap = sheet.render(scale=scale)
                    stream = BytesIO()
                    try:
                        bitmap.to_pil().save(stream, format="PNG")
                    finally:
                        bitmap.close()
                finally:
                    sheet.close()
                return Response(
                    stream.getvalue(),
                    media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600" if rev else "no-cache"},
                )
        except (pdfium.PdfiumError, OSError, ValueError, ZeroDivisionError) as exc:
            raise HTTPException(422, "No se pudo mostrar la página.") from exc

    @app.get("/casos/{case_id}/editar/{kind}", response_class=HTMLResponse)
    def edit(request: Request, case_id: int, kind: Kind):
        return edit_view(request, case_id, kind)

    def edit_view(request, case_id, kind, message=None, form=None):
        with store.tx() as db:
            case = lookup(db, case_id)
            _, extracts = store.case_data(db, case_id)
        doc = extracts.get(kind)
        rows = (
            [{key: raw_value(row, key) or "" for key in LINE} for row in doc.lines]
            if doc and doc.lines
            else [dict.fromkeys(LINE, "")]
        )
        head = {key: raw_value(doc.header, key) or "" for key in HEADER} if doc else dict.fromkeys(HEADER, "")
        deleted = set()
        if form:
            head = {key: form.get(f"h_{key}", "") for key in HEADER}
            indices = sorted(
                {
                    int(part[1])
                    for field in form
                    if (part := field.split("_", 2))[0] == "r"
                    and len(part) == 3
                    and part[1].isdigit()
                    and int(part[1]) < 120
                }
            )
            if indices:
                rows = [{key: form.get(f"r_{idx}_{key}", "") for key in LINE} for idx in indices]
                deleted = {index for index, idx in enumerate(indices) if form.get(f"r_{idx}_delete") == "yes"}
        return render(
            request,
            "edit.html",
            422 if message else 200,
            active="inbox",
            case=case,
            kind=kind,
            rows=rows,
            head=head,
            message=message,
            deleted=deleted,
            reason=form.get("reason", "") if form else "",
            extracted=doc,
        )

    @app.post("/casos/{case_id}/editar/{kind}")
    async def save_edit(
        request: Request,
        case_id: int,
        kind: Kind,
        version: int = Form(),
        reason: str = Form("", max_length=1200),
    ):
        form = await request.form()
        try:
            services.manual_edit(store, case_id, version, kind, form, reason.strip(), settings.reviewer)
        except (Conflict, ValidationError) as exc:
            return edit_view(request, case_id, kind, str(exc), form)
        return RedirectResponse(f"/casos/{case_id}?doc={kind}&change=saved", status_code=303)

    @app.post("/casos/{case_id}/reemplazar/{kind}")
    async def replace_document(
        request: Request,
        case_id: int,
        kind: Kind,
        version: int = Form(),
        file: Annotated[UploadFile | None, File()] = None,
        synthetic: str = Form(""),
    ):
        try:
            upload = await upload_content(file)
            services.replacement(store, case_id, version, kind, upload, synthetic == "yes", settings.reviewer)
        except Conflict as exc:
            return detail_view(request, case_id, kind, message=str(exc), http_status=422)
        worker.wake.set()
        return RedirectResponse(f"/casos/{case_id}?doc={kind}&change=queued", status_code=303)

    @app.post("/casos/{case_id}/acciones")
    def case_action(
        request: Request,
        case_id: int,
        version: int = Form(),
        action: str = Form(),
        reason: str = Form("", max_length=1200),
        finding: str = Form("", max_length=200),
        invoice_line: int = Form(-1),
        order_line: str = Form(""),
    ):
        change = "saved"
        try:
            if action in {"retry", "suggest"}:
                services.enqueue(
                    store, case_id, version, "extract" if action == "retry" else "suggest", settings.reviewer
                )
                worker.wake.set()
                change = "queued"
            elif action in {"confirmed", "rejected"}:
                services.decide(store, case_id, version, action, reason.strip(), settings.reviewer)
                change = "closed"
            elif action == "exception":
                services.accept_exception(store, case_id, version, finding, reason.strip(), settings.reviewer)
            elif action == "link":
                if order_line and not order_line.isdecimal():
                    raise Conflict("Elegí un renglón de orden válido.")
                services.set_link(
                    store,
                    case_id,
                    version,
                    invoice_line,
                    int(order_line) if order_line else None,
                    settings.reviewer,
                )
            else:
                raise Conflict("Acción inválida.")
        except Conflict as exc:
            return detail_view(request, case_id, message=str(exc), http_status=422)
        return RedirectResponse(f"/casos/{case_id}?change={change}", status_code=303)

    def evaluation_view(request, message=None, status=200):
        with store.tx() as db:
            imported = [
                decode(row["report"]) for row in db.execute("SELECT report FROM evaluations ORDER BY id DESC")
            ]
        included = []
        for path in sorted((ROOT / "evaluation" / "results").glob("*.json")):
            seed = json.loads(path.read_text(encoding="utf-8"))
            if seed not in imported:
                included.append(seed)
        return render(
            request,
            "evaluation.html",
            status,
            active="evaluation",
            reports=imported + included,
            message=message,
        )

    @app.get("/evaluacion", response_class=HTMLResponse)
    def evaluation(request: Request):
        return evaluation_view(request)

    @app.post("/evaluacion")
    async def import_evaluation(request: Request, file: Annotated[UploadFile, File()]):
        raw = await file.read(2 * 1024 * 1024 + 1)
        await file.close()
        try:
            data = json.loads(raw) if len(raw) <= 2 * 1024 * 1024 else None
            if not isinstance(data, dict) or data.get("format") not in (1, "human-study"):
                raise ValueError
            if not isinstance(data.get("summary"), dict) or not isinstance(data.get("cases"), list):
                raise TypeError
            if any(not isinstance(case, dict) for case in data["cases"]):
                raise ValueError
            if not isinstance(data.get("title"), str) or not isinstance(data.get("date"), str):
                raise TypeError
            datetime.fromisoformat(data["date"])
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return evaluation_view(request, "Elegí un JSON válido del evaluador de hasta 2 MB.", 422)
        normalized = encode(data)
        with store.tx(True) as db:
            db.execute(
                "INSERT OR IGNORE INTO evaluations(created,title,report,digest) VALUES(?,?,?,?)",
                (now(), data["title"][:180], normalized, sha256(normalized.encode()).hexdigest()),
            )
        return RedirectResponse("/evaluacion", status_code=303)

    return app
