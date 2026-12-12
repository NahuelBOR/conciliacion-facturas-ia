from app.domain import Extraction, Source, datum, prepare
from app.pdf import read_pdf
from app.rules import reconcile
from app.services import CORPUS, CORPUS_FILES, fixture


def test_round_half_up_and_configurable_tolerance():
    entry = fixture("holdout-01")
    docs = {
        kind: prepare(
            Extraction.model_validate(entry["documents"][kind]),
            read_pdf((CORPUS / entry["id"] / filename).read_bytes()),
        )
        for kind, filename in CORPUS_FILES.items()
    }
    original = docs["invoice"].lines[0]["unit_price"]
    docs["invoice"].lines[0]["unit_price"] = datum("unit_price", Source(raw="5000.0005"), [], manual=True)
    findings = reconcile(docs, tolerance=0)["findings"]
    arithmetic = next(item for item in findings if item["code"] == "line_amount")
    assert arithmetic["expected"] == "ARS 50.000,01"
    assert arithmetic["actual"] == "ARS 50.000,00"
    assert reconcile(docs, tolerance=1)["result"] == "compatible"

    docs["invoice"].lines[0]["unit_price"] = original
    total = docs["invoice"].header["total"]
    total.value += 2
    for tolerance, expected in [(1, "differences"), (2, "compatible")]:
        report = reconcile(docs, tolerance=tolerance)
        assert report["result"] == expected
        assert report["total_delta"] == 2


def test_ambiguous_number_and_page_evidence_require_review():
    pages = ["Otros datos", "Importe:\t1.234"]
    item = datum("amount", Source(raw="1.234", page=2, quote="Importe: 1.234"), pages)
    assert item.value is None
    assert item.issue == "Separador numérico ambiguo"

    pages[1] = "Importe:\t1.234,00"
    item = datum("amount", Source(raw="1.234,00", page=1, quote="Importe: 1.234,00"), pages)
    assert item.value == 123400
    assert item.issue == "Evidencia sin verificar"
