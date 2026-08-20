"""
Gerçek bir Postgres ve Redis'e ihtiyaç duyan testler. Bunlar `@pytest.mark.integration`
ile işaretli — CI, migration'ları uyguladıktan sonra bu testleri servis
konteynerleriyle (bkz. .github/workflows/ci.yml) çalıştırır.

Lokal olarak çalıştırmak için:
    docker compose up -d db redis
    alembic upgrade head
    pytest -m integration
"""
import pytest
from fastapi.testclient import TestClient

from main import app

client = TestClient(app)

pytestmark = pytest.mark.integration


def test_submit_creates_pending_and_result_is_retrievable():
    response = client.post("/submit", json={"language": "python", "code": "print(1)"})
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    assert task_id

    result = client.get(f"/result/{task_id}")
    assert result.status_code == 200
    body = result.json()
    assert body["task_id"] == task_id
    assert body["language"] == "python"
    # CI'da worker/Celery çalışmıyor, bu yüzden görev hiç işlenmeden
    # "Bekliyor" (PENDING) durumunda kalır — burada test ettiğimiz şey
    # kalıcılık (persistence) katmanı, kod çalıştırma akışı değil.
    assert body["status_code"] == "PENDING"


def test_result_for_unknown_task_id_returns_404():
    response = client.get("/result/does-not-exist")
    assert response.status_code == 404


def test_history_includes_recent_submission():
    submit_response = client.post(
        "/submit", json={"language": "cpp", "code": "int main(){return 0;}"}
    )
    task_id = submit_response.json()["task_id"]

    history = client.get("/history?limit=50")
    assert history.status_code == 200
    task_ids = [item["task_id"] for item in history.json()]
    assert task_id in task_ids
