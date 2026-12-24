"""
Gerçek bir Postgres ve Redis'e ihtiyaç duyan testler. Bunlar `@pytest.mark.integration`
ile işaretli — CI, migration'ları uyguladıktan sonra bu testleri servis
konteynerleriyle (bkz. .github/workflows/ci.yml) çalıştırır.

Lokal olarak çalıştırmak için:
    docker compose up -d db redis
    alembic upgrade head
    pytest -m integration
"""
import time
import uuid

import pytest
from fastapi.testclient import TestClient

import events
import main
import manage_keys
from database import SessionLocal
from main import app
from models import CodeSubmission, SubmissionStatus

client = TestClient(app)

pytestmark = pytest.mark.integration


@pytest.fixture
def auth_headers():
    """Gerçek DB'ye bir API key yazar; her test için benzersiz IP kullanır ki
    rate limit sayaçları (Redis) testler arasında birbirini etkilemesin."""
    db = SessionLocal()
    try:
        _, plain = manage_keys.create_key(db, f"test-{uuid.uuid4().hex[:8]}", "integration")
    finally:
        db.close()
    return {"X-API-Key": plain, "X-Real-IP": f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.1"}


def test_submit_creates_pending_and_result_is_retrievable(auth_headers):
    response = client.post(
        "/submit", json={"language": "python", "code": "print(1)"}, headers=auth_headers
    )
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    assert task_id

    result = client.get(f"/result/{task_id}", headers=auth_headers)
    assert result.status_code == 200
    body = result.json()
    assert body["task_id"] == task_id
    assert body["language"] == "python"
    # CI'da worker/Celery çalışmıyor, bu yüzden görev hiç işlenmeden
    # "Bekliyor" (PENDING) durumunda kalır — burada test ettiğimiz şey
    # kalıcılık (persistence) katmanı, kod çalıştırma akışı değil.
    assert body["status_code"] == "PENDING"


def test_submit_without_api_key_is_rejected():
    response = client.post(
        "/submit",
        json={"language": "python", "code": "print(1)"},
        headers={"X-Real-IP": f"10.9.{uuid.uuid4().int % 250}.1"},
    )
    assert response.status_code == 401


def test_result_for_unknown_task_id_returns_404(auth_headers):
    response = client.get("/result/does-not-exist", headers=auth_headers)
    assert response.status_code == 404


def test_history_includes_recent_submission(auth_headers):
    submit_response = client.post(
        "/submit", json={"language": "cpp", "code": "int main(){return 0;}"}, headers=auth_headers
    )
    task_id = submit_response.json()["task_id"]

    history = client.get("/history?limit=50", headers=auth_headers)
    assert history.status_code == 200
    task_ids = [item["task_id"] for item in history.json()]
    assert task_id in task_ids


def test_rate_limit_with_real_redis(auth_headers, monkeypatch):
    # Kuyruğa gerçekten görev atmaya gerek yok, sadece sayaç davranışını test ediyoruz.
    monkeypatch.setattr(main.run_code_in_sandbox, "apply_async", lambda **kw: None)
    payload = {"language": "python", "code": "print(1)"}
    codes = [client.post("/submit", json=payload, headers=auth_headers).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10
    assert codes[10] == 429


def test_websocket_is_pushed_through_real_redis(auth_headers, monkeypatch):
    """Bildirim gerçek Redis'ten geçmeli; yedek kontrol (30 sn) devreye girmeden sonuç gelmeli."""
    monkeypatch.setattr(main, "WS_FALLBACK_INTERVAL_SEC", 30)
    monkeypatch.setattr(main.run_code_in_sandbox, "apply_async", lambda **kw: None)
    task_id = client.post(
        "/submit", json={"language": "python", "code": "print(1)"}, headers=auth_headers
    ).json()["task_id"]

    with client.websocket_connect(f"/ws/{task_id}") as ws:
        ws.send_json({"api_key": auth_headers["X-API-Key"]})
        assert ws.receive_json()["status_code"] == "PENDING"

        db = SessionLocal()
        try:
            record = db.get(CodeSubmission, task_id)
            record.status, record.output = SubmissionStatus.SUCCESS, "1"
            db.commit()
        finally:
            db.close()
        started = time.monotonic()
        events.publish_change(task_id)
        assert ws.receive_json()["output"] == "1"
        assert time.monotonic() - started < 5


def test_unreachable_redis_does_not_break_result_delivery(auth_headers, monkeypatch):
    monkeypatch.setattr(main.run_code_in_sandbox, "apply_async", lambda **kw: None)
    task_id = client.post(
        "/submit", json={"language": "python", "code": "print(1)"}, headers=auth_headers
    ).json()["task_id"]

    monkeypatch.setattr(events.settings, "redis_port", 1)
    monkeypatch.setattr(events, "_publisher", None)
    events.publish_change(task_id)  # hata fırlatmamalı
    with client.websocket_connect(f"/ws/{task_id}") as ws:
        ws.send_json({"api_key": auth_headers["X-API-Key"]})
        assert ws.receive_json()["status_code"] == "PENDING"
