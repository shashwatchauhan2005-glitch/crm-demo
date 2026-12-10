"""Starter answers, plus invented customers for the demo."""
import config, db

KNOWLEDGE = [
    ("Home interior price", "price, cost, how much, charges, rate, bhk",
     "Full home interiors usually start at ₹5 lakh for a 2 BHK and ₹8 lakh for a 3 BHK. The final quote depends on size and materials."),
    ("Modular kitchen price", "kitchen, modular kitchen, kitchen price, kitchen cost",
     "Modular kitchens start at ₹1.8 lakh, depending on layout and finish."),
    ("How long it takes", "how long, time, duration, weeks, days",
     "A full home usually takes 8 to 10 weeks after the design is approved. A kitchen takes about 4 weeks."),
    ("Areas served", "area, areas, location, where, mumbai, navi mumbai, thane, kharghar",
     "We work across Mumbai, Navi Mumbai and Thane."),
    ("Warranty", "warranty, guarantee", "Modular work has a 5-year warranty."),
    ("Payment", "emi, payment, instalment, installments, advance",
     "Payment is in three parts: 40% to start, 40% on material delivery and 20% at handover."),
    ("Site visit", "site visit, visit free, free visit",
     "The first site visit and consultation are free."),
]

H = 3600
# name, property, budget, stage, opted in, stopped, needs human reason, [(hours ago, sender, text)]
CUSTOMERS = [
    ("Riya Mehta", "3 BHK", "12 lakh", "Qualified", 1, 0, "",
     [(5, "customer", "Hi, I need interiors for my 3 BHK"), (5, "ai", "Got it, thanks.\n\nWhat budget do you have in mind? A rough figure like 8 lakh is fine."),
      (4.8, "customer", "Around 12 lakh"), (4.8, "ai", "Got it, thanks.\n\nWould you like a free site visit? Tell me a day that suits you.")]),
    ("Arjun Nair", "Modular kitchen", "3 lakh", "Qualified", 0, 0, "Needs a person",
     [(2, "customer", "Can I get a discount on the kitchen?"), (2, "ai", "Sure, I'm passing this to our team. Someone will reply here.")]),
    ("Sana Shaikh", "Office", "20 lakh", "Quote sent", 1, 0, "",
     [(50, "customer", "Please send the quote for the office"), (49, "staff", "Hi Sana, the quote is ready. I've emailed you the details.")]),
    ("Vikram Rao", "2 BHK", "7 lakh", "Won", 1, 0, "",
     [(200, "customer", "The design looks great, let's go ahead"), (199, "staff", "Wonderful! I'll send the agreement today.")]),
    ("Neha Kulkarni", "Wardrobe", "2 lakh", "Lost", 0, 1, "",
     [(300, "customer", "STOP"), (300, "ai", "Done. You won't get offers or automatic reminders from us. You can still message us any time.")]),
]


def seed_knowledge():
    if not db.one("SELECT id FROM knowledge LIMIT 1"):
        for entry in KNOWLEDGE:
            db.run("INSERT INTO knowledge(question,keywords,answer) VALUES(?,?,?)", *entry)


def seed_demo():
    from automation import schedule_nudges
    if config.MODE != "simulate" or db.one("SELECT id FROM contacts LIMIT 1"):
        return
    now = db.now()
    for i, (name, prop, budget, stage, opt_in, stopped, reason, chat) in enumerate(CUSTOMERS, 1):
        last_in = max(now - h * H for h, sender, _ in chat if sender == "customer")
        cid = db.insert(
            "INSERT INTO contacts(wa_id,name,property,budget,stage,opt_in,stopped,ai_enabled,needs_human,"
            "human_reason,expecting,created_at,last_in_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(wa_id) DO NOTHING",
            f"DEMO-{i:04d}", name, prop, budget, stage, opt_in, stopped, int(not reason), int(bool(reason)),
            reason, "visit", now - chat[0][0] * H, last_in)
        if not cid:  # another server copy is seeding at the same moment
            continue
        for h, sender, text in chat:
            inbound = sender == "customer"
            db.run("INSERT INTO messages(contact_id,direction,sender,body,status,created_at) VALUES(?,?,?,?,?,?)",
                   cid, "in" if inbound else "out", sender, text, "received" if inbound else "read", now - h * H)
        if opt_in or stopped:
            db.run("INSERT INTO consent_log(contact_id,action,source,created_at) VALUES(?,?,'Demo data',?)",
                   cid, "opt-out" if stopped else "opt-in", now)
        schedule_nudges(cid)
