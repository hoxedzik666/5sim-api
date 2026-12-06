import os
from dotenv import load_dotenv

load_dotenv()

def _require(name: str) -> str:
    v = os.getenv(name)
    if not v:
        raise RuntimeError(f"{name} is required — set it in .env")
    return v

API_KEY      = _require("API_KEY")
FLASK_SECRET_KEY = _require("FLASK_SECRET_KEY")
PANEL_PASSWORD   = _require("PANEL_PASSWORD")
SELL_SECRET_KEY  = _require("SELL_SECRET_KEY")

FLASK_ENV   = os.getenv("FLASK_ENV", "production")
FLASK_DEBUG = os.getenv("FLASK_DEBUG", "0") in ["1", "true", "True"]

if FLASK_DEBUG and FLASK_ENV == "production":
    raise RuntimeError("FLASK_DEBUG cannot be enabled in production (FLASK_ENV=production)")

POSTGRES_DB       = os.getenv("POSTGRES_DB", "appdb")
POSTGRES_USER     = os.getenv("POSTGRES_USER", "appuser")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "password")
POSTGRES_HOST     = os.getenv("POSTGRES_HOST", "db")
POSTGRES_PORT     = int(os.getenv("POSTGRES_PORT", "5432"))

REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

TELETHON_API_ID   = os.getenv("TELETHON_API_ID")
TELETHON_API_HASH = os.getenv("TELETHON_API_HASH")
