# WhatsApp CRM

A small CRM for an interior design business. It captures WhatsApp enquiries as leads, answers common questions, hands over to staff, sends follow-ups and runs opt-in campaigns.

It starts in **simulate mode**: the CRM, database and automation are real, but the customer's WhatsApp is a simulated phone on screen. All customers and prices are invented.

## Run it

Needs Python 3.10 or newer. Open a terminal in this folder:

```
python -m pip install -r requirements.txt
python run.py
```

Open http://127.0.0.1:8000. On a Mac, use `python3` instead of `python`.

Run the tests with `python -m pytest`.

All files sit in one folder on purpose, so the project still works however it is uploaded.

## Five-minute demo

The app opens on **Overview**, with a **Try this** guide under the header. It walks through five steps, and most have a button that does the step for you:

1. **Play the chat:** a new customer enquires, and the bot collects their project and budget, answers a price question and notes a visit day.
2. **Open Details:** pick a date a few days ahead and click **Confirm visit**.
3. **Try a discount request:** the bot hands the chat to a person.
4. **Skip 24 hours:** quiet customers get a follow-up.
5. **Open Campaigns:** send an offer and see who is skipped for not opting in.

**Reset demo** restores the starting data. On a phone, the inbox shows one panel at a time, using the tabs at the top.

## How it works

```
Customer message -> webhook (or simulated phone) -> save message and lead
  -> bot decides: answer / ask next question / hand over -> send reply
Background worker, every 3 seconds -> due follow-ups, reminders, campaigns
```

| File | Job |
|---|---|
| `main.py` | Web server, webhook, dashboard API |
| `automation.py` | Bot decisions, follow-ups, campaigns |
| `ai.py` | Answers from approved information, and the price check |
| `messaging.py` | All sending, the 24-hour rule, consent, duplicates |
| `db.py` | SQLite tables and the demo clock |
| `index.html`, `style.css`, `app.js` | Dashboard: overview charts, inbox, simulated phone, guide |

## Design choices worth explaining

- **Duplicate webhooks:** each WhatsApp message ID is unique in the database, so a repeat is ignored.
- **Wrong prices:** an AI reply containing a figure that is not in the approved answers is blocked and sent to staff.
- **24-hour rule:** checked in one place. The first nudge goes at 20 hours, while a normal message is still allowed.
- **Consent:** checked when a campaign is created and again just before each send.
- **Staff and bot clashing:** a staff reply pauses the bot, and the bot rechecks before sending.
- **Security:** webhook signatures are verified, customer text is escaped, and live mode requires a password.

## Known limits

- SQLite and one worker suit one small business. At larger scale, move to PostgreSQL and a job queue.
- If the server stops between saving a message and replying, the message is kept but the bot does not retry.
- There is one shared staff password, with no individual accounts.
- The lead questions are specific to interior design.

## Put it online with Vercel

Vercel runs the app only when someone opens it, so two things work differently there:
- **Database:** it needs a Postgres database (free with Neon), because Vercel doesn't keep files.
- **Timed messages:** follow-ups and campaigns are sent when the dashboard refreshes, not by a background worker.

Steps:
1. Put this folder in a GitHub repository. Don't upload `.venv`, `.env` or any `.db` file.
2. In Vercel, click **Add New → Project**, import the repository and click **Deploy**. The first deploy shows an error until step 3 is done.
3. In the project, open **Storage → Create Database → Neon**, pick the free plan and connect it to the project.
4. Optional but recommended: in **Settings → Environment Variables**, add `ADMIN_PASSWORD`. Visitors then need it to open the CRM (any username works).
5. Open **Deployments**, and on the latest one click **⋯ → Redeploy**.

Vercel's free Hobby plan is for personal, non-commercial use. For a paying client with real WhatsApp, use a paid plan with Cron Jobs calling the app, or an always-on server.

## Connect an AI model (optional)

Copy `.env.example` to `.env` and fill in `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` from any provider with an OpenAI-compatible API. Customer messages are then sent to that provider. Without this, the bot uses rules and keyword matching.

## Connect real WhatsApp (optional)

This has not been tested against a live Meta account.

1. Create a Meta developer app, add WhatsApp and use its test number.
2. In `.env`, set `MODE=live` and fill in `ADMIN_PASSWORD` and every `WA_` value.
3. Start the app and expose port 8000 through an HTTPS tunnel or host.
4. In Meta, set the webhook to `https://your-address/webhook`, use your `WA_VERIFY_TOKEN`, and subscribe to `messages`.
5. Submit the four templates in `app/messaging.py` with the same names and text, in language `en`.

Never share your `.env` file or upload it to GitHub.
