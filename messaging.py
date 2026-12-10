"""Every outgoing WhatsApp message passes through here, so the rules live in one place."""
import uuid
from datetime import datetime, timedelta, timezone

import httpx

import config, db

IST = timezone(timedelta(hours=5, minutes=30))
WINDOW = 24 * 3600

# In live mode, templates with these names and texts must be approved by Meta first.
TEMPLATES = {
    "enquiry_update": {"category": "utility", "label": "Update on enquiry",
                       "body": "Hi {{1}}, we have an update on your interior design enquiry. Reply here to continue."},
    "visit_reminder": {"category": "utility", "label": "Visit reminder",
                       "body": "Hi {{1}}, a reminder that your site visit is on {{2}}. Reply here if you need to change it."},
    "design_followup": {"category": "marketing", "label": "Design follow-up",
                        "body": "Hi {{1}}, still planning your new space? We can share ideas for your budget. Reply STOP to opt out."},
    "seasonal_offer": {"category": "marketing", "label": "Seasonal offer",
                       "body": "Hi {{1}}, book a design consultation this month and get a free 3D view of one room. Reply STOP to opt out."},
}


class SendBlocked(Exception):
    """The message would break a WhatsApp or consent rule."""


def contact(cid):
    return db.one("SELECT * FROM contacts WHERE id=?", cid)


def first_name(c):
    return (c["name"].split() or ["there"])[0]


def format_time(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%a %d %b, %I:%M %p")


def window_open(c):
    return bool(c["last_in_at"]) and db.now() - c["last_in_at"] < WINDOW


def template_problem(c, name):
    if c["stopped"]:
        return "Customer opted out"
    if TEMPLATES[name]["category"] == "marketing" and not c["opt_in"]:
        return "No marketing opt-in"
    return ""


def send_text(cid, body, sender):
    c = contact(cid)
    if not window_open(c):
        raise SendBlocked("The 24-hour window is closed. Send a template instead.")
    return _deliver(c, body, sender, "text", {"type": "text", "text": {"body": body}})


def send_template(cid, name, sender):
    c = contact(cid)
    problem = template_problem(c, name)
    if problem:
        raise SendBlocked(problem)
    values = [first_name(c)]
    if name == "visit_reminder":
        if not c["visit_at"]:
            raise SendBlocked("No visit is booked")
        values.append(format_time(c["visit_at"]))
    body = TEMPLATES[name]["body"]
    for i, value in enumerate(values, 1):
        body = body.replace("{{%d}}" % i, value)
    payload = {"type": "template", "template": {
        "name": name, "language": {"code": "en"},
        "components": [{"type": "body", "parameters": [{"type": "text", "text": v} for v in values]}]}}
    return _deliver(c, body, sender, "template", payload)


def _deliver(c, body, sender, kind, payload):
    mid = db.insert("INSERT INTO messages(contact_id,direction,sender,kind,body,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?)", c["id"], "out", sender, kind, body, "sending", db.now())
    try:
        wa_id, status = _transport(c["wa_id"], payload)
        db.run("UPDATE messages SET wa_id=?, status=? WHERE id=?", wa_id, status, mid)
    except (httpx.HTTPError, KeyError, ValueError, IndexError) as exc:
        detail = str(exc)
        if isinstance(exc, httpx.HTTPStatusError):
            detail = exc.response.text
        db.run("UPDATE messages SET status='failed', error=? WHERE id=?", detail[:300], mid)
    return db.one("SELECT * FROM messages WHERE id=?", mid)


def _transport(to, payload):
    if config.MODE == "simulate":
        return "sim-" + uuid.uuid4().hex, "delivered"
    url = f"https://graph.facebook.com/{config.WA_API_VERSION}/{config.WA_PHONE_NUMBER_ID}/messages"
    response = httpx.post(url, timeout=15, headers={"Authorization": f"Bearer {config.WA_TOKEN}"},
                          json={"messaging_product": "whatsapp", "to": to, **payload})
    response.raise_for_status()
    return response.json()["messages"][0]["id"], "sent"


def save_inbound(wa_id, name, body, message_id):
    """Store an incoming message. Returns the contact id, or None for a duplicate webhook."""
    now = db.now()
    db.run("INSERT INTO contacts(wa_id,name,created_at) VALUES(?,?,?) ON CONFLICT(wa_id) DO NOTHING",
           wa_id, name.strip() or "Customer", now)
    c = db.one("SELECT * FROM contacts WHERE wa_id=?", wa_id)
    added = db.run("INSERT INTO messages(contact_id,direction,sender,body,wa_id,status,created_at) "
                   "VALUES(?,'in','customer',?,?,'received',?) ON CONFLICT(wa_id) DO NOTHING",
                   c["id"], body, message_id, now)
    if not added:
        return None  # WhatsApp can deliver the same webhook more than once
    db.run("UPDATE contacts SET last_in_at=? WHERE id=?", now, c["id"])
    return c["id"]


RANK = {"sending": 0, "sent": 1, "delivered": 2, "read": 3, "failed": 4}


def update_status(wa_id, status, error=""):
    """Apply a delivery receipt. Receipts can arrive out of order, so never move backwards."""
    m = db.one("SELECT * FROM messages WHERE wa_id=? AND direction='out'", wa_id)
    if m and RANK.get(status, -1) > RANK.get(m["status"], 0):
        db.run("UPDATE messages SET status=?, error=? WHERE id=?", status, error[:300], m["id"])
