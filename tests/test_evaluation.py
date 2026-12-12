import json
import sys

import httpx

from app.openrouter import DEFAULT_MODEL, Router
from app.services import fixture
from app.settings import Settings
from app.store import Store
from evaluation import run


def test_report_excludes_calls_from_another_worker(tmp_path, monkeypatch):
    settings = Settings(tmp_path, api_key="test-token")
    store = Store(settings.data_dir)
    other_worker = Router(store)
    expected = fixture("holdout-01")["documents"]
    unrelated_id = None

    def mock(request):
        nonlocal unrelated_id
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": DEFAULT_MODEL, "pricing": {"prompt": "0", "completion": "0"}}]},
            )
        if unrelated_id is None:
            unrelated_id = other_worker.reserve("ui_extract")
        instructions = json.loads(request.content)["messages"][0]["content"]
        kind = "order" if 'kind="order"' in instructions else "invoice"
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_MODEL,
                "choices": [{"message": {"content": json.dumps(expected[kind])}}],
            },
        )

    progress = tmp_path / "progress.json"
    report = tmp_path / "report.json"
    monkeypatch.setattr(Settings, "load", lambda: settings)
    monkeypatch.setattr(
        run, "Router", lambda *args, **kwargs: Router(*args, transport=httpx.MockTransport(mock), **kwargs)
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "evaluation.run",
            "--mode",
            "live",
            "--limit",
            "1",
            "--progress",
            str(progress),
            "--out",
            str(report),
        ],
    )

    assert run.main() == 0
    assert run.read(report)["summary"]["api_calls"] == 2
    assert run.read(report)["summary"]["api_failures"] == 0
    calls = run.read(progress)["calls"]
    assert [call["purpose"] for call in calls] == ["extract_order", "extract_invoice"]
    assert unrelated_id not in {call["id"] for call in calls}
    with store.tx() as db:
        assert db.execute("SELECT count(*) FROM calls").fetchone()[0] == 3
