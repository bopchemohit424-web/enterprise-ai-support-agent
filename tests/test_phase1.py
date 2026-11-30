from pathlib import Path
from time import time
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import digest, verify_password
from app.core.settings import database_path
from app.db import make_engine
from app.main import app
from app.models import LoginSession, Order, User
from app.seed import seed


ROOT = Path(__file__).resolve().parents[1]
API = "/api/v1"
NOVA = "nova@example.test"
RIVER = "river@example.test"


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_DB_PATH", str(tmp_path / "test.sqlite3"))
    config = Config(ROOT / "alembic.ini")
    command.upgrade(config, "head")
    engine = make_engine(database_path())
    try:
        with Session(engine) as db:
            credentials = seed(db)
        yield engine, credentials
    finally:
        engine.dispose()


@pytest.fixture
def client(demo):
    with TestClient(app) as client:
        yield client


def login(client, login, password):
    return client.post(f"{API}/auth/token", json={"login": login, "password": password})


def headers_for(client, demo, name=NOVA):
    response = login(client, name, demo[1][name])
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_auth_stores_only_digest_and_expires(client, demo):
    response = login(client, NOVA, demo[1][NOVA])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["expires_in"] == 1800
    token = response.json()["access_token"]
    with Session(demo[0]) as db:
        session = db.scalar(select(LoginSession))
        assert session.token_digest == digest(token)
        assert session.token_digest != token
        session.expires_at = int(time()) - 1
        db.commit()
    assert client.get(f"{API}/conversations", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_wrong_and_unknown_credentials_match(client):
    wrong = login(client, NOVA, "wrong password")
    unknown = login(client, "unknown@example.test", "wrong password")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert wrong.headers["www-authenticate"] == "Bearer"


def test_validation_omits_password(client):
    password = "fictional-sensitive-value"
    response = client.post(f"{API}/auth/token", json={"login": "", "password": password, "other": password})
    assert response.status_code == 422
    assert password not in response.text


def test_customer_role_and_active_flag_checked_per_request(client, demo):
    headers = headers_for(client, demo)
    with Session(demo[0]) as db:
        user = db.scalar(select(User).where(User.login == NOVA))
        user.role = "staff"
        db.commit()
        assert client.get(f"{API}/conversations", headers=headers).status_code == 403
        user.active = False
        db.commit()
    assert client.get(f"{API}/conversations", headers=headers).status_code == 401


def test_tracking_events_and_missing_shipment(client, demo):
    headers = headers_for(client, demo)
    delivered = client.get(f"{API}/orders/DEMO-1001/tracking", headers=headers)
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "delivered"
    assert [event["status"] for event in delivered.json()["shipments"][0]["events"]] == [
        "label_created", "in_transit", "delivered",
    ]
    processing = client.get(f"{API}/orders/DEMO-1002/tracking", headers=headers)
    assert processing.json()["shipments"] == []


@pytest.mark.parametrize(
    "account,ref,status,amount",
    [(NOVA, "DEMO-1001", "captured", 4299), (NOVA, "DEMO-1002", "pending", 1599),
     (RIVER, "DEMO-2001", "failed", 2599), (RIVER, "DEMO-2002", "unrecorded", None)],
)
def test_payment_status(client, demo, account, ref, status, amount):
    response = client.get(f"{API}/orders/{ref}/payment", headers=headers_for(client, demo, account))
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == status
    if amount is None:
        assert data["latest_payment"] is None
    else:
        assert data["latest_payment"]["amount_minor"] == amount
        assert data["latest_payment"]["currency"] == "USD"


@pytest.mark.parametrize("resource", ["tracking", "payment"])
def test_order_access_is_scoped(client, demo, resource):
    foreign_path = f"{API}/orders/DEMO-2001/{resource}"
    assert client.get(foreign_path).status_code == 401
    nova = headers_for(client, demo)
    foreign = client.get(foreign_path, headers=nova)
    unknown = client.get(f"{API}/orders/UNKNOWN/{resource}", headers=nova)
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json()
    assert client.get(foreign_path, headers=headers_for(client, demo, RIVER)).status_code == 200


def test_history_persists_and_pages(demo):
    with TestClient(app) as client:
        headers = headers_for(client, demo)
        created = client.post(f"{API}/conversations", headers=headers)
        assert created.status_code == 201
        conversation_id = created.json()["id"]
        path = f"{API}/conversations/{conversation_id}/messages"
        for message in ("Where is my order?", "Thanks."):
            added = client.post(path, json={"text": message}, headers=headers)
            assert added.status_code == 201
            assert added.json()["author"] == "customer"

    with TestClient(app) as restarted:
        listed = restarted.get(f"{API}/conversations", headers=headers)
        assert [row["id"] for row in listed.json()] == [conversation_id]
        first = restarted.get(path, params={"limit": 1}, headers=headers).json()
        second = restarted.get(path, params={"after": first["next_cursor"]}, headers=headers).json()
        assert [first["messages"][0]["text"], second["messages"][0]["text"]] == [
            "Where is my order?", "Thanks.",
        ]
        assert second["next_cursor"] is None


def test_history_ownership_and_message_validation(client, demo):
    nova = headers_for(client, demo)
    river = headers_for(client, demo, RIVER)
    created = client.post(f"{API}/conversations", headers=nova)
    path = f"{API}/conversations/{created.json()['id']}/messages"
    assert client.get(path, headers=river).json() == client.get(
        f"{API}/conversations/{uuid4()}/messages", headers=river
    ).json()
    assert client.get(path, headers=river).status_code == 404
    assert client.post(path, headers=river, json={"text": "foreign write"}).status_code == 404
    assert client.get(f"{API}/conversations", headers=river).json() == []
    assert client.post(path, headers=nova, json={"text": "   "}).status_code == 422
    assert client.post(path, headers=nova, json={"text": "hello", "author": "staff"}).status_code == 422
    assert client.get(path, headers=nova, params={"after": 2**63}).status_code == 422
    assert client.get(path, headers=nova).json() == {"messages": [], "next_cursor": None}


def test_seed_is_repeatable_and_passwords_are_hashed(demo):
    with Session(demo[0]) as db:
        assert seed(db) == {}
        users = db.scalars(select(User)).all()
        assert len(users) == 2
        for user in users:
            assert user.password_hash.startswith("scrypt-v1$")
            assert verify_password(demo[1][user.login], user.password_hash)
        assert len(db.scalars(select(Order)).all()) == 4


def test_foreign_keys_are_enforced(demo):
    with Session(demo[0]) as db:
        db.add(Order(
            customer_id=999, public_ref="ORPHAN", status="placed",
            placed_at=0, total_minor=0, currency="USD",
        ))
        with pytest.raises(IntegrityError):
            db.commit()


def test_sqlite_path_rejects_onedrive(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_DB_PATH", str(tmp_path / "OneDrive - Fictional" / "db.sqlite3"))
    with pytest.raises(ValueError, match="outside OneDrive"):
        database_path()


def test_migration_round_trip_and_schema_match(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_DB_PATH", str(tmp_path / "migration.sqlite3"))
    config = Config(ROOT / "alembic.ini")
    command.upgrade(config, "head")
    command.check(config)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    command.check(config)
