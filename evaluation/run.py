import argparse
import csv
import json
import statistics
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from app.domain import (
    CRITICAL_HEADER,
    CRITICAL_LINE,
    SCHEMA_VERSION,
    Document,
    Extraction,
    get,
    prepare,
)
from app.openrouter import PROMPT_VERSION, Router, RouterError
from app.pdf import PDFError, read_pdf
from app.rules import RULES_VERSION, reconcile
from app.services import CORPUS, CORPUS_FILES
from app.settings import Settings
from app.store import Store, now

VERSION = f"reglas {RULES_VERSION} · mensaje {PROMPT_VERSION} · esquema {SCHEMA_VERSION}"


def save(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def score_fields(expected, actual):
    correct = total = supported = 0
    errors = []
    for label, wanted, observed, keys in [
        ("header", expected.header, actual.header if actual else {}, CRITICAL_HEADER),
        *(
            (
                f"line {idx + 1}",
                wanted,
                actual.lines[idx] if actual and idx < len(actual.lines) else {},
                CRITICAL_LINE,
            )
            for idx, wanted in enumerate(expected.lines)
        ),
    ]:
        for key in keys:
            left, right = wanted.get(key), observed.get(key)
            if left is None and right is None:
                continue
            total += 1
            match = left is not None and right is not None and left.value == right.value
            correct += match
            supported += bool(match and not right.issue)
            if not match or right.issue:
                errors.append(
                    {
                        "field": f"{label}.{key}",
                        "expected": left.raw if left else None,
                        "actual": right.raw if right else None,
                        "issue": right.issue if right else None,
                    }
                )
    if actual and len(actual.lines) > len(expected.lines):
        extra = len(actual.lines) - len(expected.lines)
        total += extra * len(CRITICAL_LINE)
        errors.append({"field": "lines", "issue": f"{extra} renglones adicionales"})
    return correct, total, supported, errors


def duplicate_checks(entry, case_dir, invoice):
    if not entry["previous"]:
        return []
    previous_file = case_dir / "factura-previa.pdf"
    previous = prepare(Extraction.model_validate(entry["previous"]), read_pdf(previous_file.read_bytes()))
    checks = []
    if (
        sha256(previous_file.read_bytes()).digest()
        == sha256((case_dir / "factura.pdf").read_bytes()).digest()
    ):
        checks.append({"reason": "hash", "id": 1})
    if invoice and all(
        get(invoice.header, key) and get(invoice.header, key) == get(previous.header, key)
        for key in ("supplier_id", "number")
    ):
        checks.append({"reason": "identity", "id": 1})
    return checks


def pause(router):
    with router.store.tx() as db:
        rows = db.execute("SELECT at FROM calls WHERE at>? ORDER BY at", (time.time() - 60,)).fetchall()
        remote = db.execute("SELECT value FROM settings WHERE key='router_pause_until'").fetchone()
    until = rows[0]["at"] + 60 if len(rows) >= 5 else 0
    if remote:
        until = max(until, float(remote["value"]))
    remaining = until - time.time()
    if 0 < remaining <= 65:
        print(f"Esperando {remaining:.0f} s por el límite de llamadas.", flush=True)
        time.sleep(remaining + 0.1)


def run_entry(entry, state, router, wait, tolerance, suggest):
    case_dir = CORPUS / entry["id"]
    docs, truths, pdf_errors = {}, {}, {}
    for kind, filename in CORPUS_FILES.items():
        contents = (case_dir / filename).read_bytes()
        if sha256(contents).hexdigest() != entry["hashes"][filename]:
            raise ValueError(f"El PDF cambió desde la generación del corpus: {entry['id']}/{filename}")
        try:
            pages = read_pdf(contents)
        except PDFError as exc:
            pdf_errors[kind] = str(exc)
            continue
        truth = prepare(Extraction.model_validate(entry["documents"][kind]), pages)
        truths[kind] = truth
        if router is None:
            docs[kind] = truth
            continue
        if kind not in state:
            if wait:
                pause(router)
            answer, meta = router.extract(kind, pages)
            state[kind] = {"document": prepare(answer, pages).model_dump(), "metadata": meta}
        docs[kind] = Document.model_validate(state[kind]["document"])
    duplicates = duplicate_checks(entry, case_dir, docs.get("invoice"))
    report = reconcile(docs, duplicates=duplicates, tolerance=tolerance)
    suggestions = None
    if router and suggest and report["candidates"] and len(docs) == 2:
        if "suggestions" not in state:
            if wait:
                pause(router)
            choices, meta = router.suggest(docs["order"], docs["invoice"], report["candidates"])
            state["suggestions"] = {"links": choices, "metadata": meta}
        suggestions = {int(key): value for key, value in state["suggestions"]["links"].items()}
    expected = entry["expected"]
    checks = {
        "result": report["result"] == expected["result"],
        "findings": {finding["code"] for finding in report["findings"]} == set(expected["codes"]),
        "links": report["links"] == {int(key): value for key, value in expected["links"].items()},
        "pdf": bool(pdf_errors) == (not expected["valid_documents"]),
        "delta": expected["delta_before_tax"] is None
        or report["subtotal_delta"] == expected["delta_before_tax"],
    }
    fields = [score_fields(truth, docs.get(kind)) for kind, truth in truths.items()]
    row = {
        "id": entry["id"],
        "scenario": entry["scenario"],
        "critical": entry["critical"],
        "valid_business": not entry["critical"],
        "expected_result": expected["result"],
        "result": report["result"],
        "checks": checks,
        "passed": all(checks.values()),
        "pdf_errors": pdf_errors,
        "findings": report["findings"],
        "links": report["links"],
        "fields_correct": sum(item[0] for item in fields),
        "fields_total": sum(item[1] for item in fields),
        "fields_supported": sum(item[2] for item in fields),
        "field_errors": [
            dict(document=kind, **issue)
            for kind, field in zip(truths, fields, strict=True)
            for issue in field[3]
        ],
        "metadata": {kind: state[kind]["metadata"] for kind in state},
        "expected_suggestions": expected["suggestions"],
        "suggestions": suggestions,
    }
    if suggestions is not None:
        row["links_with_suggestions"] = {**report["links"], **suggestions}
        expected_links = {
            int(key): value for key, value in {**expected["links"], **expected["suggestions"]}.items()
        }
        row["links_reference"] = expected_links
        row["correct_rule_links"] = sum(
            expected_links.get(key) == value for key, value in report["links"].items()
        )
        row["correct_assisted_links"] = sum(
            expected_links.get(key) == value for key, value in row["links_with_suggestions"].items()
        )
        row["suggestions_correct"] = sum(
            expected["suggestions"].get(str(key)) == value for key, value in suggestions.items()
        )
    return row


def summary(rows, total, calls):
    critical = [row for row in rows if row["critical"]]
    valid = [row for row in rows if row["valid_business"]]
    latencies = [call["latency_ms"] for call in calls if call["latency_ms"] is not None]
    assisted = [row for row in rows if row["suggestions"] is not None]
    return {
        "cases_completed": len(rows),
        "cases_total": total,
        "cases_passed": sum(row["passed"] for row in rows),
        "fields_correct": sum(row["fields_correct"] for row in rows),
        "fields_total": sum(row["fields_total"] for row in rows),
        "fields_supported": sum(row["fields_supported"] for row in rows),
        "critical_cases": len(critical),
        "false_compatible": sum(row["result"] == "compatible" for row in critical),
        "valid_cases": len(valid),
        "valid_referred": sum(row["result"] != "compatible" for row in valid),
        "read_errors": sum(bool(row["pdf_errors"]) for row in rows),
        "api_calls": len(calls),
        "api_failures": sum(call["status"] != "valid" for call in calls),
        "api_throttled": sum(call["status"] == "rate_limited" for call in calls),
        "api_latency_ms_median": statistics.median(latencies) if latencies else None,
        "api_latency_ms_total": sum(latencies),
        "requested_suggestions": len(assisted),
        "correct_rule_links": sum(row["correct_rule_links"] for row in assisted),
        "correct_assisted_links": sum(row["correct_assisted_links"] for row in assisted),
        "suggestions_proposed": sum(len(row["suggestions"]) for row in assisted),
        "suggestions_correct": sum(row["suggestions_correct"] for row in assisted),
        "suggestions_expected": sum(len(row["expected_suggestions"]) for row in assisted),
        "estimated_inference_usd": 0 if calls else None,
    }


def main():
    parser = argparse.ArgumentParser(description="Evalúa el corpus sintético con reglas o con OpenRouter.")
    parser.add_argument("--split", choices=("adjust", "holdout", "all"), default="holdout")
    parser.add_argument("--mode", choices=("rules", "live"), default="rules")
    parser.add_argument("--out", type=Path, default=Path("artifacts/evaluacion.json"))
    parser.add_argument("--progress", type=Path, default=Path("evaluation/progress.json"))
    parser.add_argument(
        "--wait-minute", action="store_true", help="Espera automáticamente el límite por minuto."
    )
    parser.add_argument("--no-suggestions", action="store_true")
    parser.add_argument("--limit", type=int, help="Cantidad máxima de casos a intentar en esta ejecución.")
    args = parser.parse_args()
    entries = [
        entry
        for entry in read(CORPUS / "ground-truth.json")
        if args.split == "all" or entry["split"] == args.split
    ]
    settings = Settings.load()
    router = None
    attempt_ids = []
    run_key = [VERSION, settings.model, args.split, settings.tolerance, not args.no_suggestions]
    progress = {"key": run_key, "inputs": {}, "results": {}, "calls": [], "started": now()}
    if args.mode == "live":
        if not settings.api_key:
            parser.error("Configurá OPENROUTER_API_KEY en .env.")
        if settings.model == "openrouter/free":
            parser.error("La corrida reservada requiere fijar una variante :free.")
        router = Router(
            Store(settings.data_dir, settings.tolerance),
            settings.api_key,
            settings.model,
            on_attempt=attempt_ids.append,
        )
        if args.progress.exists():
            progress = read(args.progress)
            if progress["key"] != run_key:
                parser.error("La configuración cambió. Elegí otro archivo --progress.")
    halted = None
    pending = [entry for entry in entries if entry["id"] not in progress["results"]]
    for entry in pending[: args.limit]:
        print(f"Evaluando {entry['id']} · {entry['scenario']}", flush=True)
        state = progress["inputs"].setdefault(entry["id"], {})
        try:
            progress["results"][entry["id"]] = run_entry(
                entry,
                state,
                router,
                args.wait_minute,
                settings.tolerance,
                not args.no_suggestions,
            )
        except RouterError as exc:
            halted = str(exc)
            print(halted, flush=True)
        finally:
            if router:
                with router.store.tx() as db:
                    for attempt_id in attempt_ids:
                        row = db.execute(
                            "SELECT id,purpose,requested,returned,latency_ms,status FROM calls WHERE id=?",
                            (attempt_id,),
                        ).fetchone()
                        progress["calls"].append(dict(row))
                save(args.progress, progress)
                attempt_ids.clear()
        if halted:
            break
    rows = [progress["results"][entry["id"]] for entry in entries if entry["id"] in progress["results"]]
    output = {
        "format": 1,
        "title": "Reglas con datos de referencia" if not router else "Extracción con OpenRouter",
        "date": datetime.now(UTC).isoformat(),
        "version": VERSION,
        "model": settings.model if router else None,
        "mode": args.mode,
        "split": args.split,
        "complete": len(rows) == len(entries),
        "halted": halted,
        "tolerance_cents": settings.tolerance,
        "summary": summary(rows, len(entries), progress["calls"]),
        "cases": rows,
    }
    save(args.out, output)
    with args.out.with_suffix(".csv").open("w", encoding="utf-8-sig", newline="") as stream:
        keys = ["id", "scenario", "expected_result", "result", "passed", "fields_correct", "fields_total"]
        writer = csv.DictWriter(stream, fieldnames=keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(
        f"{len(rows)}/{len(entries)} casos · {output['summary']['cases_passed']} superaron los controles",
        flush=True,
    )
    print(args.out, flush=True)
    return 1 if not router and output["summary"]["cases_passed"] != len(rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
