"""Settings, read from .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

MODE = os.getenv("MODE") or "simulate"
BUSINESS = os.getenv("BUSINESS_NAME") or "Demo Interiors"
# Each mode has its own database, so demo contacts can never be messaged for real.
DB_PATH = os.getenv("DB_PATH") or str(ROOT / f"crm_{MODE}.db")
# Vercel (and other hosts without a lasting disk) need Postgres. Neon on Vercel sets one of these.
DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or ""
ON_VERCEL = bool(os.getenv("VERCEL"))

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_ON = bool(LLM_BASE_URL and LLM_API_KEY and LLM_MODEL)

WA_TOKEN = os.getenv("WA_TOKEN", "")
WA_PHONE_NUMBER_ID = os.getenv("WA_PHONE_NUMBER_ID", "")
WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "")
WA_APP_SECRET = os.getenv("WA_APP_SECRET", "")
WA_API_VERSION = os.getenv("WA_API_VERSION", "")

# Meta's India rate per marketing message, before GST. Check the current rate card.
MARKETING_RATE = 0.8631

if ON_VERCEL and not DATABASE_URL:
    raise RuntimeError("On Vercel, connect a Postgres database (Storage tab) so DATABASE_URL is set")
if MODE not in ("simulate", "live"):
    raise RuntimeError("MODE must be simulate or live")
if MODE == "live":
    needed = ["ADMIN_PASSWORD", "WA_TOKEN", "WA_PHONE_NUMBER_ID",
              "WA_VERIFY_TOKEN", "WA_APP_SECRET", "WA_API_VERSION"]
    missing = [n for n in needed if not globals()[n]]
    if missing:
        raise RuntimeError("Live mode needs these in .env: " + ", ".join(missing))
