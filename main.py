"""Web server: dashboard API, WhatsApp webhook and demo controls."""
import base64
import binascii
import hashlib
import hmac
import json
import logging
import threading
import uuid
from datetime import datetime, timedelta
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

import automation, config, db, messaging, seed

log = logging.getLogger("crm")
STATIC = config.ROOT
stop_worker = threading.Event()


def worker():
    while not stop_worker.wait(3):
        try:
            automation.tick()
        except Exception:
            log.exception("Background worker error")


@asynccontextmanager
async def lifespan(_):
    db.init()
    seed.seed_knowledge()
    seed.seed_demo()
    # Vercel pauses the app between requests, so there the dashboard's refresh runs the timed work instead.
    thread = None
    if not config.ON_VERCEL:
        stop_worker.clear()
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
    yield
    if thread:
        stop_worker.set()
        thread.join(timeout=5)
    db.close()


app = FastAPI(title="WhatsApp CRM", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.url.path == "/webhook":  # checked by Meta's signature instead
        return await call_next(request)
    if config.ADMIN_PASSWORD:
        supplied = ""
        try:
            scheme, _, value = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() == "basic":
                supplied = base64.b64decode(value).decode().partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            pass
        if not hmac.compare_digest(supplied.encode(), config.ADMIN_PASSWORD.encode()):
            return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="CRM"'})
    # Other websites cannot set this header, so they cannot trigger actions in a logged-in browser.
    if request.method != "GET" and request.headers.get("x-crm") != "1":
        return JSONResponse({"detail": "Missing X-CRM header"}, 403)
    return await call_next(request)


@app.exception_handler(messaging.SendBlocked)
async def blocked(_, exc):
    return JSONResponse({"detail": str(exc)}, 409)


def need_contact(cid):
    c = messaging.contact(cid)
    if not c:
        raise HTTPException(404, "Contact not found")
    return c


def need_template(name):
    if name not in messaging.TEMPLATES:
        raise HTTPException(422, "Unknown template")


# --- WhatsApp webhook ---

@app.get("/webhook")
def verify_webhook(mode: str = Query("", alias="hub.mode"), token: str = Query("", alias="hub.verify_token"),
                   challenge: str = Query("", alias="hub.challenge")):
    if config.WA_VERIFY_TOKEN and mode == "subscribe" and hmac.compare_digest(
            token.encode(), config.WA_VERIFY_TOKEN.encode()):
        return PlainTextResponse(challenge)
    raise HTTPException(403)


@app.post("/webhook")
async def receive_webhook(request: Request, tasks: BackgroundTasks):
    raw = await request.body()
    expected = "sha256=" + hmac.new(config.WA_APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    given = request.headers.get("x-hub-signature-256", "")
    if not config.WA_APP_SECRET or not hmac.compare_digest(expected.encode(), given.encode()):
        raise HTTPException(403, "Bad signature")
    for entry in json.loads(raw).get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                if m.get("type") == "reaction" or not m.get("from"):
                    continue
                text = m["text"]["body"] if m.get("type") == "text" else f"[{m.get('type', 'message')}]"
                cid = messaging.save_inbound(m["from"], names.get(m["from"], ""), text, m["id"])
                if cid:  # reply after returning 200, so Meta does not time out and retry
                    tasks.add_task(automation.handle_inbound, cid, text)
            for s in value.get("statuses", []):
                errors = s.get("errors") or [{}]
                messaging.update_status(s["id"], s["status"], errors[0].get("title", ""))
    return {"ok": True}


# --- Dashboard ---

@app.get("/api/state")
def state():
    if config.ON_VERCEL:
        automation.tick(wait=False)
    contacts = db.rows("""SELECT c.*, m.body last_body, m.created_at last_at FROM contacts c
        LEFT JOIN messages m ON m.id=(SELECT MAX(id) FROM messages WHERE contact_id=c.id)
        ORDER BY c.needs_human DESC, COALESCE(m.created_at, 0) DESC""")
    for c in contacts:
        c["window_open"] = messaging.window_open(c)
    sent = db.one("""SELECT COUNT(*) total, COALESCE(SUM(CASE WHEN EXISTS(SELECT 1 FROM messages m
        WHERE m.contact_id=f.contact_id AND m.direction='in' AND m.created_at>f.sent_at) THEN 1 ELSE 0 END),0) replied
        FROM followups f WHERE f.status='sent' AND f.kind LIKE 'nudge%'""")
    campaigns = db.rows("SELECT * FROM campaigns ORDER BY id DESC")
    for c in campaigns:
        c["recipients"] = db.rows("""SELECT p.name, r.error, CASE WHEN r.status='sent' THEN m.status
            ELSE r.status END status FROM campaign_recipients r JOIN contacts p ON p.id=r.contact_id
            LEFT JOIN messages m ON m.id=r.message_id WHERE r.campaign_id=? ORDER BY r.id""", c["id"])
    return {
        "overview": overview(contacts),
        "business": config.BUSINESS, "mode": config.MODE, "llm": config.LLM_ON, "now": db.now(),
        "stages": automation.STAGES, "templates": messaging.TEMPLATES, "contacts": contacts,
        "followups": db.rows("""SELECT f.*, c.name FROM followups f JOIN contacts c ON c.id=f.contact_id
            ORDER BY f.status='pending' DESC, f.due_at LIMIT 200"""),
        "campaigns": campaigns, "knowledge": db.rows("SELECT * FROM knowledge ORDER BY id"),
        "nudges": sent,
    }


def overview(contacts):
    """Numbers for the Overview page."""
    now = db.now()
    today = datetime.fromtimestamp(now, messaging.IST).date()
    days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    per_day = {d: 0 for d in days}
    for c in contacts:
        d = datetime.fromtimestamp(c["created_at"], messaging.IST).date()
        if d in per_day:
            per_day[d] += 1
    replies = db.rows("""SELECT i.t AS first_in, (SELECT MIN(m.created_at) FROM messages m
        WHERE m.contact_id=i.contact_id AND m.direction='out' AND m.created_at>=i.t) AS first_out
        FROM (SELECT contact_id, MIN(created_at) AS t FROM messages WHERE direction='in' GROUP BY contact_id) AS i""")
    waits = [r["first_out"] - r["first_in"] for r in replies if r["first_out"] is not None]
    staff = {r["contact_id"] for r in db.rows("SELECT DISTINCT contact_id FROM messages WHERE sender='staff'")}
    talked = [c for c in contacts if c["last_in_at"]]
    by_bot = [c for c in talked if c["id"] not in staff and not c["needs_human"]]
    return {
        "days": [{"label": d.strftime("%a %d"), "count": per_day[d]} for d in days],
        "avg_reply": sum(waits) / len(waits) if waits else None,
        "by_bot": round(len(by_bot) / len(talked) * 100) if talked else None,
    }


@app.get("/api/contacts/{cid}/messages")
def messages(cid: int):
    need_contact(cid)
    return db.rows("SELECT * FROM (SELECT * FROM messages WHERE contact_id=? ORDER BY id DESC LIMIT 200) AS recent "
                   "ORDER BY id", cid)


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class TemplateIn(BaseModel):
    template: str


class Toggle(BaseModel):
    enabled: bool


class VisitIn(BaseModel):
    at: float


class ContactIn(BaseModel):
    stage: Optional[Literal["New", "Qualified", "Site visit", "Quote sent", "Won", "Lost"]] = None
    property: Optional[str] = Field(None, max_length=100)
    budget: Optional[str] = Field(None, max_length=100)
    notes: Optional[str] = Field(None, max_length=2000)


class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"\S")
    template: str
    audience: Literal["All", "New", "Qualified", "Site visit", "Quote sent", "Won", "Lost"]


class KnowledgeIn(BaseModel):
    question: str = Field(min_length=1, max_length=200)
    keywords: str = Field(min_length=1, max_length=300)
    answer: str = Field(min_length=1, max_length=700)


@app.post("/api/contacts/{cid}/reply")
def reply(cid: int, body: Text):
    if not messaging.window_open(need_contact(cid)):
        raise messaging.SendBlocked("The 24-hour window is closed. Send a template instead.")
    # Pause the AI before sending, so it cannot talk over the staff member.
    db.run("UPDATE contacts SET ai_enabled=0 WHERE id=?", cid)
    m = messaging.send_text(cid, body.text.strip(), "staff")
    if m["status"] != "failed":
        db.run("UPDATE contacts SET needs_human=0, human_reason='' WHERE id=?", cid)
        automation.schedule_nudges(cid)
    return m


@app.post("/api/contacts/{cid}/template")
def send_template(cid: int, body: TemplateIn):
    need_contact(cid)
    need_template(body.template)
    return messaging.send_template(cid, body.template, "staff")


@app.post("/api/contacts/{cid}/ai")
def toggle_ai(cid: int, body: Toggle):
    need_contact(cid)
    db.run("UPDATE contacts SET ai_enabled=?, needs_human=CASE WHEN ?=1 THEN 0 ELSE needs_human END WHERE id=?",
           int(body.enabled), int(body.enabled), cid)
    return {"ok": True}


@app.post("/api/contacts/{cid}/visit")
def visit(cid: int, body: VisitIn):
    need_contact(cid)
    if not db.now() < body.at < db.now() + 366 * 86400:
        raise HTTPException(422, "Choose a future time within a year")
    automation.confirm_visit(cid, body.at)
    return {"ok": True}


@app.patch("/api/contacts/{cid}")
def update_contact(cid: int, body: ContactIn):
    old = need_contact(cid)
    changes = body.model_dump(exclude_none=True)
    for field, value in changes.items():  # field names come from ContactIn, never from the user
        db.run(f"UPDATE contacts SET {field}=? WHERE id=?", value, cid)
    if "stage" in changes and changes["stage"] != old["stage"]:
        if changes["stage"] == "Quote sent":
            automation.schedule_nudges(cid)
        elif changes["stage"] not in automation.NUDGE_STAGES:
            automation.cancel_nudges(cid, "Moved to " + changes["stage"])
        if changes["stage"] == "Lost":
            db.run("UPDATE followups SET status='cancelled', reason='Moved to Lost' "
                   "WHERE contact_id=? AND status='pending'", cid)
    return {"ok": True}


@app.get("/api/campaigns/preview")
def preview(template: str, audience: str):
    need_template(template)
    people = automation.audience(audience, template)
    ok = [c["name"] for c, problem in people if not problem]
    marketing = messaging.TEMPLATES[template]["category"] == "marketing"
    return {"eligible": ok, "skipped": [{"name": c["name"], "reason": p} for c, p in people if p],
            "cost": round(len(ok) * config.MARKETING_RATE, 2) if marketing else None}


@app.post("/api/campaigns")
def campaign(body: CampaignIn):
    need_template(body.template)
    if messaging.TEMPLATES[body.template]["category"] != "marketing":
        raise HTTPException(422, "Campaigns must use a marketing template")
    automation.create_campaign(body.name.strip(), body.template, body.audience)
    automation.tick(wait=False)  # start sending now rather than waiting for the worker
    return {"ok": True}


@app.post("/api/knowledge")
def add_knowledge(body: KnowledgeIn):
    db.run("INSERT INTO knowledge(question,keywords,answer) VALUES(?,?,?)", body.question, body.keywords, body.answer)
    return {"ok": True}


@app.put("/api/knowledge/{kid}")
def edit_knowledge(kid: int, body: KnowledgeIn):
    db.run("UPDATE knowledge SET question=?, keywords=?, answer=? WHERE id=?",
           body.question, body.keywords, body.answer, kid)
    return {"ok": True}


@app.delete("/api/knowledge/{kid}")
def delete_knowledge(kid: int):
    db.run("DELETE FROM knowledge WHERE id=?", kid)
    return {"ok": True}


# --- Demo controls (switched off in live mode) ---

class SimMessage(Text):
    contact_id: Optional[int] = None
    name: str = Field("New customer", max_length=60)


class Advance(BaseModel):
    hours: int = Field(ge=1, le=168)


def demo_only():
    if config.MODE != "simulate":
        raise HTTPException(404)


@app.post("/api/sim/message")
def sim_message(body: SimMessage):
    """Same path as a real webhook: save the message, then let the automation handle it."""
    demo_only()
    wa_id = need_contact(body.contact_id)["wa_id"] if body.contact_id else "DEMO-" + uuid.uuid4().hex[:8]
    cid = messaging.save_inbound(wa_id, body.name, body.text, "sim-" + uuid.uuid4().hex)
    automation.handle_inbound(cid, body.text)
    return {"contact_id": cid}


@app.post("/api/sim/advance")
def sim_advance(body: Advance):
    demo_only()
    automation.advance_clock(body.hours)
    return {"ok": True}


@app.post("/api/sim/reset")
def sim_reset():
    demo_only()
    with automation.worker_lock:
        db.clear()
        seed.seed_knowledge()
        seed.seed_demo()
    return {"ok": True}


PAGES = {"index.html": "text/html", "style.css": "text/css", "app.js": "text/javascript"}


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html", media_type="text/html")


@app.get("/static/{name}")
def static_file(name: str):
    # Only these three files are served, so the Python source stays private.
    if name not in PAGES:
        raise HTTPException(404)
    return FileResponse(STATIC / name, media_type=PAGES[name])
