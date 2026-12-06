import asyncio
import json
import logging
import os
import queue
import re
import secrets
import string
import threading
import time
import uuid
from datetime import timedelta
from functools import wraps

import base64
import hmac
import psycopg2
import pyotp
import qrcode
import qrcode.image.svg
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import Flask, Response, jsonify, render_template, request, session, redirect, url_for
import redis as redis_lib
from telethon import __version__ as telethon_version

from config import (
    API_KEY, FLASK_DEBUG, FLASK_SECRET_KEY,
    PANEL_PASSWORD,
    POSTGRES_DB, POSTGRES_HOST, POSTGRES_PASSWORD, POSTGRES_PORT, POSTGRES_USER,
    REDIS_HOST, REDIS_PORT,
    TELETHON_API_ID, TELETHON_API_HASH,
    SELL_SECRET_KEY,
)
from fivesim import FiveSim, Country, Operator, OrderAction, ActivationProduct, FiveSimError

# ── App setup ─────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key = FLASK_SECRET_KEY
app.permanent_session_lifetime = timedelta(hours=8)


@app.after_request
def _set_security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["X-XSS-Protection"] = "1; mode=block"
    resp.headers.pop("Server", None)
    return resp

redis_client = redis_lib.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0, decode_responses=True)

SESSIONS_DIR = os.path.join(os.path.dirname(__file__), "sessions")
os.makedirs(SESSIONS_DIR, exist_ok=True)

_LOGIN_MAX_ATTEMPTS = 5
_LOGIN_WINDOW_SEC   = 300  # 5 minut blokady po wyczerpaniu prób

_TOTP_ISSUER       = "charli3vintage77"
_TOTP_STEP_SEC     = 30
_PW_STAGE_MAX_AGE  = 300  # seconds between the password step and the 2FA code
# Changing FLASK_SECRET_KEY makes the stored TOTP secret unreadable: run reset_totp.py.
_totp_fernet = Fernet(base64.urlsafe_b64encode(HKDF(
    algorithm=hashes.SHA256(), length=32, salt=None, info=b"5sim-panel-totp",
).derive(FLASK_SECRET_KEY.encode())))

# (name_pl, flag) for every Country enum value
_COUNTRY_DISPLAY: dict[str, tuple[str, str]] = {
    "afghanistan":               ("Afganistan",                         "🇦🇫"),
    "albania":                   ("Albania",                            "🇦🇱"),
    "algeria":                   ("Algieria",                          "🇩🇿"),
    "angola":                    ("Angola",                             "🇦🇴"),
    "anguilla":                  ("Anguilla",                          "🇦🇮"),
    "antiguaandbarbuda":         ("Antigua i Barbuda",                  "🇦🇬"),
    "argentina":                 ("Argentyna",                         "🇦🇷"),
    "armenia":                   ("Armenia",                           "🇦🇲"),
    "aruba":                     ("Aruba",                             "🇦🇼"),
    "australia":                 ("Australia",                         "🇦🇺"),
    "austria":                   ("Austria",                           "🇦🇹"),
    "azerbaijan":                ("Azerbejdżan",                       "🇦🇿"),
    "bahamas":                   ("Bahamy",                            "🇧🇸"),
    "bahrain":                   ("Bahrajn",                           "🇧🇭"),
    "bangladesh":                ("Bangladesz",                        "🇧🇩"),
    "barbados":                  ("Barbados",                          "🇧🇧"),
    "belarus":                   ("Białoruś",                          "🇧🇾"),
    "belgium":                   ("Belgia",                            "🇧🇪"),
    "belize":                    ("Belize",                            "🇧🇿"),
    "benin":                     ("Benin",                             "🇧🇯"),
    "bhutane":                   ("Bhutan",                            "🇧🇹"),
    "bih":                       ("Bośnia i Herc.",                    "🇧🇦"),
    "bolivia":                   ("Boliwia",                           "🇧🇴"),
    "botswana":                  ("Botswana",                          "🇧🇼"),
    "brazil":                    ("Brazylia",                          "🇧🇷"),
    "bulgaria":                  ("Bułgaria",                          "🇧🇬"),
    "burkinafaso":               ("Burkina Faso",                      "🇧🇫"),
    "burundi":                   ("Burundi",                           "🇧🇮"),
    "cambodia":                  ("Kambodża",                          "🇰🇭"),
    "cameroon":                  ("Kamerun",                           "🇨🇲"),
    "canada":                    ("Kanada",                            "🇨🇦"),
    "capeverde":                 ("Wyspy Zielonego Przylądka",         "🇨🇻"),
    "caymanislands":             ("Kajmany",                           "🇰🇾"),
    "chad":                      ("Czad",                              "🇹🇩"),
    "chile":                     ("Chile",                             "🇨🇱"),
    "china":                     ("Chiny",                             "🇨🇳"),
    "colombia":                  ("Kolumbia",                          "🇨🇴"),
    "comoros":                   ("Komory",                            "🇰🇲"),
    "congo":                     ("Kongo",                             "🇨🇩"),
    "costarica":                 ("Kostaryka",                         "🇨🇷"),
    "croatia":                   ("Chorwacja",                         "🇭🇷"),
    "cyprus":                    ("Cypr",                              "🇨🇾"),
    "czech":                     ("Czechy",                            "🇨🇿"),
    "djibouti":                  ("Dżibuti",                           "🇩🇯"),
    "dominica":                  ("Dominika",                          "🇩🇲"),
    "dominicana":                ("Dominikana",                        "🇩🇴"),
    "easttimor":                 ("Timor Wschodni",                    "🇹🇱"),
    "ecuador":                   ("Ekwador",                           "🇪🇨"),
    "egypt":                     ("Egipt",                             "🇪🇬"),
    "england":                   ("Wielka Brytania",                   "🇬🇧"),
    "equatorialguinea":          ("Gwinea Równikowa",                  "🇬🇶"),
    "eritrea":                   ("Erytrea",                           "🇪🇷"),
    "estonia":                   ("Estonia",                           "🇪🇪"),
    "ethiopia":                  ("Etiopia",                           "🇪🇹"),
    "finland":                   ("Finlandia",                         "🇫🇮"),
    "france":                    ("Francja",                           "🇫🇷"),
    "frenchguiana":              ("Gujana Francuska",                  "🇬🇫"),
    "gabon":                     ("Gabon",                             "🇬🇦"),
    "gambia":                    ("Gambia",                            "🇬🇲"),
    "georgia":                   ("Gruzja",                            "🇬🇪"),
    "germany":                   ("Niemcy",                            "🇩🇪"),
    "ghana":                     ("Ghana",                             "🇬🇭"),
    "greece":                    ("Grecja",                            "🇬🇷"),
    "grenada":                   ("Grenada",                           "🇬🇩"),
    "guadeloupe":                ("Gwadelupa",                         "🇬🇵"),
    "guatemala":                 ("Gwatemala",                         "🇬🇹"),
    "guinea":                    ("Gwinea",                            "🇬🇳"),
    "guineabissau":              ("Gwinea Bissau",                     "🇬🇼"),
    "guyana":                    ("Gujana",                            "🇬🇾"),
    "haiti":                     ("Haiti",                             "🇭🇹"),
    "honduras":                  ("Honduras",                          "🇭🇳"),
    "hongkong":                  ("Hong Kong",                         "🇭🇰"),
    "hungary":                   ("Węgry",                             "🇭🇺"),
    "india":                     ("Indie",                             "🇮🇳"),
    "indonesia":                 ("Indonezja",                         "🇮🇩"),
    "ireland":                   ("Irlandia",                          "🇮🇪"),
    "israel":                    ("Izrael",                            "🇮🇱"),
    "italy":                     ("Włochy",                            "🇮🇹"),
    "ivorycoast":                ("Wybrzeże Kości Słoniowej",          "🇨🇮"),
    "jamaica":                   ("Jamajka",                           "🇯🇲"),
    "japan":                     ("Japonia",                           "🇯🇵"),
    "jordan":                    ("Jordania",                          "🇯🇴"),
    "kazakhstan":                ("Kazachstan",                        "🇰🇿"),
    "kenya":                     ("Kenia",                             "🇰🇪"),
    "kuwait":                    ("Kuwejt",                            "🇰🇼"),
    "kyrgyzstan":                ("Kirgistan",                         "🇰🇬"),
    "laos":                      ("Laos",                              "🇱🇦"),
    "latvia":                    ("Łotwa",                             "🇱🇻"),
    "lesotho":                   ("Lesotho",                           "🇱🇸"),
    "liberia":                   ("Liberia",                           "🇱🇷"),
    "lithuania":                 ("Litwa",                             "🇱🇹"),
    "luxembourg":                ("Luksemburg",                        "🇱🇺"),
    "macau":                     ("Makao",                             "🇲🇴"),
    "madagascar":                ("Madagaskar",                        "🇲🇬"),
    "malawi":                    ("Malawi",                            "🇲🇼"),
    "malaysia":                  ("Malezja",                           "🇲🇾"),
    "maldives":                  ("Malediwy",                          "🇲🇻"),
    "mauritania":                ("Mauretania",                        "🇲🇷"),
    "mauritius":                 ("Mauritius",                         "🇲🇺"),
    "mexico":                    ("Meksyk",                            "🇲🇽"),
    "moldova":                   ("Mołdawia",                          "🇲🇩"),
    "mongolia":                  ("Mongolia",                          "🇲🇳"),
    "montenegro":                ("Czarnogóra",                        "🇲🇪"),
    "montserrat":                ("Montserrat",                        "🇲🇸"),
    "morocco":                   ("Maroko",                            "🇲🇦"),
    "mozambique":                ("Mozambik",                          "🇲🇿"),
    "myanmar":                   ("Mjanma",                            "🇲🇲"),
    "namibia":                   ("Namibia",                           "🇳🇦"),
    "nepal":                     ("Nepal",                             "🇳🇵"),
    "netherlands":               ("Holandia",                          "🇳🇱"),
    "newcaledonia":              ("Nowa Kaledonia",                    "🇳🇨"),
    "newzealand":                ("Nowa Zelandia",                     "🇳🇿"),
    "nicaragua":                 ("Nikaragua",                         "🇳🇮"),
    "niger":                     ("Niger",                             "🇳🇪"),
    "nigeria":                   ("Nigeria",                           "🇳🇬"),
    "northmacedonia":            ("Macedonia Płn.",                    "🇲🇰"),
    "norway":                    ("Norwegia",                          "🇳🇴"),
    "oman":                      ("Oman",                              "🇴🇲"),
    "pakistan":                  ("Pakistan",                          "🇵🇰"),
    "panama":                    ("Panama",                            "🇵🇦"),
    "papuanewguinea":            ("Papua-Nowa Gwinea",                 "🇵🇬"),
    "paraguay":                  ("Paragwaj",                          "🇵🇾"),
    "peru":                      ("Peru",                              "🇵🇪"),
    "philippines":               ("Filipiny",                          "🇵🇭"),
    "poland":                    ("Polska",                            "🇵🇱"),
    "portugal":                  ("Portugalia",                        "🇵🇹"),
    "puertorico":                ("Portoryko",                         "🇵🇷"),
    "reunion":                   ("Reunion",                           "🇷🇪"),
    "romania":                   ("Rumunia",                           "🇷🇴"),
    "russia":                    ("Rosja",                             "🇷🇺"),
    "rwanda":                    ("Rwanda",                            "🇷🇼"),
    "saintkittsandnevis":        ("Saint Kitts i Nevis",               "🇰🇳"),
    "saintlucia":                ("Saint Lucia",                       "🇱🇨"),
    "saintvincentandgrenadines": ("Saint Vincent i Grenadyny",         "🇻🇨"),
    "salvador":                  ("Salwador",                          "🇸🇻"),
    "samoa":                     ("Samoa",                             "🇼🇸"),
    "saotomeandprincipe":        ("Wyspy Św. Tomasza",                 "🇸🇹"),
    "saudiarabia":               ("Arabia Saudyjska",                  "🇸🇦"),
    "senegal":                   ("Senegal",                           "🇸🇳"),
    "serbia":                    ("Serbia",                            "🇷🇸"),
    "seychelles":                ("Seszele",                           "🇸🇨"),
    "sierraleone":               ("Sierra Leone",                      "🇸🇱"),
    "singapore":                 ("Singapur",                          "🇸🇬"),
    "slovakia":                  ("Słowacja",                          "🇸🇰"),
    "slovenia":                  ("Słowenia",                          "🇸🇮"),
    "solomonislands":            ("Wyspy Salomona",                    "🇸🇧"),
    "southafrica":               ("Afryka Płd.",                       "🇿🇦"),
    "spain":                     ("Hiszpania",                         "🇪🇸"),
    "srilanka":                  ("Sri Lanka",                         "🇱🇰"),
    "suriname":                  ("Surinam",                           "🇸🇷"),
    "swaziland":                 ("Eswatini",                          "🇸🇿"),
    "sweden":                    ("Szwecja",                           "🇸🇪"),
    "switzerland":               ("Szwajcaria",                        "🇨🇭"),
    "taiwan":                    ("Tajwan",                            "🇹🇼"),
    "tajikistan":                ("Tadżykistan",                       "🇹🇯"),
    "tanzania":                  ("Tanzania",                          "🇹🇿"),
    "thailand":                  ("Tajlandia",                         "🇹🇭"),
    "tit":                       ("Trynidad i Tobago",                 "🇹🇹"),
    "togo":                      ("Togo",                              "🇹🇬"),
    "tonga":                     ("Tonga",                             "🇹🇴"),
    "tunisia":                   ("Tunezja",                           "🇹🇳"),
    "turkey":                    ("Turcja",                            "🇹🇷"),
    "turkmenistan":              ("Turkmenistan",                      "🇹🇲"),
    "turksandcaicos":            ("Turks i Caicos",                    "🇹🇨"),
    "uganda":                    ("Uganda",                            "🇺🇬"),
    "ukraine":                   ("Ukraina",                           "🇺🇦"),
    "uruguay":                   ("Urugwaj",                           "🇺🇾"),
    "usa":                       ("USA",                               "🇺🇸"),
    "uzbekistan":                ("Uzbekistan",                        "🇺🇿"),
    "venezuela":                 ("Wenezuela",                         "🇻🇪"),
    "vietnam":                   ("Wietnam",                           "🇻🇳"),
    "virginislands":             ("Wyspy Dziewicze",                   "🇻🇬"),
    "zambia":                    ("Zambia",                            "🇿🇲"),
    "zimbabwe":                  ("Zimbabwe",                          "🇿🇼"),
}

# Build complete id → Country enum map from all enum members
_COUNTRY_MAP: dict[str, Country] = {c.value: c for c in Country if c.value != "any"}

# ── Account ID generator ──────────────────────────────────────────────────────
def generate_account_id() -> str:
    num = str(secrets.randbelow(9_000_000_000) + 1_000_000_000)
    parts = [num[0]]
    for d in num[1:]:
        parts.append(secrets.choice(string.ascii_lowercase))
        parts.append(d)
    return "".join(parts)

# ── Database ──────────────────────────────────────────────────────────────────
def _db_conn():
    return psycopg2.connect(
        host=POSTGRES_HOST, port=POSTGRES_PORT,
        dbname=POSTGRES_DB, user=POSTGRES_USER,
        password=POSTGRES_PASSWORD, connect_timeout=5,
    )


def init_db():
    conn = _db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS tgacc (
                        id             VARCHAR(30)  PRIMARY KEY,
                        phone          VARCHAR(20)  UNIQUE NOT NULL,
                        country        VARCHAR(50),
                        order_id       BIGINT,
                        session_file   VARCHAR(255),
                        session_string TEXT,
                        two_fa_code    VARCHAR(255),
                        two_fa_email   VARCHAR(255),
                        created_at     TIMESTAMPTZ  DEFAULT NOW(),
                        status         VARCHAR(20)  DEFAULT 'active'
                    )
                """)
                # migrations
                cur.execute("ALTER TABLE tgacc ADD COLUMN IF NOT EXISTS session_string TEXT")
                cur.execute("ALTER TABLE tgacc ADD COLUMN IF NOT EXISTS buyer_api_id VARCHAR(20)")
                cur.execute("ALTER TABLE tgacc ADD COLUMN IF NOT EXISTS buyer_api_hash VARCHAR(50)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS panel_auth (
                        id              SMALLINT PRIMARY KEY CHECK (id = 1),
                        totp_secret_enc TEXT NOT NULL,
                        last_used_step  BIGINT,
                        created_at      TIMESTAMPTZ DEFAULT NOW()
                    )
                """)
    finally:
        conn.close()


def _init_db_bg():
    for i in range(20):
        try:
            init_db()
            print("[DB] tgacc table ready")
            return
        except Exception as exc:
            if i < 19:
                time.sleep(3)
            else:
                print(f"[DB] init failed after 20 attempts: {exc}")

threading.Thread(target=_init_db_bg, daemon=True).start()


def _save_account_sync(
    phone: str, country: str, order_id, session_file: str,
    two_fa_code: str = None, two_fa_email: str = None,
    session_string: str = None,
) -> str:
    conn = _db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM tgacc WHERE phone = %s", (phone,))
                row = cur.fetchone()
                if row:
                    acc_id = row[0]
                    cur.execute(
                        """UPDATE tgacc
                           SET session_file=%s, session_string=%s,
                               two_fa_code=%s, two_fa_email=%s, status='active'
                           WHERE phone=%s""",
                        (session_file, session_string, two_fa_code, two_fa_email, phone),
                    )
                else:
                    acc_id = generate_account_id()
                    cur.execute(
                        """INSERT INTO tgacc
                           (id, phone, country, order_id, session_file, session_string,
                            two_fa_code, two_fa_email)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (acc_id, phone, country, order_id, session_file, session_string,
                         two_fa_code, two_fa_email),
                    )
        return acc_id
    finally:
        conn.close()


def _load_session_string(acc_id: str) -> tuple:
    """Zwraca (phone, session_string) dla danego acc_id."""
    conn = _db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT phone, session_string, session_file FROM tgacc WHERE id=%s",
                    (acc_id,),
                )
                row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return None, None
    phone, sess_str, sess_file = row
    if sess_str:
        return phone, sess_str
    # fallback: odczytaj z pliku
    if sess_file and os.path.exists(sess_file):
        with open(sess_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        return phone, data.get("session")
    return phone, None

# ── Job management ────────────────────────────────────────────────────────────
_jobs_lock = threading.Lock()
_jobs: dict = {}


class Job:
    def __init__(self, job_id: str):
        self.id = job_id
        self.created_at = time.monotonic()
        self.events: queue.Queue = queue.Queue()
        self.inputs: dict = {}          # non-blocking: checked in polling loop
        self._input_events: dict = {}   # blocking wait (2FA etc.)

    def push(self, type_: str, data: dict = None):
        self.events.put({"type": type_, "data": data or {}})

    def end(self):
        self.events.put(None)

    # Blocking wait (used for 2FA password, email code)
    def wait_input(self, input_type: str, timeout: float = 300):
        ev = threading.Event()
        self._input_events[input_type] = ev
        return self.inputs.get(input_type) if ev.wait(timeout) else None

    def provide_input(self, input_type: str, value: str):
        self.inputs[input_type] = value
        if input_type in self._input_events:
            self._input_events[input_type].set()


def _new_job() -> Job:
    job = Job(str(uuid.uuid4()))
    with _jobs_lock:
        _jobs[job.id] = job
    return job


def _get_job(job_id: str):
    with _jobs_lock:
        return _jobs.get(job_id)


def _job_cleanup_worker():
    """Usuwa joby starsze niż 2 godziny żeby nie zaśmiecać pamięci."""
    while True:
        time.sleep(600)
        cutoff = time.monotonic() - 7200
        with _jobs_lock:
            stale = [jid for jid, j in _jobs.items() if j.created_at < cutoff]
            for jid in stale:
                _jobs.pop(jid, None)


threading.Thread(target=_job_cleanup_worker, daemon=True).start()

# ── Auth ──────────────────────────────────────────────────────────────────────
def _is_logged_in() -> bool:
    return bool(session.get("authenticated") and session.get("mfa"))


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not _is_logged_in():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Unauthorized"}), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated

# ── Routes: auth ──────────────────────────────────────────────────────────────
@app.route("/")
def index():
    return redirect(url_for("dashboard") if _is_logged_in() else url_for("login"))


def _login_rate_key(ip: str) -> str:
    return f"login_fail:{ip}"


def _is_rate_limited(ip: str) -> bool:
    key = _login_rate_key(ip)
    try:
        count = redis_client.get(key)
        return int(count or 0) >= _LOGIN_MAX_ATTEMPTS
    except Exception:
        return False


def _record_login_fail(ip: str):
    key = _login_rate_key(ip)
    try:
        pipe = redis_client.pipeline()
        pipe.incr(key)
        pipe.expire(key, _LOGIN_WINDOW_SEC)
        pipe.execute()
    except Exception:
        pass


def _clear_login_fails(ip: str):
    try:
        redis_client.delete(_login_rate_key(ip))
    except Exception:
        pass


@app.route("/login", methods=["GET", "POST"])
def login():
    if _is_logged_in():
        return redirect(url_for("dashboard"))
    error = None
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        if _is_rate_limited(ip):
            error = "Zbyt wiele błędnych prób. Odczekaj 5 minut."
            return render_template("login.html", error=error), 429
        pwd = request.form.get("password", "")
        if hmac.compare_digest(pwd.encode(), PANEL_PASSWORD.encode()):
            # Failures are cleared only after the 2FA code, so re-entering the
            # password cannot reset the code-guessing limit.
            session.clear()
            session["pw_ok_at"] = time.time()
            return redirect(url_for("login_2fa"))
        _record_login_fail(ip)
        error = "Nieprawidłowe hasło. Spróbuj ponownie."
    return render_template("login.html", error=error)


# ── TOTP (Google Authenticator) ───────────────────────────────────────────────
def _totp_load_secret():
    conn = _db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT totp_secret_enc FROM panel_auth WHERE id = 1")
                row = cur.fetchone()
    finally:
        conn.close()
    return _totp_fernet.decrypt(row[0].encode()).decode() if row else None


def _totp_save_secret(secret: str, step: int) -> bool:
    conn = _db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO panel_auth (id, totp_secret_enc, last_used_step) "
                    "VALUES (1, %s, %s) ON CONFLICT (id) DO NOTHING",
                    (_totp_fernet.encrypt(secret.encode()).decode(), step),
                )
                return cur.rowcount == 1
    finally:
        conn.close()


def _totp_mark_step(step: int) -> bool:
    conn = _db_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE panel_auth SET last_used_step = %s "
                    "WHERE id = 1 AND (last_used_step IS NULL OR last_used_step < %s)",
                    (step, step),
                )
                return cur.rowcount == 1
    finally:
        conn.close()


def _totp_match_step(secret: str, code: str):
    if not re.fullmatch(r"\d{6}", code):
        return None
    totp = pyotp.TOTP(secret, interval=_TOTP_STEP_SEC)
    now_step = int(time.time()) // _TOTP_STEP_SEC
    for step in (now_step - 1, now_step, now_step + 1):
        if hmac.compare_digest(totp.at(step * _TOTP_STEP_SEC), code):
            return step
    return None


def _totp_qr_svg(uri: str) -> str:
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    return img.to_string(encoding="unicode")


def _reserve_code_attempt(ip: str):
    """Count the attempt before checking it (no check-then-record race).
    Returns True if allowed, False if over the limit, None if Redis is unavailable."""
    key = _login_rate_key(ip)
    try:
        pipe = redis_client.pipeline()
        pipe.incr(key)
        pipe.expire(key, _LOGIN_WINDOW_SEC)
        count = pipe.execute()[0]
    except Exception:
        logging.exception("login rate limit unavailable")
        return None
    return int(count) <= _LOGIN_MAX_ATTEMPTS


def _pw_stage_ok() -> bool:
    ts = session.get("pw_ok_at")
    return isinstance(ts, (int, float)) and 0 <= time.time() - ts <= _PW_STAGE_MAX_AGE


@app.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    if _is_logged_in():
        return redirect(url_for("dashboard"))
    if not _pw_stage_ok():
        session.clear()
        return redirect(url_for("login"))

    try:
        secret = _totp_load_secret()
    except InvalidToken:
        logging.error("panel_auth secret cannot be decrypted (FLASK_SECRET_KEY changed?)")
        return render_template(
            "login_2fa.html", fatal=True,
            error="Nie można odczytać konfiguracji 2FA. Uruchom reset_totp.py na serwerze.",
        ), 500
    except Exception:
        logging.exception("panel_auth read failed")
        return render_template(
            "login_2fa.html", fatal=True,
            error="Baza danych jest niedostępna. Spróbuj ponownie za chwilę.",
        ), 503

    setup = secret is None
    if setup:
        active = None
        pending = session.get("totp_pending")
        if pending:
            try:
                active = _totp_fernet.decrypt(pending.encode()).decode()
            except InvalidToken:
                active = None
        if not active:
            active = pyotp.random_base32()
            session["totp_pending"] = _totp_fernet.encrypt(active.encode()).decode()
    else:
        active = secret

    error, status = None, 200
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        allowed = _reserve_code_attempt(ip)
        if allowed is None:
            # Without the limiter a 6-digit code could be guessed, so refuse.
            error, status = "Logowanie chwilowo niedostępne. Spróbuj ponownie za chwilę.", 503
        elif not allowed:
            error, status = "Zbyt wiele błędnych prób. Odczekaj 5 minut.", 429
        else:
            code = re.sub(r"\s", "", request.form.get("code", ""))
            step = _totp_match_step(active, code)
            ok = False
            if step is not None:
                try:
                    ok = _totp_save_secret(active, step) if setup else _totp_mark_step(step)
                except Exception:
                    logging.exception("panel_auth write failed")
                    error, status = "Baza danych jest niedostępna. Spróbuj ponownie za chwilę.", 503
                if setup and not ok and error is None:
                    # Another session finished the setup first: start over with its secret.
                    session.clear()
                    return redirect(url_for("login"))
            if ok:
                _clear_login_fails(ip)
                session.clear()
                session.permanent = True
                session["authenticated"] = True
                session["mfa"] = True
                return redirect(url_for("dashboard"))
            if error is None:
                error = "Nieprawidłowy lub już użyty kod. Spróbuj ponownie."

    ctx = {"setup": setup, "error": error, "fatal": False}
    if setup:
        uri = pyotp.TOTP(active, interval=_TOTP_STEP_SEC).provisioning_uri(
            name="panel", issuer_name=_TOTP_ISSUER,
        )
        ctx["qr_svg"] = _totp_qr_svg(uri)
        ctx["manual_key"] = " ".join(active[i:i + 4] for i in range(0, len(active), 4))
    return render_template("login_2fa.html", **ctx), status


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

# ── Routes: dashboard ─────────────────────────────────────────────────────────
@app.route("/dashboard")
@require_auth
def dashboard():
    balance, balance_error = _get_balance()
    return render_template(
        "dashboard.html",
        balance=balance,
        balance_error=balance_error,
        telethon_ready=bool(TELETHON_API_ID and TELETHON_API_HASH),
    )

# ── Routes: API ───────────────────────────────────────────────────────────────
@app.route("/api/balance")
@require_auth
def api_balance():
    balance, error = _get_balance()
    if error:
        return jsonify({"error": error}), 500
    return jsonify({"balance": balance, "currency": "USD"})


@app.route("/api/run", methods=["POST"])
@require_auth
def api_run():
    data = request.get_json(silent=True) or {}
    country_id = data.get("country", "").lower()
    if country_id not in _COUNTRY_MAP:
        return jsonify({"error": f"Nieznany kraj: '{country_id}'"}), 400
    job = _new_job()
    threading.Thread(target=_run_job_thread, args=(job, country_id), daemon=True).start()
    return jsonify({"job_id": job.id})


def _sse_stream_job(job_id: str):
    """Shared SSE generator — reused by both authenticated panel stream and public sell stream."""
    job = _get_job(job_id)
    if not job:
        def _nf():
            yield 'data: {"type":"error","data":{"msg":"Job nie istnieje"}}\n\n'
            yield 'data: {"type":"done","data":{}}\n\n'
        return Response(_nf(), mimetype="text/event-stream")

    def _gen():
        while True:
            try:
                item = job.events.get(timeout=30)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue
            if item is None:
                yield 'data: {"type":"done","data":{}}\n\n'
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

    return Response(_gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/stream/<job_id>")
@require_auth
def api_stream(job_id):
    return _sse_stream_job(job_id)


_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')

@app.route("/api/sell/stream/<job_id>")
def api_sell_stream(job_id):
    """Public SSE endpoint for sell flow — job_id (UUID v4) is the only secret."""
    if not _UUID_RE.match(job_id):
        return Response("", status=400)
    return _sse_stream_job(job_id)


_ALLOWED_INPUT_TYPES = {"app_manual_code", "sms_manual_code", "email_code", "2fa_password"}

@app.route("/api/input/<job_id>", methods=["POST"])
@require_auth
def api_input(job_id):
    job = _get_job(job_id)
    if not job:
        return jsonify({"error": "Job nie istnieje"}), 404
    data = request.get_json(silent=True) or {}
    input_type = data.get("type", "")
    value = data.get("value", "")
    if input_type not in _ALLOWED_INPUT_TYPES:
        return jsonify({"error": "Nieprawidłowy typ wejścia"}), 400
    if not value or len(value) > 512:
        return jsonify({"error": "Nieprawidłowa wartość"}), 400
    job.provide_input(input_type, value)
    return jsonify({"ok": True})


@app.route("/api/prices")
@require_auth
def api_prices():
    """Zwraca najniższą dostępną cenę Telegram dla każdego kraju (backward compat)."""
    try:
        raw = FiveSim(api_key=API_KEY).guest.get_prices(product=ActivationProduct.TELEGRAM)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    result = {}
    for cid, enum in _COUNTRY_MAP.items():
        country_data = raw.get(enum)
        if not country_data:
            continue
        prices = []
        def _collect(node):
            if hasattr(node, "price"):
                if node.price and node.price > 0:
                    prices.append(node.price)
            elif isinstance(node, dict):
                for v in node.values():
                    _collect(v)
        _collect(country_data)
        if prices:
            result[cid] = min(prices)
    return jsonify(result)


@app.route("/api/available-countries")
@require_auth
def api_available_countries():
    """Zwraca listę krajów z dostępnymi numerami Telegram wraz z ceną."""
    try:
        raw = FiveSim(api_key=API_KEY).guest.get_prices(product=ActivationProduct.TELEGRAM)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    countries = []
    for enum_val, country_data in raw.items():
        cid = enum_val.value
        if cid == "any":
            continue
        prices = []
        qtys = []
        def _collect(node, _p=prices, _q=qtys):
            if hasattr(node, "price"):
                if node.price and node.price > 0:
                    _p.append(node.price)
                    _q.append(getattr(node, "quantity", 0) or 0)
            elif isinstance(node, dict):
                for v in node.values():
                    _collect(v, _p, _q)
        _collect(country_data)
        total_qty = sum(qtys)
        if not prices or total_qty == 0:
            continue
        name, flag = _COUNTRY_DISPLAY.get(cid, (cid.title(), "🌐"))
        countries.append({
            "id": cid, "name": name, "flag": flag,
            "price": min(prices), "qty": total_qty,
        })

    countries.sort(key=lambda x: x["price"])
    return jsonify({"countries": countries})


@app.route("/accounts")
@require_auth
def accounts_page():
    balance, balance_error = _get_balance()
    return render_template("accounts.html", balance=balance, balance_error=balance_error,
                           sell_secret_key=SELL_SECRET_KEY)


@app.route("/api/accounts")
@require_auth
def api_accounts():
    try:
        conn = _db_conn()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT id, phone, country, order_id, session_file,
                              two_fa_code, two_fa_email, created_at, status,
                              buyer_api_id, buyer_api_hash
                       FROM tgacc ORDER BY created_at DESC LIMIT 200"""
                )
                rows = cur.fetchall()
        conn.close()
        return jsonify([{
            "id": r[0], "phone": r[1], "country": r[2], "order_id": r[3],
            "session_file": r[4],
            "two_fa": bool(r[5]),
            "two_fa_code": r[5] or "",
            "two_fa_email": r[6] or "",
            "created_at": r[7].isoformat() if r[7] else None,
            "status": r[8],
            "buyer_api_id": r[9] or "",
            "buyer_api_hash": r[10] or "",
        } for r in rows])
    except Exception as exc:
        logging.exception("api_accounts error")
        return jsonify({"error": "Błąd bazy danych"}), 500


@app.route("/api/accounts/<acc_id>", methods=["DELETE"])
@require_auth
def api_account_delete(acc_id):
    try:
        conn = _db_conn()
        with conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM tgacc WHERE id=%s", (acc_id,))
        conn.close()
        return jsonify({"ok": True})
    except Exception:
        logging.exception("api_account_delete error")
        return jsonify({"error": "Błąd bazy danych"}), 500


@app.route("/api/accounts/manual-login", methods=["POST"])
@require_auth
def api_manual_login():
    data = request.get_json(silent=True) or {}
    phone = data.get("phone", "").strip()
    if not phone:
        return jsonify({"error": "Podaj numer telefonu"}), 400
    if not phone.startswith("+"):
        phone = "+" + phone
    job = _new_job()
    threading.Thread(target=_run_manual_login_thread, args=(job, phone), daemon=True).start()
    return jsonify({"job_id": job.id})


@app.route("/api/accounts/list-session-files")
@require_auth
def api_list_session_files():
    """Zwraca listę plików JSON z folderu sessions/."""
    sessions = []
    if os.path.exists(SESSIONS_DIR):
        for fname in sorted(os.listdir(SESSIONS_DIR)):
            if not fname.endswith(".json"):
                continue
            fpath = os.path.join(SESSIONS_DIR, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                sessions.append({
                    "filename": fname,
                    "path": fpath,
                    "phone": data.get("phone", ""),
                    "saved_at": data.get("saved_at"),
                })
            except Exception:
                sessions.append({"filename": fname, "path": fpath, "phone": "", "saved_at": None})
    return jsonify({"sessions": sessions})


@app.route("/api/accounts/import-session", methods=["POST"])
@require_auth
def api_import_session():
    body = request.get_json(force=True, silent=True) or {}
    session_file = body.get("session_file", "").strip()
    if not session_file:
        return jsonify({"error": "Brak ścieżki pliku sesji"}), 400
    abs_path = os.path.realpath(session_file)
    sessions_abs = os.path.realpath(SESSIONS_DIR)
    if not abs_path.startswith(sessions_abs + os.sep):
        return jsonify({"error": "Niedozwolona ścieżka pliku"}), 403
    if not os.path.isfile(abs_path):
        return jsonify({"error": "Plik nie istnieje"}), 404
    job = _new_job()
    threading.Thread(target=_run_import_session_thread, args=(job, abs_path), daemon=True).start()
    return jsonify({"job_id": job.id})


@app.route("/api/delete-chats/<acc_id>", methods=["POST"])
@require_auth
def api_delete_chats(acc_id):
    job = _new_job()
    threading.Thread(target=_run_delete_chats_thread, args=(job, acc_id), daemon=True).start()
    return jsonify({"job_id": job.id})


@app.route("/api/accounts/<acc_id>/set-api", methods=["POST"])
@require_auth
def api_set_account_api(acc_id):
    data = request.get_json(silent=True) or {}
    api_id = data.get("api_id", "").strip() or None
    api_hash = data.get("api_hash", "").strip() or None
    try:
        conn = _db_conn()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE tgacc SET buyer_api_id=%s, buyer_api_hash=%s WHERE id=%s RETURNING id",
                    (api_id, api_hash, acc_id),
                )
                if not cur.fetchone():
                    return jsonify({"error": "Nie znaleziono konta"}), 404
        conn.close()
        return jsonify({"ok": True})
    except Exception:
        logging.exception("api_set_account_api error")
        return jsonify({"error": "Błąd bazy danych"}), 500


@app.route("/api/accounts/<acc_id>/set-status", methods=["POST"])
@require_auth
def api_set_status(acc_id):
    data = request.get_json(silent=True) or {}
    new_status = data.get("status", "")
    allowed = {"active", "for_sell", "sold", "disabled"}
    if new_status not in allowed:
        return jsonify({"error": f"Nieznany status: {new_status}"}), 400
    try:
        conn = _db_conn()
        with conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE tgacc SET status=%s WHERE id=%s RETURNING id",
                            (new_status, acc_id))
                if not cur.fetchone():
                    return jsonify({"error": "Nie znaleziono konta"}), 404
        conn.close()
        return jsonify({"ok": True, "status": new_status})
    except Exception:
        logging.exception("api_set_status error")
        return jsonify({"error": "Błąd bazy danych"}), 500


# ── Sell page ─────────────────────────────────────────────────────────────────
_ACC_ID_RE = re.compile(r'^[0-9a-z]{10,30}$')

def _check_sell_auth(acc_id: str, sk: str):
    if not acc_id or not _ACC_ID_RE.match(acc_id):
        return None
    if not SELL_SECRET_KEY or not hmac.compare_digest(sk, SELL_SECRET_KEY):
        return None
    try:
        conn = _db_conn()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT id, phone, two_fa_code, two_fa_email, status,
                              session_string, session_file, buyer_api_id, buyer_api_hash
                       FROM tgacc WHERE id=%s""",
                    (acc_id,),
                )
                row = cur.fetchone()
        conn.close()
    except Exception:
        return None
    if not row or row[4] != "for_sell":
        return None
    return {
        "id": row[0], "phone": row[1], "two_fa_code": row[2] or "",
        "two_fa_email": row[3] or "", "status": row[4],
        "session_string": row[5], "session_file": row[6],
        "buyer_api_id": row[7] or "", "buyer_api_hash": row[8] or "",
    }


@app.route("/sell")
def sell_page():
    acc_id = request.args.get("code", "")
    sk = request.args.get("sk", "")
    acc = _check_sell_auth(acc_id, sk)
    if not acc:
        return render_template("sell_error.html",
                               msg="Nieprawidłowy link lub klucz dostępu."), 403

    _, session_string = _load_session_string(acc_id)

    job_id = None
    if session_string:
        job = _new_job()
        threading.Thread(
            target=lambda: asyncio.run(
                _sell_push_code_flow(
                    job, acc_id, acc["phone"], session_string, acc.get("session_file"),
                    acc.get("buyer_api_id"), acc.get("buyer_api_hash"),
                )
            ),
            daemon=True,
        ).start()
        job_id = job.id

    return render_template("sell.html", acc=acc, acc_id=acc_id, sk=sk, job_id=job_id)


@app.route("/api/sell/push-code", methods=["POST"])
def api_sell_push_code():
    """Sesja w panelu rozsyła kod — odbiera go, pokazuje kupującemu,
    monitoruje logowanie i sprząta po sobie."""
    data = request.get_json(silent=True) or {}
    acc_id = data.get("acc_id", "")
    sk = data.get("sk", "")
    acc = _check_sell_auth(acc_id, sk)
    if not acc:
        return jsonify({"error": "Brak dostępu"}), 403

    _, session_string = _load_session_string(acc_id)
    if not session_string:
        return jsonify({"error": "Brak sesji konta w bazie"}), 400

    job = _new_job()
    threading.Thread(
        target=lambda: asyncio.run(
            _sell_push_code_flow(
                job, acc_id, acc["phone"], session_string, acc.get("session_file"),
                acc.get("buyer_api_id"), acc.get("buyer_api_hash"),
            )
        ),
        daemon=True,
    ).start()
    return jsonify({"job_id": job.id})


@app.route("/api/sell/get-session", methods=["POST"])
def api_sell_get_session():
    """Alternatywna ścieżka: pobierz gotowy plik sesji bez kodu.
    Unieważnia wszystkie inne sesje, usuwa nasz rekord."""
    data = request.get_json(silent=True) or {}
    acc_id = data.get("acc_id", "")
    sk = data.get("sk", "")
    acc = _check_sell_auth(acc_id, sk)
    if not acc:
        return jsonify({"error": "Brak dostępu"}), 403

    _, session_string = _load_session_string(acc_id)
    if not session_string:
        return jsonify({"error": "Brak sesji w bazie"}), 400

    result = asyncio.run(_sell_prepare_session_async(
        session_string, acc["phone"],
        acc.get("buyer_api_id"), acc.get("buyer_api_hash"),
    ))
    if "error" in result:
        logging.error("sell get-session error: %s", result.get("error"))
        return jsonify({"error": "Błąd przygotowania sesji"}), 500

    _cleanup_sold_account(acc_id, acc.get("session_file"))

    filename = f"session_{re.sub(r'[^0-9]', '', acc['phone'])}.json"
    return Response(
        json.dumps(result["session_data"], ensure_ascii=False, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _cleanup_sold_account(acc_id: str, session_file: str):
    try:
        conn = _db_conn()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE tgacc SET status='sold', session_string=NULL WHERE id=%s",
                    (acc_id,),
                )
        conn.close()
    except Exception as exc:
        print(f"[SELL] DB cleanup error: {exc}")
    if session_file and os.path.exists(session_file):
        try:
            os.remove(session_file)
        except Exception:
            pass


async def _sell_push_code_flow(job: Job, acc_id: str, phone: str,
                                session_string: str, session_file: str,
                                buyer_api_id: str = None, buyer_api_hash: str = None):
    """
    Flow sprzedaży — kupujący inicjuje logowanie w Telegramie,
    bot przechwytuje kod przez event handler na wiadomości od 777000.
    Event handler utrzymuje sesję jako online → Telegram wybiera SentCodeTypeApp.
    """
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession
    from telethon.tl.functions.account import GetAuthorizationsRequest

    stored = TelegramClient(StringSession(session_string), int(TELETHON_API_ID), TELETHON_API_HASH)

    try:
        await stored.connect()

        if not await stored.is_user_authorized():
            job.push("error", {"msg": "Sesja wygasła lub nieprawidłowa"})
            return

        # ── 1. Baseline: ostatni id wiadomości z 777000 ──────────────────────
        last_msg_id = 0
        try:
            old = await stored.get_messages(777000, limit=1)
            last_msg_id = old[0].id if old else 0
        except Exception:
            pass

        # ── 2. Event handler zamiast pollingu ────────────────────────────────
        # Aktywna pętla zdarzeń sprawia że Telegram widzi sesję jako online
        # i dostarcza kod przez SentCodeTypeApp → wiadomość w 777000.
        code = None
        code_ready = asyncio.Event()

        def _extract_code(text: str):
            m = re.search(r'\b(\d{5,6})\b', text or "")
            return m.group(1) if m else None

        @stored.on(events.NewMessage(from_users=777000))
        async def _on_777000(event):
            nonlocal code
            if code_ready.is_set():
                return
            found = _extract_code(event.raw_text or "")
            if found:
                code = found
                code_ready.set()

        # Sprawdź natychmiast — kod mógł przyjść zanim zarejestrowaliśmy handler
        try:
            recent = await stored.get_messages(777000, limit=5)
            for msg in recent:
                if msg.id > last_msg_id and not code_ready.is_set():
                    found = _extract_code(msg.text or "")
                    if found:
                        code = found
                        code_ready.set()
                        break
        except Exception:
            pass

        job.push("step", {"icon": "👁️", "msg": "Gotowe. Oczekiwanie na wiadomość z kodem od Telegrama..."})

        if not code_ready.is_set():
            try:
                await asyncio.wait_for(code_ready.wait(), timeout=300)
            except asyncio.TimeoutError:
                pass

        stored.remove_event_handler(_on_777000)

        if not code:
            job.push("error", {"msg": "Nie pojawił się żaden kod w ciągu 5 minut. Upewnij się że kupujący wpisał numer w oficjalnej aplikacji Telegram."})
            return

        job.push("code_received", {"code": code})

        # ── 3. Monitoruj pojawienie się nowej sesji ───────────────────────────
        job.push("waiting_login", {"msg": "Oczekiwanie na logowanie kupującego (maks. 10 min)..."})
        try:
            initial_auths = await stored(GetAuthorizationsRequest())
            initial_count = len(initial_auths.authorizations)
        except Exception:
            initial_count = 1

        deadline = time.monotonic() + 600
        login_detected = False
        while time.monotonic() < deadline:
            await asyncio.sleep(6)
            try:
                auths = await stored(GetAuthorizationsRequest())
                if len(auths.authorizations) > initial_count:
                    login_detected = True
                    break
            except Exception:
                break

        if login_detected:
            job.push("login_detected", {"msg": "Wykryto nowe logowanie!"})
        else:
            job.push("step", {"icon": "⏱️", "msg": "Timeout 10 min — sprzątam mimo braku potwierdzenia"})

        # ── 4. Cleanup ────────────────────────────────────────────────────────
        job.push("step", {"icon": "🧹", "msg": "Usuwanie historii wiadomości od Telegram..."})
        try:
            await stored.delete_dialog(777000)
        except Exception as exc:
            job.push("step", {"icon": "⚠️", "msg": f"Nie usunięto dialogu: {exc}"})

        job.push("step", {"icon": "🔒", "msg": "Wylogowywanie sesji panelu z Telegram..."})
        try:
            await stored.log_out()
        except Exception:
            pass

        job.push("step", {"icon": "🗄️", "msg": "Usuwanie sesji z bazy danych i dysku..."})
        await asyncio.to_thread(_cleanup_sold_account, acc_id, session_file)

        job.push("success", {
            "msg": "Gotowe! Konto przekazane kupującemu. Sesja panelu usunięta na stałe.",
            "buyer_api_id": buyer_api_id or "",
            "buyer_api_hash": buyer_api_hash or "",
        })

    except Exception as exc:
        job.push("error", {"msg": f"Nieoczekiwany błąd: {exc}"})
    finally:
        try:
            await stored.disconnect()
        except Exception:
            pass
        job.end()


async def _sell_prepare_session_async(session_string: str, phone: str,
                                       buyer_api_id: str = None,
                                       buyer_api_hash: str = None) -> dict:
    """Unieważnia wszystkie inne sesje i zwraca dane sesji dla kupującego."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.functions.account import GetAuthorizationsRequest, ResetAuthorizationRequest

    client = TelegramClient(StringSession(session_string), int(TELETHON_API_ID), TELETHON_API_HASH)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return {"error": "Sesja wygasła"}

        # Unieważnij wszystkie sesje poza bieżącą
        try:
            auths = await client(GetAuthorizationsRequest())
            for auth in auths.authorizations:
                if not auth.current:
                    try:
                        await client(ResetAuthorizationRequest(hash=auth.hash))
                    except Exception:
                        pass
        except Exception:
            pass

        me = await client.get_me()
        out_api_id   = int(buyer_api_id)   if buyer_api_id   else int(TELETHON_API_ID)
        out_api_hash = buyer_api_hash       if buyer_api_hash else TELETHON_API_HASH
        data = {
            "phone":      phone,
            "session":    session_string,
            "username":   getattr(me, "username", None) or "",
            "first_name": getattr(me, "first_name", None) or "",
            "user_id":    me.id if me else None,
            "api_id":     out_api_id,
            "api_hash":   out_api_hash,
            "note":       "Telethon StringSession. All other sessions terminated.",
        }
        if buyer_api_id and buyer_api_hash:
            data["note"] += " Custom API credentials included."
        return {"session_data": data}
    except Exception as exc:
        return {"error": str(exc)}
    finally:
        await client.disconnect()


# ── 5sim helpers ──────────────────────────────────────────────────────────────
def _get_balance():
    try:
        profile = FiveSim(api_key=API_KEY).user.get_profile_data()
        return float(profile.balance), None
    except Exception as exc:
        return None, str(exc)


def _buy_number_sync(country_id: str):
    return FiveSim(api_key=API_KEY).user.buy_number(
        country=_COUNTRY_MAP[country_id],
        operator=Operator.ANY_OPERATOR,
        product=ActivationProduct.TELEGRAM,
    )


def _check_order_sync(order):
    return FiveSim(api_key=API_KEY).user.order(OrderAction.CHECK, order)


def _cancel_order_sync(order):
    try:
        FiveSim(api_key=API_KEY).user.order(OrderAction.CANCEL, order)
    except Exception:
        pass


def _finish_order_sync(order):
    try:
        FiveSim(api_key=API_KEY).user.order(OrderAction.FINISH, order)
    except Exception:
        pass


def _extract_code(text: str):
    if not text:
        return None
    m = re.search(r"\b(\d{5,6})\b", text)
    return m.group(1) if m else None


def _save_session(phone: str, session_str: str) -> str:
    safe = re.sub(r"[^0-9]", "", phone)
    path = os.path.join(SESSIONS_DIR, f"{safe}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"phone": phone, "session": session_str, "saved_at": time.time()}, f)
    return path

# ── Telegram flow ─────────────────────────────────────────────────────────────
def _run_job_thread(job: Job, country_id: str):
    asyncio.run(_flow(job, country_id))


async def _sign_in_with_code(client, phone, code, phone_code_hash, job):
    """Wykonuje sign_in i obsługuje 2FA / rejestrację.
    Zwraca (ok: bool, two_fa_pwd: str|None)."""
    from telethon.errors import (
        SessionPasswordNeededError, PhoneNumberUnoccupiedError, PhoneCodeInvalidError,
    )
    two_fa_pwd = None
    try:
        await client.sign_in(phone, code, phone_code_hash=phone_code_hash)
        return True, None

    except SessionPasswordNeededError:
        job.push("need_2fa", {"msg": "Konto ma 2FA (Cloud Password). Podaj hasło poniżej."})
        pwd = job.wait_input("2fa_password", timeout=300)
        if not pwd:
            job.push("error", {"msg": "Timeout: brak hasła 2FA (5 min)"})
            return False, None
        two_fa_pwd = pwd
        job.push("step", {"icon": "🔒", "msg": "Weryfikacja hasła 2FA..."})
        try:
            await client.sign_in(password=pwd)
            return True, two_fa_pwd
        except Exception as exc:
            job.push("error", {"msg": f"Błędne hasło 2FA: {exc}"})
            return False, None

    except PhoneNumberUnoccupiedError:
        job.push("step", {"icon": "📝", "msg": "Numer niezarejestrowany → tworzę nowe konto..."})
        try:
            await client.sign_up(code, "User")
            return True, None
        except Exception as exc:
            job.push("error", {"msg": f"Błąd rejestracji konta: {exc}"})
            return False, None

    except PhoneCodeInvalidError:
        job.push("error", {"msg": "Nieprawidłowy kod weryfikacyjny"})
        return False, None

    except Exception as exc:
        job.push("error", {"msg": f"Błąd sign_in: {exc}"})
        return False, None


async def _flow(job: Job, country_id: str):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.errors import FloodWaitError, PhoneNumberBannedError
    from telethon.tl.functions.auth import ResendCodeRequest

    if not TELETHON_API_ID or not TELETHON_API_HASH:
        job.push("error", {"msg": "Brak TELETHON_API_ID lub TELETHON_API_HASH w .env"})
        job.end()
        return

    order = None
    two_fa_pwd = None
    two_fa_email = None

    try:
        # ── 1. Kup numer z 5SIM ───────────────────────────────────────────────
        job.push("step", {"icon": "🛒", "msg": "Kupowanie numeru Telegram z 5SIM..."})
        try:
            order = await asyncio.to_thread(_buy_number_sync, country_id)
        except FiveSimError as exc:
            job.push("error", {"msg": f"5SIM błąd zakupu: {exc}"})
            job.end()
            return
        except Exception as exc:
            job.push("error", {"msg": f"Błąd zakupu: {exc}"})
            job.end()
            return

        phone = "+" + re.sub(r"[^0-9]", "", str(order.phone))
        job.push("number_bought", {
            "phone": phone,
            "order_id": order.id,
            "price": order.price,
            "msg": f"Zakupiono: {phone}  |  order #{order.id}  |  ${order.price:.4f}",
        })

        # ── 2. Połącz Telethon ────────────────────────────────────────────────
        job.push("step", {"icon": "🔌", "msg": "Łączenie z Telegram..."})
        client = TelegramClient(StringSession(), int(TELETHON_API_ID), TELETHON_API_HASH)
        await client.connect()
        job.push("step", {"icon": "✅", "msg": "Połączono z serwerami Telegram"})

        try:
            # ── 3. Wyślij żądanie kodu ────────────────────────────────────────
            job.push("step", {"icon": "📤", "msg": f"Wysyłanie kodu weryfikacyjnego na {phone}..."})
            try:
                sent = await client.send_code_request(phone)
            except FloodWaitError as exc:
                job.push("error", {"msg": f"FloodWait: poczekaj {exc.seconds}s i spróbuj ponownie"})
                await asyncio.to_thread(_cancel_order_sync, order)
                return
            except PhoneNumberBannedError:
                job.push("error", {"msg": "Numer zablokowany przez Telegram"})
                await asyncio.to_thread(_cancel_order_sync, order)
                return

            code_type = type(sent.type).__name__
            phone_code_hash = sent.phone_code_hash
            job.push("step", {"icon": "ℹ️", "msg": f"Typ kodu: {code_type}"})

            # ── Case A: Kod w aplikacji → ResendCode + auto-retry nowym numerem ─
            if "App" in code_type:
                next_name = type(sent.next_type).__name__ if sent.next_type else "brak"
                job.push("step", {"icon": "ℹ️", "msg": f"App-type | next_type: {next_name} — próba ResendCode..."})
                sms_forced = False
                try:
                    resent = await client(ResendCodeRequest(phone, phone_code_hash))
                    new_type = type(resent.type).__name__
                    if "App" not in new_type:
                        code_type = new_type
                        phone_code_hash = resent.phone_code_hash
                        sent = resent
                        sms_forced = True
                        job.push("step", {"icon": "✅", "msg": f"ResendCode: przełączono na {code_type}"})
                    else:
                        job.push("step", {"icon": "⚠️", "msg": f"ResendCode: nadal {new_type} — numer ma istniejące sesje"})
                except Exception as exc:
                    job.push("step", {"icon": "⚠️", "msg": f"ResendCode błąd: {exc}"})

                # Jeśli ResendCode nie pomógł → anuluj i kup nowe numery (do 2 razy)
                if not sms_forced:
                    job.push("step", {"icon": "♻️", "msg": f"Anulowanie {phone} — kupowanie nowego numeru..."})
                    await asyncio.to_thread(_cancel_order_sync, order)

                    for _nr in range(1, 3):
                        job.push("step", {"icon": "🛒", "msg": f"Auto-retry #{_nr}: zakup nowego numeru..."})
                        try:
                            order = await asyncio.to_thread(_buy_number_sync, country_id)
                        except Exception as exc:
                            job.push("step", {"icon": "⚠️", "msg": f"Błąd zakupu #{_nr}: {exc}"}); continue

                        phone = "+" + re.sub(r"[^0-9]", "", str(order.phone))
                        job.push("number_bought", {
                            "phone": phone, "order_id": order.id, "price": order.price,
                            "msg": f"Nowy numer: {phone}  |  #{order.id}  |  ${order.price:.4f}",
                        })
                        try:
                            sent = await client.send_code_request(phone)
                        except FloodWaitError as exc:
                            job.push("error", {"msg": f"FloodWait {exc.seconds}s — spróbuj później"})
                            await asyncio.to_thread(_cancel_order_sync, order); return
                        except PhoneNumberBannedError:
                            job.push("step", {"icon": "⚠️", "msg": "Numer zablokowany, próbuję kolejny..."})
                            await asyncio.to_thread(_cancel_order_sync, order); continue

                        code_type = type(sent.type).__name__
                        phone_code_hash = sent.phone_code_hash
                        job.push("step", {"icon": "ℹ️", "msg": f"Typ kodu nowego numeru: {code_type}"})

                        if "App" in code_type:
                            try:
                                resent = await client(ResendCodeRequest(phone, phone_code_hash))
                                nt = type(resent.type).__name__
                                if "App" not in nt:
                                    code_type = nt
                                    phone_code_hash = resent.phone_code_hash
                                    sent = resent
                                    sms_forced = True
                                    job.push("step", {"icon": "✅", "msg": f"SMS wymuszony → {code_type}"})
                                    break
                                else:
                                    job.push("step", {"icon": "⚠️", "msg": "Kolejny numer też App-type po ResendCode"})
                                    await asyncio.to_thread(_cancel_order_sync, order); continue
                            except Exception as exc:
                                job.push("step", {"icon": "⚠️", "msg": f"ResendCode: {exc}"})
                                await asyncio.to_thread(_cancel_order_sync, order); continue
                        else:
                            sms_forced = True
                            break

                if not sms_forced:
                    # Ostatnia deska ratunku — formularz manualny
                    job.push("app_code", {
                        "phone": phone,
                        "msg": "Wszystkie dostępne numery mają istniejące sesje TG. Wpisz kod z aplikacji Telegram.",
                    })
                    code = job.wait_input("app_manual_code", timeout=300)
                    if not code:
                        job.push("error", {"msg": "Timeout — anulowanie."})
                        await asyncio.to_thread(_cancel_order_sync, order); return

                    job.push("step", {"icon": "🔐", "msg": f"Loguję z kodem {code}..."})
                    ok, two_fa_pwd = await _sign_in_with_code(client, phone, code, phone_code_hash, job)
                    if not ok:
                        await asyncio.to_thread(_cancel_order_sync, order); return

                    session_str = client.session.save()
                    saved_path = await asyncio.to_thread(_save_session, phone, session_str)
                    await asyncio.to_thread(_cancel_order_sync, order)
                    acc_id = await asyncio.to_thread(
                        _save_account_sync, phone, country_id, order.id,
                        saved_path, two_fa_pwd, two_fa_email, session_str,
                    )
                    job.push("success", {
                        "phone": phone, "acc_id": acc_id,
                        "session_preview": session_str[:48] + "…",
                        "session_file": saved_path,
                        "msg": f"Zalogowano! ID: {acc_id}  |  Sesja: {saved_path}",
                    })
                    return

            # ── Case B: Email weryfikacja ──────────────────────────────────────
            if "Email" in code_type or "Setup" in code_type:
                hint = (
                    getattr(sent.type, "email_pattern", None)
                    or getattr(sent.type, "email", None)
                    or "wizzair"
                )
                two_fa_email = hint
                job.push("need_email_code", {
                    "hint": hint,
                    "msg": f"Telegram wymaga kodu z emaila: {hint}",
                })
                code = job.wait_input("email_code", timeout=300)
                if not code:
                    job.push("error", {"msg": "Timeout: brak kodu email (5 min)"})
                    await asyncio.to_thread(_cancel_order_sync, order)
                    return

            else:
                # ── Case C: SMS / Call → auto-polling 5SIM (manualna rezerwa po 90s) ─
                _SMS_POLL_SEC    = 5
                _SMS_TIMEOUT_SEC = 300
                _SMS_FALLBACK_SEC = 90

                job.push("step", {
                    "icon": "📡",
                    "msg": f"Automatyczny polling 5SIM co {_SMS_POLL_SEC}s (maks. {_SMS_TIMEOUT_SEC}s)...",
                })

                code = None
                _start    = time.monotonic()
                deadline  = _start + _SMS_TIMEOUT_SEC
                attempt   = 0
                _fallback_shown = False

                while time.monotonic() < deadline:
                    _elapsed = int(time.monotonic() - _start)

                    # Formularz manualny pojawia się dopiero po 90s braku SMS
                    if not _fallback_shown and _elapsed >= _SMS_FALLBACK_SEC:
                        _fallback_shown = True
                        job.push("sms_fallback", {
                            "phone": phone,
                            "msg": f"5SIM nie zwrócił kodu przez {_SMS_FALLBACK_SEC}s. Możesz wpisać ręcznie poniżej (lub poczekaj dalej).",
                        })

                    # Sprawdź ręczne wpisanie (non-blocking)
                    manual = job.inputs.get("sms_manual_code")
                    if manual:
                        code = manual
                        job.push("step", {"icon": "✏️", "msg": f"Kod ręczny: {code}"})
                        break

                    # Poll 5SIM
                    attempt += 1
                    try:
                        updated = await asyncio.to_thread(_check_order_sync, order)
                        if updated.sms:
                            sms = updated.sms[0]
                            c = sms.activation_code or _extract_code(sms.text)
                            if c:
                                code = c
                                job.push("sms_received", {
                                    "code": c,
                                    "text": sms.text,
                                    "msg": f"SMS z 5SIM! Kod: {c}  |  Treść: {sms.text[:80]}",
                                })
                                break
                    except Exception as exc:
                        job.push("step", {"icon": "⚠️", "msg": f"Poll #{attempt}: {exc}"})

                    # Postęp co 3 próby (co 15s) — jedna aktualizowana linia w logu
                    if attempt % 3 == 1:
                        _remaining = int(deadline - time.monotonic())
                        job.push("sms_auto_polling", {
                            "attempt": attempt,
                            "elapsed": _elapsed,
                            "remaining": _remaining,
                            "msg": f"Poll #{attempt} — {_elapsed}s / {_remaining}s pozostało",
                        })

                    await asyncio.sleep(_SMS_POLL_SEC)

                if not code:
                    job.push("error", {"msg": f"Timeout {_SMS_TIMEOUT_SEC}s — brak SMS i brak kodu ręcznego. Anulowanie numeru."})
                    await asyncio.to_thread(_cancel_order_sync, order)
                    return

            # ── 4. Zaloguj się ────────────────────────────────────────────────
            job.push("step", {"icon": "🔐", "msg": f"Logowanie z kodem {code}..."})
            ok, two_fa_pwd = await _sign_in_with_code(client, phone, code, phone_code_hash, job)
            if not ok:
                await asyncio.to_thread(_cancel_order_sync, order)
                return

            # ── 5. Sukces — zapisz sesję i DB ─────────────────────────────────
            session_str = client.session.save()
            saved_path = await asyncio.to_thread(_save_session, phone, session_str)

            job.push("step", {"icon": "💾", "msg": "Finalizowanie zamówienia 5SIM..."})
            await asyncio.to_thread(_finish_order_sync, order)

            job.push("step", {"icon": "🗄️", "msg": "Zapisywanie konta do bazy danych..."})
            acc_id = await asyncio.to_thread(
                _save_account_sync, phone, country_id, order.id,
                saved_path, two_fa_pwd, two_fa_email, session_str,
            )

            job.push("success", {
                "phone": phone,
                "acc_id": acc_id,
                "session_preview": session_str[:48] + "…",
                "session_file": saved_path,
                "msg": f"Zalogowano! ID: {acc_id}  |  Sesja: {saved_path}",
            })

        finally:
            await client.disconnect()

    except Exception as exc:
        job.push("error", {"msg": f"Nieoczekiwany błąd: {exc}"})
        if order is not None:
            await asyncio.to_thread(_cancel_order_sync, order)
    finally:
        job.end()

# ── Manual login flow (bez 5SIM) ─────────────────────────────────────────────
def _run_manual_login_thread(job: Job, phone: str):
    asyncio.run(_manual_login_flow(job, phone))


async def _manual_login_flow(job: Job, phone: str):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.errors import FloodWaitError, PhoneNumberBannedError
    from telethon.tl.functions.auth import ResendCodeRequest

    if not TELETHON_API_ID or not TELETHON_API_HASH:
        job.push("error", {"msg": "Brak TELETHON_API_ID / TELETHON_API_HASH"})
        job.end()
        return

    two_fa_pwd = None
    two_fa_email = None

    try:
        job.push("step", {"icon": "🔌", "msg": f"Łączenie z Telegram dla {phone}..."})
        client = TelegramClient(StringSession(), int(TELETHON_API_ID), TELETHON_API_HASH)
        await client.connect()

        try:
            job.push("step", {"icon": "📤", "msg": "Wysyłanie żądania kodu..."})
            try:
                sent = await client.send_code_request(phone)
            except FloodWaitError as exc:
                job.push("error", {"msg": f"FloodWait: czekaj {exc.seconds}s"})
                return
            except PhoneNumberBannedError:
                job.push("error", {"msg": "Numer zablokowany przez Telegram"})
                return

            code_type = type(sent.type).__name__
            phone_code_hash = sent.phone_code_hash
            job.push("step", {"icon": "ℹ️", "msg": f"Typ kodu: {code_type}"})

            # Spróbuj wymusić SMS jeśli kod idzie do aplikacji
            if "App" in code_type and sent.next_type:
                try:
                    resent = await client(ResendCodeRequest(phone, phone_code_hash))
                    code_type = type(resent.type).__name__
                    phone_code_hash = resent.phone_code_hash
                    job.push("step", {"icon": "✅", "msg": f"Wymuszono SMS → {code_type}"})
                except Exception:
                    pass

            if "Email" in code_type or "Setup" in code_type:
                hint = (getattr(sent.type, "email_pattern", None)
                        or getattr(sent.type, "email", None) or "email")
                two_fa_email = hint
                job.push("need_email_code", {"hint": hint,
                    "msg": f"Kod z emaila: {hint}"})
                code = job.wait_input("email_code", timeout=300)
            elif "App" in code_type:
                job.push("app_code", {"phone": phone,
                    "msg": "Kod wysłany do aplikacji Telegram — przepisz go poniżej."})
                code = job.wait_input("app_manual_code", timeout=300)
            else:
                job.push("waiting_sms", {"phone": phone,
                    "msg": "Oczekiwanie na SMS lub wpisz kod ręcznie."})
                code = job.wait_input("sms_manual_code", timeout=300)

            if not code:
                job.push("error", {"msg": "Timeout: brak kodu (5 min)"})
                return

            job.push("step", {"icon": "🔐", "msg": f"Logowanie z kodem {code}..."})
            ok, two_fa_pwd = await _sign_in_with_code(client, phone, code, phone_code_hash, job)
            if not ok:
                return

            session_str = client.session.save()
            saved_path = await asyncio.to_thread(_save_session, phone, session_str)
            job.push("step", {"icon": "🗄️", "msg": "Zapisywanie do bazy..."})
            acc_id = await asyncio.to_thread(
                _save_account_sync, phone, "manual", None,
                saved_path, two_fa_pwd, two_fa_email, session_str,
            )
            job.push("success", {
                "phone": phone, "acc_id": acc_id,
                "msg": f"Zalogowano! ID: {acc_id}",
            })

        finally:
            await client.disconnect()

    except Exception as exc:
        job.push("error", {"msg": f"Nieoczekiwany błąd: {exc}"})
    finally:
        job.end()


# ── Import session from file flow ─────────────────────────────────────────────
def _run_import_session_thread(job: Job, session_file: str):
    asyncio.run(_import_session_flow(job, session_file))


async def _import_session_flow(job: Job, session_file: str):
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    if not TELETHON_API_ID or not TELETHON_API_HASH:
        job.push("error", {"msg": "Brak TELETHON_API_ID / TELETHON_API_HASH"})
        job.end()
        return

    try:
        job.push("step", {"icon": "📂", "msg": f"Wczytywanie: {os.path.basename(session_file)}"})
        with open(session_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        phone = data.get("phone", "")
        session_str = data.get("session", "")

        if not session_str:
            job.push("error", {"msg": "Plik sesji nie zawiera danych sesji"})
            return

        job.push("step", {"icon": "🔌", "msg": f"Łączenie z Telegram dla {phone}..."})
        client = TelegramClient(StringSession(session_str), int(TELETHON_API_ID), TELETHON_API_HASH)

        try:
            await client.connect()

            if not await client.is_user_authorized():
                job.push("error", {"msg": "Sesja wygasła lub nieważna — wymagane ponowne logowanie"})
                return

            me = await client.get_me()
            actual_phone = getattr(me, "phone", "") or phone
            if actual_phone and not actual_phone.startswith("+"):
                actual_phone = "+" + actual_phone

            job.push("step", {"icon": "✅", "msg": f"Sesja aktywna! Tel: {actual_phone}"})

            new_session_str = client.session.save()
            saved_path = await asyncio.to_thread(_save_session, actual_phone or phone, new_session_str)

            job.push("step", {"icon": "🗄️", "msg": "Zapisywanie do bazy..."})
            acc_id = await asyncio.to_thread(
                _save_account_sync, actual_phone or phone, "session_import", None,
                saved_path, None, None, new_session_str,
            )
            job.push("success", {
                "phone": actual_phone or phone,
                "acc_id": acc_id,
                "msg": f"Zaimportowano! ID: {acc_id}",
            })

        finally:
            await client.disconnect()

    except FileNotFoundError:
        job.push("error", {"msg": f"Plik nie istnieje: {session_file}"})
    except json.JSONDecodeError:
        job.push("error", {"msg": "Nieprawidłowy format pliku JSON"})
    except Exception as exc:
        job.push("error", {"msg": f"Błąd: {exc}"})
    finally:
        job.end()


# ── Delete all chats flow ─────────────────────────────────────────────────────
def _run_delete_chats_thread(job: Job, acc_id: str):
    asyncio.run(_delete_chats_flow(job, acc_id))


async def _delete_chats_flow(job: Job, acc_id: str):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.functions.channels import LeaveChannelRequest
    from telethon.tl.functions.messages import DeleteHistoryRequest

    phone, session_str = await asyncio.to_thread(_load_session_string, acc_id)
    if not session_str:
        job.push("error", {"msg": f"Brak sesji dla konta {acc_id}"})
        job.end()
        return

    job.push("step", {"icon": "🔌", "msg": f"Łączenie konta {phone}..."})
    client = TelegramClient(StringSession(session_str), int(TELETHON_API_ID), TELETHON_API_HASH)
    await client.connect()

    try:
        if not await client.is_user_authorized():
            job.push("error", {"msg": "Sesja wygasła lub nieprawidłowa"})
            return

        job.push("step", {"icon": "📋", "msg": "Pobieram listę dialogów..."})
        dialogs = await client.get_dialogs(limit=None)
        total = len(dialogs)
        job.push("step", {"icon": "📊", "msg": f"Znaleziono {total} chatów/grup/kanałów"})

        deleted = 0
        errors = 0
        for dialog in dialogs:
            name = dialog.name or "?"
            try:
                if dialog.is_channel or dialog.is_group:
                    await client(LeaveChannelRequest(dialog.entity))
                    job.push("step", {"icon": "🚪", "msg": f"Opuszczono: {name}"})
                else:
                    await client(DeleteHistoryRequest(
                        peer=dialog.entity,
                        max_id=0,
                        just_clear=False,
                        revoke=True,
                    ))
                    job.push("step", {"icon": "🗑️", "msg": f"Usunięto czat: {name}"})
                deleted += 1
                await asyncio.sleep(0.4)
            except Exception as exc:
                errors += 1
                job.push("step", {"icon": "⚠️", "msg": f"Pominięto {name}: {exc}"})

        job.push("success", {
            "msg": f"Zakończono! Usunięto/opuszczono {deleted}/{total} chatów  |  błędy: {errors}"
        })

    finally:
        await client.disconnect()
        job.end()


# ── Health / legacy ───────────────────────────────────────────────────────────
@app.route("/health")
@require_auth
def health():
    return jsonify({
        "status": "ok",
        "services": {
            "redis": _redis_status(),
            "postgres": _postgres_status(),
            "telethon_version": telethon_version,
        },
    })


@app.route("/products")
@require_auth
def products():
    try:
        prods = FiveSim(api_key=API_KEY).guest.get_products(Country.ANY_COUNTRY, Operator.ANY_OPERATOR)
        result = [
            {"product": p.value if hasattr(p, "value") else str(p),
             "details": {k: v for k, v in info.__dict__.items() if not k.startswith("_")}
             if hasattr(info, "__dict__") else str(info)}
            for p, info in prods.items()
        ]
        return jsonify({"count": len(result), "products": result})
    except FiveSimError as exc:
        return jsonify({"error": str(exc)}), 500


def _postgres_status():
    try:
        conn = _db_conn()
        conn.close()
        return "ok"
    except Exception as exc:
        return f"error: {exc}"


def _redis_status():
    try:
        return "ok" if redis_client.ping() else "unavailable"
    except Exception as exc:
        return f"error: {exc}"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=FLASK_DEBUG)
