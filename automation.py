"""The bot's decisions, follow-ups, visit reminders and campaign sending."""
import re
import threading
from collections import defaultdict

import ai, config, db
from messaging import (SendBlocked, contact, first_name, format_time, send_template,
                        send_text, template_problem)

HOUR = 3600
STAGES = ["New", "Qualified", "Site visit", "Quote sent", "Won", "Lost"]
NUDGE_STAGES = ("New", "Qualified", "Quote sent")

contact_locks = defaultdict(threading.RLock)  # one message at a time per customer
worker_lock = threading.Lock()

HUMAN = re.compile(r"\b(human|agent|real person|call me|talk to (someone|a person|your team)|"
                   r"speak to|discount|negotiat\w*|best price|cheaper|refund|complain\w*|cancel)\b", re.I)
QUESTION = re.compile(r"\?|^(what|how|do|does|can|is|are|where|when|which|who|will)\b|"
                      r"\b(price|cost|charges?|rates?|timings?|warranty|address|emi)\b", re.I)
BOOKING = re.compile(r"\b(book|schedule|appointment|visit on|come (over|and see))\b", re.I)
DAY = re.compile(r"\b(today|tomorrow|weekend|weekday|(mon|tues?|wed(nes)?|thu(rs)?|fri|sat(ur)?|sun)(day)?|"
                 r"morning|afternoon|evening|\d{1,2}\s*(am|pm))\b", re.I)
GREETING = re.compile(r"^\s*(hi+|hello|hey|namaste|good (morning|afternoon|evening))\b", re.I)
PROPERTY = re.compile(r"\b([1-5]\s*bhk|villa|office|shop|modular kitchen|kitchen|wardrobe|bedroom|"
                      r"living room|full home)\b", re.I)
BUDGET = re.compile(r"(?:₹|rs\.?)?\s*\d[\d,.]*\s*(?:(?:-|to)\s*\d[\d,.]*\s*)?(?:lakhs?|lacs?|l|k|crores?|cr)\b"
                    r"|(?:₹|rs\.?)?\s*\d[\d,]{4,}", re.I)


# --- Incoming messages ---

def handle_inbound(cid, text):
    """Runs after the customer's message has been saved."""
    with contact_locks[cid]:
        cancel_nudges(cid, "Customer replied")
        word = text.strip().strip(".!").upper()
        if word in ("STOP", "UNSUBSCRIBE"):
            set_consent(cid, False, "Customer sent " + word)
            send_text(cid, "Done. You won't get offers or automatic reminders from us. "
                           "You can still message us any time.", "ai")
            return
        if word == "OFFERS":
            set_consent(cid, True, "Customer sent OFFERS")
            send_text(cid, "Thanks! We'll share design offers now and then. Reply STOP to opt out.", "ai")
            return

        c = contact(cid)
        if not c["ai_enabled"]:
            db.run("UPDATE contacts SET needs_human=1, human_reason=CASE WHEN needs_human=1 "
                   "THEN human_reason ELSE 'New message' END WHERE id=?", cid)
            return

        reply, handoff = decide(c, text)
        # A staff member may have taken over while the AI was thinking.
        if not contact(cid)["ai_enabled"]:
            return
        if handoff:
            db.run("UPDATE contacts SET ai_enabled=0, needs_human=1, human_reason=? WHERE id=?", handoff, cid)
        send_text(cid, reply, "ai")
        schedule_nudges(cid)


def decide(c, text):
    """Returns (reply, handoff reason or '')."""
    cid = c["id"]
    if text.startswith("[") and text.endswith("]"):
        return "Thanks, I've passed this to our team. They'll reply here.", "Sent a file"
    if HUMAN.search(text):
        return "Sure, I'm passing this to our team. Someone will reply here.", "Needs a person"

    day = DAY.search(text)
    said_yes = re.match(r"\s*(yes|yeah|yep|sure|ok|okay|haan)\b", text, re.I)
    if BOOKING.search(text) or (c["expecting"] == "visit" and not QUESTION.search(text) and (day or said_yes)):
        db.run("UPDATE contacts SET preferred_visit=?, stage=CASE WHEN stage IN ('New','Qualified') "
               "THEN 'Site visit' ELSE stage END, expecting='' WHERE id=?", text[:120], cid)
        return (f"Great, {first_name(c)}. I've noted your site visit request. "
                "Our team will confirm the exact time here."), "Confirm site visit"

    learned = learn_details(c, text)
    c = contact(cid)
    if QUESTION.search(text):
        found = ai.answer(cid, text)
        if not found:
            return "Good question. I'm checking with our team and they'll reply here.", "Question not in answers"
        return join(found, next_question(c)), ""
    if c["expecting"] == "visit" and not learned and re.match(r"\s*(no|not now|later|nope)\b", text, re.I):
        db.run("UPDATE contacts SET expecting='done' WHERE id=?", cid)
        return "No problem. Message us whenever you're ready.", ""
    if GREETING.search(text) or not c["expecting"]:
        hello = (f"Hi {first_name(c)}, welcome to {config.BUSINESS}! I'm the automated assistant. "
                 "Reply OFFERS for design offers, or STOP to opt out.")
        return join(hello if not c["expecting"] else f"Hi {first_name(c)}!", next_question(c)), ""
    if learned:
        return join("Got it, thanks.", next_question(c)), ""
    if re.match(r"\s*(thanks|thank you|ok|okay|great|cool)\b", text, re.I):
        return "You're welcome!", ""
    found = ai.answer(cid, text) if config.LLM_ON else None
    if found:
        return join(found, next_question(c)), ""
    return "I'm passing this to our team. They'll reply here.", "Bot did not understand"


def learn_details(c, text):
    """Save property and budget when the customer mentions them."""
    learned = False
    prop = PROPERTY.search(text)
    if prop and (not c["property"] or c["expecting"] == "property"):
        value = re.sub(r"(\d)\s*bhk", r"\1 BHK", prop.group().lower())
        db.run("UPDATE contacts SET property=? WHERE id=?", value[0].upper() + value[1:], c["id"])
        learned = True
    if c["expecting"] == "budget" or "budget" in text.lower():
        money = BUDGET.search(text)
        unsure = re.search(r"not sure|don'?t know|no idea|flexible", text, re.I)
        if money or unsure:
            db.run("UPDATE contacts SET budget=? WHERE id=?",
                   money.group().strip() if money else "Not sure yet", c["id"])
            learned = True
    db.run("UPDATE contacts SET stage='Qualified' WHERE id=? AND stage='New' "
           "AND property<>'' AND budget<>''", c["id"])
    return learned


def next_question(c):
    if c["stage"] not in ("New", "Qualified") or c["expecting"] == "done":
        return ""
    if not c["property"]:
        step, question = "property", "What would you like designed? For example: 2 BHK, modular kitchen or office."
    elif not c["budget"]:
        step, question = "budget", "What budget do you have in mind? A rough figure like 8 lakh is fine."
    else:
        step, question = "visit", "Would you like a free site visit? Tell me a day that suits you."
    db.run("UPDATE contacts SET expecting=? WHERE id=?", step, c["id"])
    return question


def join(*parts):
    return "\n\n".join(p for p in parts if p)


def set_consent(cid, opted_in, source):
    db.run("UPDATE contacts SET opt_in=?, stopped=? WHERE id=?", int(opted_in), int(not opted_in), cid)
    db.run("INSERT INTO consent_log(contact_id,action,source,created_at) VALUES(?,?,?,?)",
           cid, "opt-in" if opted_in else "opt-out", source, db.now())
    if not opted_in:
        db.run("UPDATE followups SET status='cancelled', reason='Customer opted out' "
               "WHERE contact_id=? AND status='pending'", cid)


# --- Follow-ups ---

def cancel_nudges(cid, reason):
    db.run("UPDATE followups SET status='cancelled', reason=? WHERE contact_id=? "
           "AND status='pending' AND kind LIKE 'nudge%'", reason, cid)


def schedule_nudges(cid):
    """First nudge at 20 hours, while a normal message is still allowed. Second after 3 days."""
    db.run("DELETE FROM followups WHERE contact_id=? AND kind LIKE 'nudge%' "
           "AND status IN ('pending','cancelled')", cid)
    c, now = contact(cid), db.now()
    if c["needs_human"] or c["stopped"] or c["stage"] not in NUDGE_STAGES or c["expecting"] == "done":
        return
    first = (c["last_in_at"] or 0) + 20 * HOUR
    if first > now:
        db.run("INSERT INTO followups(contact_id,kind,due_at) VALUES(?,'nudge_1',?)", cid, first)
    db.run("INSERT INTO followups(contact_id,kind,due_at) VALUES(?,'nudge_2',?)", cid, now + 72 * HOUR)


def confirm_visit(cid, visit_at):
    with contact_locks[cid]:
        c = contact(cid)
        text = f"Your site visit is confirmed for {format_time(visit_at)}. See you then, {first_name(c)}!"
        message = send_text(cid, text, "staff")  # raises if the 24-hour window is closed
        if message["status"] == "failed":
            raise SendBlocked("WhatsApp did not accept the confirmation, so the visit was not saved.")
        db.run("UPDATE contacts SET visit_at=?, stage='Site visit', needs_human=0, human_reason='', "
               "ai_enabled=1 WHERE id=?", visit_at, cid)
        cancel_nudges(cid, "Visit booked")
        db.run("DELETE FROM followups WHERE contact_id=? AND kind='visit_reminder' AND status='pending'", cid)
        due = visit_at - 24 * HOUR
        if due > db.now() and not c["stopped"]:
            db.run("INSERT INTO followups(contact_id,kind,due_at) VALUES(?,'visit_reminder',?)", cid, due)


def send_followup(f):
    with contact_locks[f["contact_id"]]:
        # Claim it first, so it can never be sent twice or after the customer has replied.
        claimed = db.run("UPDATE followups SET status='sending' WHERE id=? AND status='pending'", f["id"])
        if not claimed:
            return
        try:
            if f["kind"] == "nudge_1":
                name = first_name(contact(f["contact_id"]))
                m = send_text(f["contact_id"], f"Hi {name}, just checking in. Any questions about your "
                                               "project? I'm happy to help.", "automation")
            else:
                template = "visit_reminder" if f["kind"] == "visit_reminder" else "design_followup"
                m = send_template(f["contact_id"], template, "automation")
            status, reason = ("failed", m["error"]) if m["status"] == "failed" else ("sent", "")
        except SendBlocked as exc:
            status, reason = "skipped", str(exc)
        db.run("UPDATE followups SET status=?, reason=?, sent_at=? WHERE id=?",
               status, reason, db.now(), f["id"])


# --- Campaigns ---

def audience(stage, template):
    if stage == "All":
        people = db.rows("SELECT * FROM contacts ORDER BY name")
    else:
        people = db.rows("SELECT * FROM contacts WHERE stage=? ORDER BY name", stage)
    return [(c, template_problem(c, template)) for c in people]


def create_campaign(name, template, stage):
    cid = db.insert("INSERT INTO campaigns(name,template,audience,created_at) VALUES(?,?,?,?)",
                    name, template, stage, db.now())
    for c, problem in audience(stage, template):
        db.run("INSERT INTO campaign_recipients(campaign_id,contact_id,status,error) VALUES(?,?,?,?)",
               cid, c["id"], "skipped" if problem else "queued", problem)


def send_queued(limit=20):
    queue = db.rows("SELECT r.*, c.template FROM campaign_recipients r JOIN campaigns c "
                    "ON c.id=r.campaign_id WHERE r.status='queued' ORDER BY r.id LIMIT ?", limit)
    for r in queue:
        claimed = db.run("UPDATE campaign_recipients SET status='sending' WHERE id=? AND status='queued'", r["id"])
        if not claimed:
            continue
        try:  # consent is checked again here, in case someone sent STOP after the campaign started
            m = send_template(r["contact_id"], r["template"], "automation")
            db.run("UPDATE campaign_recipients SET status=?, message_id=?, error=? WHERE id=?",
                   "failed" if m["status"] == "failed" else "sent", m["id"], m["error"], r["id"])
        except SendBlocked as exc:
            db.run("UPDATE campaign_recipients SET status='skipped', error=? WHERE id=?", str(exc), r["id"])


# --- Background worker ---

def run_due():
    for f in db.rows("SELECT * FROM followups WHERE status='pending' AND due_at<=? ORDER BY due_at", db.now()):
        send_followup(f)


def tick(wait=True):
    """Send anything due. With wait=False, skip if another request is already doing it."""
    if not worker_lock.acquire(blocking=wait):
        return
    try:
        run_due()
        send_queued()
    finally:
        worker_lock.release()


def advance_clock(hours):
    """Demo only: move time forward, sending each follow-up at its own due time."""
    with worker_lock:
        target = db.now() + hours * HOUR
        while True:
            f = db.one("SELECT * FROM followups WHERE status='pending' AND due_at<=? ORDER BY due_at LIMIT 1", target)
            if not f:
                break
            db.set_now(max(db.now(), f["due_at"]))
            send_followup(f)
        db.set_now(target)
