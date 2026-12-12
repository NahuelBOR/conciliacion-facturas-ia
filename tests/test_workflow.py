import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.domain import Extraction, prepare
from app.main import create_app
from app.openrouter import DEFAULT_MODEL
from app.pdf import read_pdf
from app.rules import reconcile
from app.services import CORPUS, CORPUS_FILES, fixture
from app.settings import Settings


def wait_for(client, case_id, value):
    for _ in range(150):
        state = client.get(f"/casos/{case_id}/estado").json()
        if state["status"] == value:
            return state["version"]
        time.sleep(0.02)
    pytest.fail(f"El caso no llegó a {value}: {state}")


def upload_case(client, fixture_id, synthetic=False):
    folder = CORPUS / fixture_id
    files = {
        kind: (name, (folder / name).read_bytes(), "application/pdf")
        for kind, name in (("order", "orden.pdf"), ("invoice", "factura.pdf"))
    }
    return client.post(
        "/casos", files=files, data={"synthetic": "yes" if synthetic else ""}, follow_redirects=False
    )


def test_demo_evidence_review_and_export(tmp_path):
    app = create_app(Settings(tmp_path))
    with TestClient(app) as client:
        response = client.post("/ejemplos", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/casos/1"
        detail = client.get("/casos/1")
        assert "ARS 10.000,00" in detail.text
        assert "Modo demo · sin conexión" in detail.text
        assert "Sugerencia guardada" in detail.text
        assert "doc=invoice&amp;page=2" in detail.text
        assert client.get("/casos/1/documentos/invoice/paginas/2.png").content.startswith(b"\x89PNG")
        assert client.get("/casos/1/documentos/order/original").content.startswith(b"%PDF-")
        version = client.get("/casos/1/estado").json()["version"]
        response = client.post(
            "/casos/1/acciones",
            data={
                "action": "link",
                "invoice_line": 0,
                "order_line": 0,
                "version": version,
            },
        )
        assert "Cantidad cobrada de más" in response.text
        assert "Vínculo confirmado" in response.text
        version = client.get("/casos/1/estado").json()["version"]
        denied = client.post("/casos/1/acciones", data={"action": "rejected", "version": version})
        assert denied.status_code == 422
        response = client.post(
            "/casos/1/acciones",
            data={
                "action": "rejected",
                "version": version,
                "reason": "Se cobraron dos unidades adicionales.",
            },
        )
        assert "Rechazada" in response.text
        assert "Se cobraron dos unidades adicionales." in response.text
        assert "A-0004-00000420" in client.get("/casos.csv?review=rejected").text
        assert "A-0004-00000420" not in client.get("/casos.csv?review=confirmed").text


def test_quota_retry_preserves_order_and_live_cache(tmp_path):
    entry = fixture("adjust-02")
    attempts = []

    def mock(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": DEFAULT_MODEL,
                            "pricing": {"prompt": "0", "completion": "0"},
                            "supported_parameters": ["response_format"],
                        }
                    ]
                },
            )
        payload = json.loads(request.content)
        kind = "order" if 'kind="order"' in payload["messages"][0]["content"] else "invoice"
        attempts.append(kind)
        if attempts == ["order", "invoice"]:
            return httpx.Response(429, headers={"Retry-After": "10"})
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_MODEL,
                "choices": [
                    {"message": {"content": json.dumps(entry["documents"][kind])}},
                ],
            },
        )

    app = create_app(Settings(tmp_path, api_key="test-token"), httpx.MockTransport(mock))
    with TestClient(app) as client:
        assert upload_case(client, entry["id"], True).status_code == 303
        version = wait_for(client, 1, "error")
        assert "cuota" in client.get("/casos/1").text
        with app.state.store.tx(True) as db:
            assert set(app.state.store.case_data(db, 1)[1]) == {"order"}
            assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == 2
            db.execute("UPDATE settings SET value=0 WHERE key='router_pause_until'")
        assert (
            client.post(
                "/casos/1/acciones", data={"action": "retry", "version": version}, follow_redirects=False
            ).status_code
            == 303
        )
        wait_for(client, 1, "ready")
        assert "Compatible" in client.get("/casos/1").text
        assert attempts == ["order", "invoice", "invoice"]
        assert upload_case(client, entry["id"], True).status_code == 303
        wait_for(client, 2, "ready")
        assert "Posible duplicado" in client.get("/casos/2").text
        assert len(attempts) == 3


def test_restart_recovers_partial_case(tmp_path):
    entry = fixture("adjust-02")
    directory = CORPUS / entry["id"]
    uploads = {kind: (name, (directory / name).read_bytes()) for kind, name in CORPUS_FILES.items()}
    order = prepare(Extraction.model_validate(entry["documents"]["order"]), read_pdf(uploads["order"][1]))
    attempted_kinds = []

    def mock(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": DEFAULT_MODEL, "pricing": {"prompt": "0", "completion": "0"}}]},
            )
        instructions = json.loads(request.content)["messages"][0]["content"]
        kind = "order" if 'kind="order"' in instructions else "invoice"
        attempted_kinds.append(kind)
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_MODEL,
                "choices": [
                    {"message": {"content": json.dumps(entry["documents"][kind])}},
                ],
            },
        )

    settings = Settings(tmp_path, api_key="test-token")
    original_store = create_app(settings).state.store
    case_id = original_store.create(uploads, "live", "Revisor")
    with original_store.tx(True) as db:
        order_id = original_store.documents(db, case_id)["order"]["id"]
        original_store.save_extraction(db, order_id, order, "OpenRouter", {}, None)
        db.execute("UPDATE cases SET status='running',stage='Extrayendo factura' WHERE id=?", (case_id,))

    restarted_app = create_app(settings, httpx.MockTransport(mock))
    with TestClient(restarted_app) as client:
        version = wait_for(client, case_id, "error")
        assert "Procesamiento interrumpido" in client.get(f"/casos/{case_id}").text
        assert (
            client.post(
                f"/casos/{case_id}/acciones",
                data={"action": "retry", "version": version},
                follow_redirects=False,
            ).status_code
            == 303
        )
        wait_for(client, case_id, "ready")
        assert attempted_kinds == ["invoice"]
        assert "Compatible" in client.get(f"/casos/{case_id}").text
        with restarted_app.state.store.tx() as db:
            assert restarted_app.state.store.case_data(db, case_id)[1]["order"] == order


def test_manual_correction_records_value_and_reopens_review(tmp_path):
    with TestClient(create_app(Settings(tmp_path))) as client:
        assert (
            client.post("/ejemplos", data={"example_id": "adjust-02"}, follow_redirects=False).status_code
            == 303
        )
        version = client.get("/casos/1/estado").json()["version"]
        assert (
            client.post(
                "/casos/1/acciones", data={"action": "confirmed", "version": version}, follow_redirects=False
            ).status_code
            == 303
        )
        version = client.get("/casos/1/estado").json()["version"]
        truth = fixture("adjust-02")["documents"]["invoice"]
        fields = {f"h_{key}": source["raw"] for key, source in truth["header"].items()}
        for i, row in enumerate(truth["lines"]):
            fields.update({f"r_{i}_{key}": source["raw"] for key, source in row.items()})
        fields.update({"version": version, "reason": "Corregí el total transcripto.", "h_total": "79900.00"})
        response = client.post("/casos/1/editar/invoice", data=fields)
        assert response.status_code == 200
        assert "Revisión reabierta" in response.text
        assert "Corregí el total transcripto." in response.text
        assert "79900.00" in response.text and truth["header"]["total"]["raw"] in response.text
        assert "Con diferencias" in response.text


def test_failed_pdf_can_be_replaced_in_same_case(tmp_path):
    with TestClient(create_app(Settings(tmp_path))) as client:
        response = upload_case(client, "holdout-23")
        assert response.headers["location"] == "/casos/1"
        version = wait_for(client, 1, "error")
        assert "texto seleccionable" in client.get("/casos/1").text
        replacement = (CORPUS / "adjust-02" / "factura.pdf").read_bytes()
        response = client.post(
            "/casos/1/reemplazar/invoice",
            data={"version": version},
            files={"file": ("nueva.pdf", replacement)},
            follow_redirects=False,
        )
        assert response.headers["location"].startswith("/casos/1?")
        wait_for(client, 1, "ready")
        assert "Documento reemplazado" in client.get("/casos/1").text
        assert "Completar campos" in client.get("/casos/1").text


def test_missing_evidence_keeps_known_difference():
    entry = fixture("adjust-01")
    documents = {}
    for kind, filename in (("order", "orden.pdf"), ("invoice", "factura.pdf")):
        data = entry["documents"][kind]
        if kind == "invoice":
            data["header"]["supplier_id"]["quote"] = "Evidencia que no figura"
        documents[kind] = prepare(
            Extraction.model_validate(data), read_pdf((CORPUS / entry["id"] / filename).read_bytes())
        )
    report = reconcile(documents, {0: 0})
    assert report["result"] == "insufficient"
    assert any(item["code"] == "unverified" for item in report["findings"])
    assert any(item["code"] == "line_mismatch" for item in report["findings"])
