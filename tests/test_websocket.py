"""
/ws/{task_id} testleri: kimlik doğrulama ve sonucun iletilmesi. Postgres/Redis
gerekmez; DB yerine bellek içi SQLite, Redis yerine sahte bildirim kullanılır.
Gerçek Redis ile pub/sub testi: test_persistence.py.
"""
import asyncio
import time
from contextlib import asynccontextmanager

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

    @asynccontextmanager
    async def no_notifications(task_id):
        yield asyncio.sleep

    monkeypatch.setattr(main.events, "listen", no_notifications)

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


def set_status(Session, status, output=None):
    db = Session()
    record = db.get(CodeSubmission, "is-1")
    record.status, record.output = status, output
    db.commit()
    db.close()


def test_notification_triggers_update_without_waiting_for_fallback(ws_env, monkeypatch):
    client, Session, key = ws_env
    set_status(Session, SubmissionStatus.PENDING)

    @asynccontextmanager
    async def finish_then_notify(task_id):
        async def wait(timeout):
            set_status(Session, SubmissionStatus.SUCCESS, "bitti")

        yield wait

    monkeypatch.setattr(main.events, "listen", finish_then_notify)
    started = time.monotonic()
    with client.websocket_connect("/ws/is-1") as ws:
        ws.send_json({"api_key": key})
        assert ws.receive_json()["status_code"] == "PENDING"
        assert ws.receive_json()["output"] == "bitti"
    assert time.monotonic() - started < main.WS_FALLBACK_INTERVAL_SEC


def test_job_finished_while_subscribing_is_not_missed(ws_env, monkeypatch):
    """Abonelik kurulurken biten iş, sonraki DB okumasında görülmeli."""
    client, Session, key = ws_env
    set_status(Session, SubmissionStatus.PROCESSING)

    @asynccontextmanager
    async def finish_during_subscribe(task_id):
        set_status(Session, SubmissionStatus.SUCCESS, "bitti")
        yield asyncio.sleep

    monkeypatch.setattr(main.events, "listen", finish_during_subscribe)
    with client.websocket_connect("/ws/is-1") as ws:
        ws.send_json({"api_key": key})
        assert ws.receive_json()["output"] == "bitti"


def test_lost_notification_is_recovered_by_fallback(ws_env, monkeypatch):
    client, Session, key = ws_env
    set_status(Session, SubmissionStatus.PENDING)
    monkeypatch.setattr(main, "WS_FALLBACK_INTERVAL_SEC", 0.1)
    with client.websocket_connect("/ws/is-1") as ws:
        ws.send_json({"api_key": key})
        assert ws.receive_json()["status_code"] == "PENDING"
        set_status(Session, SubmissionStatus.SUCCESS, "bitti")
        assert ws.receive_json()["output"] == "bitti"


def test_subscription_is_released_when_client_leaves(ws_env, monkeypatch):
    client, Session, key = ws_env
    set_status(Session, SubmissionStatus.PENDING)
    released = []

    @asynccontextmanager
    async def tracked(task_id):
        try:
            yield asyncio.sleep
        finally:
            released.append(task_id)

    monkeypatch.setattr(main.events, "listen", tracked)
    started = time.monotonic()
    with client.websocket_connect("/ws/is-1") as ws:
        ws.send_json({"api_key": key})
        ws.receive_json()
    assert released == ["is-1"]
    assert time.monotonic() - started < main.WS_FALLBACK_INTERVAL_SEC
