import json
import re
from pathlib import Path

from .domain import HEADER, LINE, Document, Extraction, Source, datum, prepare
from .pdf import read_pdf
from .store import Conflict, decode, encode, now

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "evaluation" / "corpus"
CORPUS_FILES = {"order": "orden.pdf", "invoice": "factura.pdf"}
EXAMPLES = {
    "adjust-01": "Dos unidades de más",
    "adjust-02": "Una factura compatible",
    "adjust-10": "Vínculos ambiguos",
}
KIND_LABEL = {"order": "Orden de compra", "invoice": "Factura"}


def fixture(case_name):
    entries = json.loads((CORPUS / "ground-truth.json").read_text(encoding="utf-8"))
    return next(entry for entry in entries if entry["id"] == case_name)


def load_example(store, case_name, actor):
    if case_name not in EXAMPLES:
        raise Conflict("El ejemplo seleccionado no existe.")
    fixture_data = fixture(case_name)
    uploads, docs, reports = {}, {}, {}
    for kind, name in CORPUS_FILES.items():
        data = (CORPUS / case_name / name).read_bytes()
        pages = read_pdf(data)
        uploads[kind] = (name, data)
        docs[kind] = prepare(Extraction.model_validate(fixture_data["documents"][kind]), pages)
        reports[kind] = (encode(pages), None)
    case_id = store.create(uploads, "demo", actor, docs, reports)
    with store.tx(True) as db:
        suggestions = fixture_data["expected"]["suggestions"]
        db.execute("UPDATE cases SET suggestions=? WHERE id=?", (encode(suggestions), case_id))
        store.event(
            db,
            case_id,
            "Extracción de ejemplo cargada",
            {"Ejemplo": EXAMPLES[case_name], "Vínculos sugeridos": suggestions},
        )
    return case_id


def replacement(store, case_id, version, kind, upload, synthetic, actor):
    with store.tx(True) as db:
        case = store.editable(db, case_id, version)
        old = store.documents(db, case_id).get(kind)
        if old:
            db.execute("UPDATE documents SET active=0 WHERE id=?", (old["id"],))
        store.new_document(db, case_id, kind, upload, synthetic)
        store.reopen(db, case_id, case, actor, reset_links=True)
        mode = ("live" if synthetic else "manual") if case["mode"] != "manual" else "manual"
        db.execute(
            "UPDATE cases SET status='pending',job='extract',stage=NULL,error=NULL,mode=? WHERE id=?",
            (mode, case_id),
        )
        store.event(
            db,
            case_id,
            "Documento reemplazado",
            {"Documento": KIND_LABEL[kind], "Anterior": old["name"] if old else None, "Nuevo": upload[0]},
            actor,
        )
        store.refresh(db, case_id)


def manual_edit(store, case_id, version, kind, form, reason, actor):
    def read_fields(names, prefix, previous, position=None):
        fields = {}
        for key in names:
            old = previous.get(key)
            raw = str(form.get(f"{prefix}{key}", "")).strip()
            if len(raw) > 500:
                raise Conflict("Los campos admiten hasta 500 caracteres.")
            if raw == (old.raw.strip() if old else ""):
                fields[key] = old
                continue
            new = datum(key, Source(raw=raw) if raw else None, [], manual=True)
            if new and new.issue:
                raise Conflict(f"{names[key]}: {new.issue}. Los decimales manuales pueden usar punto.")
            change = {
                "Campo": names[key],
                "Anterior": old.model_dump() if old else None,
                "Nuevo": new.model_dump() if new else None,
            }
            if position is not None:
                change["Renglón"] = position + 1
            changes.append(change)
            fields[key] = new
        return fields

    with store.tx(True) as db:
        case = store.editable(db, case_id, version)
        docs, extracts = store.case_data(db, case_id)
        if kind not in docs:
            raise Conflict("Cargá el documento antes de completar los campos.")
        prior = extracts.get(kind)
        changes = []
        header = read_fields(HEADER, "h_", prior.header if prior else {})
        indices = {int(match[1]) for key in form if (match := re.fullmatch(r"r_(\d{1,3})_.+", key))}
        if len(indices) > 120 or any(index >= 120 for index in indices):
            raise Conflict("Se pueden ingresar hasta 120 renglones.")
        rows, row_ids = [], []
        old_rows = prior.lines if prior else []
        for index in sorted(indices):
            previous = old_rows[index] if index < len(old_rows) else {}
            if form.get(f"r_{index}_delete") == "yes":
                if previous:
                    changes.append({"Renglón": index + 1, "Anterior": dump_fields(previous), "Nuevo": None})
                continue
            row = read_fields(LINE, f"r_{index}_", previous, index)
            if previous or any(item is not None for item in row.values()):
                row_ids.append(index)
                rows.append(row)
        structure_changed = row_ids != list(range(len(old_rows)))
        if prior and not changes and not structure_changed:
            return
        if not reason:
            raise Conflict("Ingresá el motivo de la corrección.")
        identity_changed = any(
            current.get(key) != before.get(key)
            for current, before in zip(rows, old_rows)
            for key in ("number", "code", "description", "unit")
        )
        store.reopen(db, case_id, case, actor, reset_links=structure_changed or identity_changed)
        updated = Document(kind=kind, header=header, lines=rows)
        store.save_extraction(db, docs[kind]["id"], updated, "Carga manual", {"reason": reason}, None)
        status = "ready" if len({*extracts, kind}) == 2 else case["status"]
        db.execute(
            "UPDATE cases SET status=?,error=? WHERE id=?",
            (status, None if status == "ready" else case["error"], case_id),
        )
        store.event(
            db,
            case_id,
            "Campos corregidos" if prior else "Carga manual guardada",
            {"Documento": KIND_LABEL[kind], "Motivo": reason, "Cambios": changes},
            actor,
        )
        store.refresh(db, case_id)


def dump_fields(fields):
    return {key: item.model_dump() if item else None for key, item in fields.items()}


def set_link(store, case_id, version, invoice, order, actor):
    with store.tx(True) as db:
        case = store.editable(db, case_id, version)
        _, docs = store.case_data(db, case_id)
        if not {"order", "invoice"} <= docs.keys() or not 0 <= invoice < len(docs["invoice"].lines):
            raise Conflict("El renglón de factura no existe.")
        report = decode(case["report"], {})
        confirmed = decode(case["confirmed"])
        deferred = set(decode(case["deferred"]))
        previous = report.get("links", {}).get(str(invoice))
        if order is not None:
            if not 0 <= order < len(docs["order"].lines):
                raise Conflict("El renglón de orden no existe.")
            used = {idx for key, idx in report.get("links", {}).items() if key != str(invoice)}
            if order in used:
                raise Conflict("Ese renglón de orden ya está vinculado.")
            if previous == order and confirmed.get(str(invoice)) == order:
                return
            deferred.discard(invoice)
            confirmed[str(invoice)] = order
        else:
            confirmed.pop(str(invoice), None)
            deferred.add(invoice)
        store.reopen(db, case_id, case, actor)
        db.execute(
            "UPDATE cases SET confirmed=?,deferred=?,suggestions='{}' WHERE id=?",
            (encode(confirmed), encode(sorted(deferred)), case_id),
        )
        store.event(
            db,
            case_id,
            "Vínculo confirmado" if order is not None else "Vínculo pendiente",
            {
                "Factura": invoice + 1,
                "Orden anterior": previous + 1 if previous is not None else None,
                "Orden nueva": order + 1 if order is not None else None,
            },
            actor,
        )
        store.refresh(db, case_id)


def accept_exception(store, case_id, version, finding, reason, actor):
    if not reason:
        raise Conflict("Ingresá un motivo para aceptar la excepción.")
    with store.tx(True) as db:
        case = store.editable(db, case_id, version)
        record = db.execute(
            "SELECT fields FROM findings WHERE case_id=? AND id=?", (case_id, finding)
        ).fetchone()
        if not record:
            raise Conflict("El hallazgo ya no existe.")
        exceptions = decode(case["exceptions"])
        exceptions[finding] = reason
        store.reopen(db, case_id, case, actor)
        db.execute("UPDATE cases SET exceptions=? WHERE id=?", (encode(exceptions), case_id))
        store.event(
            db,
            case_id,
            "Excepción aceptada",
            {"Hallazgo": decode(record["fields"])["label"], "Motivo": reason},
            actor,
        )
        store.refresh(db, case_id)


def decide(store, case_id, version, review, reason, actor):
    with store.tx(True) as db:
        case = store.editable(db, case_id, version)
        report = store.refresh(db, case_id)
        if case["review"] != "pending":
            raise Conflict("La revisión ya está cerrada.")
        if (review == "rejected" or report["result"] != "compatible") and not reason:
            raise Conflict("Ingresá el motivo de la decisión.")
        db.execute(
            "UPDATE cases SET review=?,decision=?,version=version+1,updated=? WHERE id=?",
            (review, reason or None, now(), case_id),
        )
        store.event(
            db,
            case_id,
            "Caso confirmado" if review == "confirmed" else "Caso rechazado",
            {"Motivo": reason, "Resultado de reglas": report["result"]},
            actor,
        )


def enqueue(store, case_id, version, job, actor):
    with store.tx(True) as db:
        case = store.editable(db, case_id, version)
        if job == "extract":
            store.reopen(db, case_id, case, actor)
        else:
            if not decode(case["report"], {}).get("candidates") or case["mode"] != "live":
                raise Conflict("No hay candidatos autorizados para consultar a OpenRouter.")
            db.execute("UPDATE cases SET version=version+1 WHERE id=?", (case_id,))
        db.execute(
            "UPDATE cases SET status='pending',job=?,stage=NULL,error=NULL,updated=? WHERE id=?",
            (job, now(), case_id),
        )
        store.event(
            db,
            case_id,
            "Reintento solicitado" if job == "extract" else "Consulta de vínculos solicitada",
            actor=actor,
        )
