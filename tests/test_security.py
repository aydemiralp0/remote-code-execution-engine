"""
API key doğrulama ve rate limit testleri. Postgres/Redis gerekmez:
DB yerine bellek içi SQLite, Redis yerine küçük bir sahte sayaç kullanılır.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
import manage_keys
import security
from database import Base
from main import app
from models import CodeSubmission


class FakeRedis:
    def __init__(self):
        self.counts = {}

    def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key, seconds):
        pass


@pytest.fixture
def env(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    fake_redis = FakeRedis()

    def override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[security.get_db] = override_db
    app.dependency_overrides[security.get_redis] = lambda: fake_redis

    queued = []
    monkeypatch.setattr(
        main.run_code_in_sandbox, "apply_async", lambda **kw: queued.append(kw)
    )
    monkeypatch.setattr(security.settings, "rate_limit_submit_per_minute", 3)

    yield TestClient(app), Session, queued
    app.dependency_overrides.pop(security.get_db, None)
    app.dependency_overrides.pop(security.get_redis, None)


def new_key(Session, owner="ali", name=None):
    db = Session()
    try:
        _, plain = manage_keys.create_key(db, owner, name)
        return plain
    finally:
        db.close()


PAYLOAD = {"language": "python", "code": "print(1)"}


def test_submit_without_key_is_401(env):
    client, _, queued = env
    r = client.post("/submit", json=PAYLOAD)
    assert r.status_code == 401
    assert queued == []


def test_submit_with_unknown_key_is_401(env):
    client, _, _ = env
    r = client.post("/submit", json=PAYLOAD, headers={"X-API-Key": "sk_yanlis"})
    assert r.status_code == 401


def test_submit_with_valid_key_succeeds_and_queues(env):
    client, Session, queued = env
    key = new_key(Session)
    r = client.post("/submit", json=PAYLOAD, headers={"X-API-Key": key})
    assert r.status_code == 200
    assert len(queued) == 1
    db = Session()
    assert db.query(CodeSubmission).count() == 1
    db.close()


def test_one_owner_can_have_multiple_working_keys(env):
    client, Session, _ = env
    k1 = new_key(Session, "ali", "laptop")
    k2 = new_key(Session, "ali", "ci")
    assert k1 != k2
    for k in (k1, k2):
        assert client.post("/submit", json=PAYLOAD, headers={"X-API-Key": k}).status_code == 200


def test_revoked_key_is_rejected_but_other_key_still_works(env):
    client, Session, _ = env
    k1 = new_key(Session, "ali", "laptop")
    k2 = new_key(Session, "ali", "ci")
    db = Session()
    key_id = manage_keys.list_keys(db, "ali")[0].id
    assert manage_keys.revoke_key(db, key_id) is True
    db.close()

    assert client.post("/submit", json=PAYLOAD, headers={"X-API-Key": k1}).status_code == 401
    assert client.post("/submit", json=PAYLOAD, headers={"X-API-Key": k2}).status_code == 200


def test_plain_key_is_not_stored(env):
    _, Session, _ = env
    key = new_key(Session)
    db = Session()
    stored = manage_keys.list_keys(db, None)[0]
    assert key not in (stored.key_hash, stored.id, stored.owner, stored.name or "")
    assert stored.key_hash == security.hash_api_key(key)
    db.close()


def test_rate_limit_returns_429_with_retry_after(env):
    client, Session, _ = env
    key = new_key(Session)
    headers = {"X-API-Key": key, "X-Real-IP": "1.2.3.4"}
    for _ in range(3):
        assert client.post("/submit", json=PAYLOAD, headers=headers).status_code == 200
    r = client.post("/submit", json=PAYLOAD, headers=headers)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0


def test_rate_limit_is_per_ip(env):
    client, Session, _ = env
    key = new_key(Session)
    for _ in range(3):
        client.post("/submit", json=PAYLOAD, headers={"X-API-Key": key, "X-Real-IP": "1.1.1.1"})
    blocked = client.post("/submit", json=PAYLOAD, headers={"X-API-Key": key, "X-Real-IP": "1.1.1.1"})
    other = client.post("/submit", json=PAYLOAD, headers={"X-API-Key": key, "X-Real-IP": "2.2.2.2"})
    assert blocked.status_code == 429
    assert other.status_code == 200


def test_failed_auth_attempts_also_count_toward_rate_limit(env):
    client, _, _ = env
    headers = {"X-API-Key": "sk_tahmin", "X-Real-IP": "9.9.9.9"}
    codes = [client.post("/submit", json=PAYLOAD, headers=headers).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


@pytest.mark.parametrize("path", ["/history", "/result/yok"])
@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "sk_yanlis"}])
def test_read_endpoints_require_valid_key(env, path, headers):
    client, _, _ = env
    assert client.get(path, headers=headers).status_code == 401


def test_result_for_unknown_task_is_404(env):
    client, Session, _ = env
    assert client.get("/result/yok", headers={"X-API-Key": new_key(Session)}).status_code == 404


def test_submissions_are_visible_only_to_their_owner(env):
    client, Session, _ = env
    laptop = {"X-API-Key": new_key(Session, "ali", "laptop")}
    ci = {"X-API-Key": new_key(Session, "ali", "ci")}
    other = {"X-API-Key": new_key(Session, "veli")}
    task_id = client.post("/submit", json=PAYLOAD, headers=laptop).json()["task_id"]

    # Aynı sahibin diğer anahtarı da görür.
    for headers in (laptop, ci):
        assert client.get(f"/result/{task_id}", headers=headers).status_code == 200
        assert [i["task_id"] for i in client.get("/history", headers=headers).json()] == [task_id]

    assert client.get(f"/result/{task_id}", headers=other).status_code == 404
    assert client.get("/history", headers=other).json() == []


def test_history_survives_key_rotation(env):
    client, Session, _ = env
    old = new_key(Session, "ali", "eski")
    client.post("/submit", json=PAYLOAD, headers={"X-API-Key": old})
    db = Session()
    manage_keys.revoke_key(db, manage_keys.list_keys(db, "ali")[0].id)
    db.close()

    new = new_key(Session, "ali", "yeni")
    assert client.get("/history", headers={"X-API-Key": old}).status_code == 401
    assert len(client.get("/history", headers={"X-API-Key": new}).json()) == 1


def test_submissions_without_owner_are_hidden(env):
    client, Session, _ = env
    db = Session()
    db.add(CodeSubmission(id="eski", language="python", code="", status="SUCCESS"))
    db.commit()
    db.close()
    headers = {"X-API-Key": new_key(Session)}
    assert client.get("/history", headers=headers).json() == []
    assert client.get("/result/eski", headers=headers).status_code == 404


def test_history_timestamps_include_utc_offset(env):
    client, Session, _ = env
    key = new_key(Session)
    client.post("/submit", json=PAYLOAD, headers={"X-API-Key": key})
    assert client.get("/history", headers={"X-API-Key": key}).json()[0]["created_at"].endswith("+00:00")


@pytest.mark.parametrize("limit, expected", [(-1, 422), (0, 422), (1, 200), (1000, 200)])
def test_history_limit_validation(env, limit, expected):
    client, Session, _ = env
    headers = {"X-API-Key": new_key(Session)}
    assert client.get(f"/history?limit={limit}", headers=headers).status_code == expected
