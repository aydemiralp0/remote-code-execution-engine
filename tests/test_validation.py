"""
DB/Redis'e hiç dokunmayan, sadece giriş doğrulama mantığını test eden
testler. Bunlar her ortamda (lokal, CI, Docker olmadan) hızlıca çalışır.
"""
from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


def test_submit_rejects_unsupported_language():
    """Desteklenmeyen dil, DB'ye/kuyruğa hiç gitmeden 400 ile reddedilmeli.

    NOT: Buradaki dil kasıtlı olarak gerçekçi bir uydurma isim
    ("brainfck-9000") — projeye zamanla yeni diller eklendikçe (bkz.
    worker.py LANGUAGE_CONFIG) bu test, gerçekten desteklenen bir dili
    "desteklenmiyor" varsayıp kırılmasın diye."""
    response = client.post(
        "/submit", json={"language": "brainfck-9000", "code": "console.log(1)"}
    )
    assert response.status_code == 400
    assert "Desteklenmeyen dil" in response.json()["detail"]


def test_submit_missing_fields_returns_422():
    """Zorunlu alanlar eksikse FastAPI/Pydantic otomatik 422 dönmeli."""
    response = client.post("/submit", json={"language": "python"})
    assert response.status_code == 422


def test_submit_missing_body_returns_422():
    response = client.post("/submit", json={})
    assert response.status_code == 422
