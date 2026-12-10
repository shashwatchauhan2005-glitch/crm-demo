import hashlib
import hmac
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ.update(MODE="simulate",
                  ADMIN_PASSWORD="", LLM_BASE_URL="", LLM_API_KEY="", LLM_MODEL="", WA_APP_SECRET="secret")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx
import pytest
from fastapi.testclient import TestClient

import ai, automation, config, db, messaging
from main import app


@pytest.fixture
def client():
    with TestClient(app, headers={"X-CRM": "1"}) as c:
        c.post("/api/sim/reset")
        yield c


def say(client, text, cid=None):
    r = client.post("/api/sim/message", json={"contact_id": cid, "text": text, "name": "Test Person"})
    assert r.status_code == 200, r.text
    return r.json()["contact_id"]


def last(cid):
    return db.one("SELECT * FROM messages WHERE contact_id=? ORDER BY id DESC LIMIT 1", cid)


def followups(cid):
    return {f["kind"]: f["status"] for f in db.rows("SELECT * FROM followups WHERE contact_id=?", cid)}


def test_enquiry_to_confirmed_visit_and_reminder(client):
    cid = say(client, "Hi")
    assert "What would you like designed" in last(cid)["body"]
    say(client, "3bhk", cid)
    assert "budget" in last(cid)["body"]
    say(client, "How much for 3 BHK?", cid)
    assert "₹8 lakh" in last(cid)["body"]
    assert messaging.contact(cid)["budget"] == ""
    say(client, "12 lakh", cid)
    c = messaging.contact(cid)
    assert (c["stage"], c["property"], c["budget"]) == ("Qualified", "3 BHK", "12 lakh")
    say(client, "Saturday morning", cid)
    c = messaging.contact(cid)
    assert (c["stage"], c["human_reason"]) == ("Site visit", "Confirm site visit")
    assert client.post(f"/api/contacts/{cid}/visit", json={"at": db.now() + 72 * 3600}).status_code == 200
    assert followups(cid)["visit_reminder"] == "pending"
    client.post("/api/sim/advance", json={"hours": 49})
    assert followups(cid)["visit_reminder"] == "sent"
    assert last(cid)["kind"] == "template"


def test_unknown_question_and_discount_go_to_a_person(client):
    for text in ("Do you sell bicycles?", "Can you give a discount?"):
        cid = say(client, text)
        c = messaging.contact(cid)
        assert c["needs_human"] == 1 and c["ai_enabled"] == 0


def test_reply_cancels_nudges(client):
    cid = say(client, "Hi")
    assert followups(cid) == {"nudge_1": "pending", "nudge_2": "pending"}
    client.post("/api/sim/advance", json={"hours": 24})
    assert followups(cid) == {"nudge_1": "sent", "nudge_2": "pending"}
    say(client, "I want to talk to a person", cid)
    assert "pending" not in followups(cid).values()


def test_second_nudge_needs_opt_in(client):
    cold, warm = say(client, "Hi"), say(client, "Hi")
    say(client, "OFFERS", warm)
    say(client, "2 BHK", warm)
    client.post("/api/sim/advance", json={"hours": 80})
    assert followups(cold)["nudge_2"] == "skipped"
    assert followups(warm)["nudge_2"] == "sent"


def test_stop_works_even_when_ai_is_paused(client):
    cid = say(client, "OFFERS")
    client.post(f"/api/contacts/{cid}/ai", json={"enabled": False})
    say(client, "stop", cid)
    c = messaging.contact(cid)
    assert (c["opt_in"], c["stopped"]) == (0, 1)
    assert client.post(f"/api/contacts/{cid}/template", json={"template": "enquiry_update"}).status_code == 409


def test_24_hour_window(client):
    cid = say(client, "Hi")
    assert client.post(f"/api/contacts/{cid}/reply", json={"text": "Hello"}).status_code == 200
    assert messaging.contact(cid)["ai_enabled"] == 0
    client.post("/api/sim/advance", json={"hours": 25})
    assert client.post(f"/api/contacts/{cid}/reply", json={"text": "Hello"}).status_code == 409
    assert client.post(f"/api/contacts/{cid}/template", json={"template": "enquiry_update"}).status_code == 200


def test_campaign_only_reaches_opted_in(client):
    r = client.post("/api/campaigns", json={"name": "Offer", "template": "seasonal_offer", "audience": "All"})
    assert r.status_code == 200
    automation.tick()
    people = client.get("/api/state").json()["campaigns"][0]["recipients"]
    assert {p["name"] for p in people if p["status"] == "delivered"} == {"Riya Mehta", "Sana Shaikh", "Vikram Rao"}
    assert {p["name"] for p in people if p["status"] == "skipped"} == {"Arjun Nair", "Neha Kulkarni"}


def webhook(client, body, secret="secret"):
    raw = json.dumps(body).encode()
    sign = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/webhook", content=raw, headers={"X-Hub-Signature-256": sign}).status_code


def test_webhook_signature_duplicates_and_statuses(client):
    body = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "T1", "profile": {"name": "Web Hook"}}],
        "messages": [{"from": "T1", "id": "wamid.1", "type": "text", "text": {"body": "Hi"}}]}}]}]}
    assert webhook(client, body, "wrong") == 403
    assert webhook(client, body) == 200
    assert webhook(client, body) == 200
    c = db.one("SELECT * FROM contacts WHERE wa_id='T1'")
    sent = db.rows("SELECT * FROM messages WHERE contact_id=? ORDER BY id", c["id"])
    assert len(sent) == 2  # one message in, one reply out
    for status in ("read", "delivered"):
        webhook(client, {"entry": [{"changes": [{"value": {"statuses": [{"id": sent[1]["wa_id"], "status": status}]}}]}]})
    assert last(c["id"])["status"] == "read"


def test_llm_guardrail_and_fallback(client, monkeypatch):
    monkeypatch.setattr(config, "LLM_ON", True)
    monkeypatch.setattr(ai, "ask_llm", lambda *_: "Only ₹3 lakh for you!")
    assert ai.answer(1, "price?") is None
    monkeypatch.setattr(ai, "ask_llm", lambda *_: "It takes 8-10 weeks with a 5 year warranty.")
    assert ai.answer(1, "how long?")
    monkeypatch.setattr(ai, "ask_llm", lambda *_: "A 3 BHK starts at ₹8 lakh.")
    assert ai.answer(1, "price?") == "A 3 BHK starts at ₹8 lakh."

    def down(*_):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(ai, "ask_llm", down)
    assert "₹5 lakh" in ai.answer(1, "what is the price?")


def test_password_and_cross_site_protection(client, monkeypatch):
    assert client.post("/api/sim/reset", headers={"X-CRM": ""}).status_code == 403
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "pw")
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state", auth=("admin", "pw")).status_code == 200
