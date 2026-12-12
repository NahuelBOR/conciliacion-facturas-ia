import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from .domain import Document, get
from .rules import reconcile


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decode(value, default=None):
    return json.loads(value) if value is not None else default


SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, updated TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', stage TEXT, error TEXT, job TEXT NOT NULL DEFAULT 'extract',
    review TEXT NOT NULL DEFAULT 'pending', mode TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    report TEXT, confirmed TEXT NOT NULL DEFAULT '{}', deferred TEXT NOT NULL DEFAULT '[]',
    suggestions TEXT NOT NULL DEFAULT '{}', exceptions TEXT NOT NULL DEFAULT '{}',
    decision TEXT, elapsed_ms INTEGER, active_document TEXT
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), kind TEXT NOT NULL,
    name TEXT NOT NULL, hash TEXT NOT NULL, size INTEGER NOT NULL, created TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, synthetic INTEGER NOT NULL, pages TEXT, error TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS active_kind ON documents(case_id, kind) WHERE active = 1;
CREATE INDEX IF NOT EXISTS document_hash ON documents(kind, hash);
CREATE TABLE IF NOT EXISTS extractions (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
    origin TEXT NOT NULL, created TEXT NOT NULL, cache_key TEXT, header TEXT NOT NULL,
    metadata TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cache_lookup ON extractions(cache_key);
CREATE TABLE IF NOT EXISTS lines (
    extraction_id INTEGER NOT NULL REFERENCES extractions(id), position INTEGER NOT NULL, fields TEXT NOT NULL,
    PRIMARY KEY (extraction_id, position)
);
CREATE TABLE IF NOT EXISTS findings (
    case_id INTEGER NOT NULL REFERENCES cases(id), id TEXT NOT NULL, fields TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), created TEXT NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS case_events ON events(case_id, id);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, purpose TEXT NOT NULL, requested TEXT NOT NULL,
    returned TEXT, latency_ms INTEGER, status TEXT NOT NULL DEFAULT 'started'
);
CREATE INDEX IF NOT EXISTS calls_at ON calls(at);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, title TEXT NOT NULL, report TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE
);
"""


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, root: Path, tolerance: int = 1):
        self.root = root
        self.files = root / "pdf"
        self.tolerance = tolerance
        self.files.mkdir(parents=True, exist_ok=True)
        with self.tx() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def tx(self, write=False):
        db = sqlite3.connect(self.root / "app.sqlite3", timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def blob(self, contents: bytes) -> str:
        digest = sha256(contents).hexdigest()
        target = self.files / f"{digest}.pdf"
        if not target.exists():
            temp = self.files / f"{uuid.uuid4().hex}.tmp"
            try:
                temp.write_bytes(contents)
                temp.replace(target)
            finally:
                temp.unlink(missing_ok=True)
        return digest

    def pdf_path(self, doc):
        return self.files / f"{doc['hash']}.pdf"

    def event(self, db, case_id, action, detail=None, actor="Sistema"):
        db.execute(
            "INSERT INTO events(case_id,created,actor,action,detail) VALUES(?,?,?,?,?)",
            (case_id, now(), actor, action, encode(detail or {})),
        )

    def documents(self, db, case_id):
        return {
            row["kind"]: row
            for row in db.execute("SELECT * FROM documents WHERE case_id=? AND active=1", (case_id,))
        }

    def new_document(self, db, case_id, kind, upload, synthetic):
        name, contents = upload
        digest = self.blob(contents)
        return db.execute(
            "INSERT INTO documents(case_id,kind,name,hash,size,created,synthetic) VALUES(?,?,?,?,?,?,?)",
            (case_id, kind, name, digest, len(contents), now(), synthetic),
        ).lastrowid

    def create(self, uploads, mode, actor, seed=None, reports=None):
        with self.tx(True) as db:
            case_id = db.execute(
                "INSERT INTO cases(created,updated,status,mode) VALUES(?,?,?,?)",
                (now(), now(), "ready" if seed is not None else "pending", mode),
            ).lastrowid
            for kind, upload in uploads.items():
                self.new_document(db, case_id, kind, upload, mode != "manual")
            self.event(
                db, case_id, "Caso creado", {"Archivos": [upload[0] for upload in uploads.values()]}, actor
            )
            if seed is not None:
                for kind, doc in self.documents(db, case_id).items():
                    if reports and kind in reports:
                        db.execute(
                            "UPDATE documents SET pages=?,error=? WHERE id=?", (*reports[kind], doc["id"])
                        )
                    if kind in seed:
                        self.save_extraction(db, doc["id"], seed[kind], "Demo sin conexión", {}, None)
                self.refresh(db, case_id)
            return case_id

    def save_extraction(self, db, doc_id, document, origin, metadata, cache_key):
        data = document.model_dump()
        extraction_id = db.execute(
            "INSERT INTO extractions(document_id,origin,created,cache_key,header,metadata) VALUES(?,?,?,?,?,?)",
            (doc_id, origin, now(), cache_key, encode(data["header"]), encode(metadata)),
        ).lastrowid
        db.executemany(
            "INSERT INTO lines(extraction_id,position,fields) VALUES(?,?,?)",
            ((extraction_id, index, encode(fields)) for index, fields in enumerate(data["lines"])),
        )
        return extraction_id

    def extracted(self, db, row, kind):
        return Document(
            kind=kind,
            header=decode(row["header"]),
            lines=[
                decode(line["fields"])
                for line in db.execute(
                    "SELECT fields FROM lines WHERE extraction_id=? ORDER BY position", (row["id"],)
                )
            ],
        )

    def latest(self, db, doc_id):
        return db.execute(
            "SELECT * FROM extractions WHERE document_id=? ORDER BY id DESC LIMIT 1", (doc_id,)
        ).fetchone()

    def case_data(self, db, case_id):
        docs = self.documents(db, case_id)
        extracts = {}
        for kind, doc in docs.items():
            if row := self.latest(db, doc["id"]):
                extracts[kind] = self.extracted(db, row, kind)
        return docs, extracts

    def duplicates(self, db, case_id, docs, extracts):
        if "invoice" not in docs:
            return []
        matches = []
        invoice = extracts.get("invoice")
        same_key = (
            None if not invoice else (get(invoice.header, "supplier_id"), get(invoice.header, "number"))
        )
        for row in db.execute(
            """SELECT * FROM documents
               WHERE kind='invoice' AND active=1 AND case_id<>? AND id<? ORDER BY id DESC""",
            (case_id, docs["invoice"]["id"]),
        ):
            if row["hash"] == docs["invoice"]["hash"]:
                matches.append({"id": row["case_id"], "reason": "hash"})
            if same_key and all(same_key) and (extraction := self.latest(db, row["id"])):
                header = self.extracted(db, extraction, "invoice").header
                if same_key == (get(header, "supplier_id"), get(header, "number")):
                    matches.append({"id": row["case_id"], "reason": "identity"})
        return matches

    def refresh(self, db, case_id):
        case = self.case(db, case_id)
        docs, extracts = self.case_data(db, case_id)
        report = reconcile(
            extracts,
            {int(key): value for key, value in decode(case["confirmed"]).items()},
            self.duplicates(db, case_id, docs, extracts),
            self.tolerance,
            set(decode(case["deferred"])),
        )
        db.execute("UPDATE cases SET report=?,updated=? WHERE id=?", (encode(report), now(), case_id))
        db.execute("DELETE FROM findings WHERE case_id=?", (case_id,))
        db.executemany(
            "INSERT INTO findings(case_id,id,fields) VALUES(?,?,?)",
            ((case_id, item["id"], encode(item)) for item in report["findings"]),
        )
        return report

    def case(self, db, case_id):
        return db.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()

    def editable(self, db, case_id, version):
        case = self.case(db, case_id)
        if not case or case["version"] != version or case["status"] in {"pending", "running"}:
            raise Conflict("El caso cambió. Volvé a abrir el detalle y revisá la versión actual.")
        return case

    def reopen(self, db, case_id, case, actor, reset_links=False):
        if case["review"] != "pending":
            self.event(
                db,
                case_id,
                "Revisión reabierta",
                {"Estado anterior": case["review"], "Motivo anterior": case["decision"]},
                actor,
            )
        db.execute(
            "UPDATE cases SET review='pending', decision=NULL, exceptions='{}', version=version+1,"
            " updated=? WHERE id=?",
            (now(), case_id),
        )
        if reset_links:
            db.execute(
                "UPDATE cases SET confirmed='{}',deferred='[]',suggestions='{}' WHERE id=?", (case_id,)
            )

    def recover(self):
        with self.tx(True) as db:
            rows = db.execute("SELECT id FROM cases WHERE status='running'").fetchall()
            for row in rows:
                case_id = row["id"]
                db.execute(
                    "UPDATE cases SET status='error',stage=NULL,error=?,updated=?,version=version+1 WHERE id=?",
                    ("El procesamiento se interrumpió. Podés reintentar.", now(), case_id),
                )
                self.refresh(db, case_id)
                self.event(db, case_id, "Procesamiento interrumpido")
