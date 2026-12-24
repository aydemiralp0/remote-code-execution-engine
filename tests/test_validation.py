"""
DB/Redis'e hiç dokunmayan, sadece giriş doğrulama mantığını test eden
testler. Bunlar her ortamda (lokal, CI, Docker olmadan) hızlıca çalışır.
"""
import pytest
from fastapi.testclient import TestClient

import security
from main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def skip_auth_and_rate_limit():
    """Bu dosya sadece istek doğrulamasını (dil/alan kontrolü) test ediyor; auth
    ve rate limit ayrı test ediliyor (bkz. test_security.py). Redis/DB
    gerektirmemeleri için burada devre dışı bırakıp test sonunda geri alıyoruz."""
    app.dependency_overrides[security.require_api_key] = lambda: None
    app.dependency_overrides[security.rate_limit_submit] = lambda: None
    yield
    app.dependency_overrides.pop(security.require_api_key, None)
    app.dependency_overrides.pop(security.rate_limit_submit, None)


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


def test_submit_rejects_nul_character_in_code():
    response = client.post("/submit", json={"language": "python", "code": "print(1)\x00"})
    assert response.status_code == 400
    assert "NUL" in response.json()["detail"]
