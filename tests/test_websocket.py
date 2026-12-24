"""
/ws/{task_id} testleri: kimlik doğrulama ve sonucun iletilmesi. Postgres/Redis
gerekmez; DB yerine bellek içi SQLite kullanılır.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
import manage_keys
from database import Base
from models import ApiKey, CodeSubmission, SubmissionStatus


@pytest.fixture
def ws_env(monkeypatch):
    """(client, Session, ali'nin anahtarı); 'is-1' ali'ye ait, bitmiş bir gönderim."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(main, "SessionLocal", Session)
    monkeypatch.setattr(main, "WS_AUTH_TIMEOUT_SEC", 0.2)

    db = Session()
    record, plain = manage_keys.create_key(db, "ali", None)
    db.add(
        CodeSubmission(
            id="is-1",
            language="python",
            code="print(1)",
            output="1",
            status=SubmissionStatus.SUCCESS,
            api_key_id=record.id,
        )
    )
    db.commit()
    db.close()
    return TestClient(main.app), Session, plain


def test_owner_receives_result(ws_env):
    client, _, key = ws_env
    with client.websocket_connect("/ws/is-1") as ws:
        ws.send_json({"api_key": key})
        body = ws.receive_json()
    assert (body["status_code"], body["output"]) == ("SUCCESS", "1")


@pytest.mark.parametrize(
    "first_message",
    ['{"api_key": "sk_yanlis"}', '{"api_key": 5}', "{}", "[]", "json degil", None],
)
def test_invalid_or_missing_key_gets_no_result(ws_env, first_message):
    client, _, _ = ws_env
    with client.websocket_connect("/ws/is-1") as ws:
        if first_message is not None:  # None: istemci hiç anahtar göndermiyor
            ws.send_text(first_message)
        assert "API anahtarı" in ws.receive_json()["error"]
        assert ws.receive()["code"] == 1008


def test_revoked_key_gets_no_result(ws_env):
    client, Session, key = ws_env
    db = Session()
    manage_keys.revoke_key(db, db.query(ApiKey).one().id)
    db.close()
    with client.websocket_connect("/ws/is-1") as ws:
        ws.send_json({"api_key": key})
        assert "API anahtarı" in ws.receive_json()["error"]


def test_other_owner_cannot_see_result(ws_env):
    client, Session, _ = ws_env
    db = Session()
    _, other = manage_keys.create_key(db, "veli", None)
    db.close()
    with client.websocket_connect("/ws/is-1") as ws:
        ws.send_json({"api_key": other})
        assert ws.receive_json() == {"error": "Bilet numarası bulunamadı."}
