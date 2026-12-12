import logging
import time
from threading import Event, Thread

from .domain import prepare
from .openrouter import RouterError
from .pdf import PDFError, read_pdf
from .store import decode, encode, now

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, store, router):
        self.store = store
        self.router = router
        self.stop = Event()
        self.wake = Event()
        self.thread = Thread(target=self.run, name="conciliacion-worker", daemon=True)

    def start(self):
        self.store.recover()
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.thread.join()

    def claim(self):
        with self.store.tx(True) as db:
            case = db.execute("SELECT * FROM cases WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
            if case:
                db.execute(
                    "UPDATE cases SET status='running',stage=?,updated=? WHERE id=?",
                    ("Preparando documentos", now(), case["id"]),
                )
                self.store.event(db, case["id"], "Procesamiento iniciado", {"Operación": case["job"]})
            return case

    def stage(self, case_id, label, kind=None):
        with self.store.tx(True) as db:
            db.execute(
                "UPDATE cases SET stage=?,active_document=?,updated=? WHERE id=?",
                (label, kind, now(), case_id),
            )

    def run(self):
        while not self.stop.is_set():
            try:
                if not self.once():
                    self.wake.wait(0.5)
                    self.wake.clear()
            except Exception:
                log.exception("La cola local encontró un error")
                self.stop.wait(1)

    def once(self):
        case = self.claim()
        if case is None:
            return False
        started = time.monotonic()
        errors = []
        try:
            if case["job"] == "suggest":
                self.suggest(case)
            else:
                errors = self.extract(case)
        except RouterError as exc:
            errors.append(str(exc))
        except Exception:
            log.exception("Error de procesamiento en caso %s", case["id"])
            errors.append("Ocurrió un error de procesamiento. Podés reintentar.")
        with self.store.tx(True) as db:
            self.store.refresh(db, case["id"])
            duration = int((time.monotonic() - started) * 1000)
            status = "error" if errors and case["job"] != "suggest" else "ready"
            db.execute(
                "UPDATE cases SET status=?,stage=NULL,active_document=NULL,error=?,elapsed_ms=?,version=version+1"
                " WHERE id=?",
                (status, " ".join(errors) or None, duration, case["id"]),
            )
            self.store.event(
                db,
                case["id"],
                "Procesamiento con incidencias" if errors else "Procesamiento finalizado",
                {"Resultado": " ".join(errors) or "Listo", "Duración (ms)": duration},
            )
        return True

    def extract(self, case):
        case_id = case["id"]
        errors = []
        with self.store.tx() as db:
            docs = self.store.documents(db, case_id)
        for kind, label in (("order", "orden"), ("invoice", "factura")):
            doc = docs.get(kind)
            if not doc:
                continue
            with self.store.tx() as db:
                if self.store.latest(db, doc["id"]):
                    continue
            self.stage(case_id, f"Leyendo {label}", kind)
            try:
                pages = (
                    decode(doc["pages"]) if doc["pages"] else read_pdf(self.store.pdf_path(doc).read_bytes())
                )
            except PDFError as exc:
                with self.store.tx(True) as db:
                    db.execute("UPDATE documents SET error=? WHERE id=?", (str(exc), doc["id"]))
                errors.append(f"{label.capitalize()}: {exc}")
                continue
            with self.store.tx(True) as db:
                db.execute("UPDATE documents SET pages=?,error=NULL WHERE id=?", (encode(pages), doc["id"]))
            if case["mode"] != "live" or not doc["synthetic"]:
                continue
            cache_key = self.router.cache_key(doc["hash"], kind)
            try:
                self.stage(case_id, f"Extrayendo datos de {label}", kind)
                with self.store.tx() as db:
                    cached = db.execute(
                        "SELECT * FROM extractions WHERE cache_key=? ORDER BY id LIMIT 1", (cache_key,)
                    ).fetchone()
                    if cached:
                        extracted = self.store.extracted(db, cached, kind)
                if cached:
                    metadata = decode(cached["metadata"])
                    metadata["cache"] = True
                else:
                    answer, metadata = self.router.extract(kind, pages)
                    extracted = prepare(answer, pages)
                with self.store.tx(True) as db:
                    self.store.save_extraction(
                        db,
                        doc["id"],
                        extracted,
                        "Extracción reutilizada" if cached else "OpenRouter",
                        metadata,
                        cache_key if cacheable(extracted) else None,
                    )
                    self.store.event(db, case_id, "Extracción guardada", {"Documento": label, **metadata})
                    self.store.refresh(db, case_id)
            except RouterError as exc:
                errors.append(f"{label.capitalize()}: {exc}")
        self.stage(case_id, "Conciliando documentos")
        return errors

    def suggest(self, case):
        case_id = case["id"]
        with self.store.tx() as db:
            docs, extracted = self.store.case_data(db, case_id)
            choices = {
                int(key): value for key, value in decode(case["report"], {}).get("candidates", {}).items()
            }
        if len(docs) != 2 or not all(doc["synthetic"] for doc in docs.values()) or case["mode"] != "live":
            raise RouterError("Las sugerencias de OpenRouter requieren documentos sintéticos autorizados.")
        if not choices or len(extracted) != 2:
            return
        self.stage(case_id, "Consultando sugerencias de vínculo")
        links, metadata = self.router.suggest(extracted["order"], extracted["invoice"], choices)
        with self.store.tx(True) as db:
            db.execute("UPDATE cases SET suggestions=? WHERE id=?", (encode(links), case_id))
            self.store.event(
                db, case_id, "Sugerencias de vínculo", {"Candidatos sugeridos": links, **metadata}
            )


def cacheable(document):
    fields = [*document.header.values(), *(item for line in document.lines for item in line.values())]
    return bool(document.lines) and all(item is None or not item.issue for item in fields)
