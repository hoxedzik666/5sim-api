"""Remove the panel's Google Authenticator secret; the next login asks to set it up again.

Hybrid mode (Flask outside Docker): POSTGRES_HOST=localhost .venv/bin/python reset_totp.py
"""
import psycopg2

from config import POSTGRES_DB, POSTGRES_HOST, POSTGRES_PASSWORD, POSTGRES_PORT, POSTGRES_USER


def main() -> int:
    answer = input("Usunąć konfigurację Google Authenticator panelu? Wpisz 'tak': ").strip().lower()
    if answer != "tak":
        print("Anulowano.")
        return 1
    conn = psycopg2.connect(
        host=POSTGRES_HOST, port=POSTGRES_PORT, dbname=POSTGRES_DB,
        user=POSTGRES_USER, password=POSTGRES_PASSWORD, connect_timeout=5,
    )
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM panel_auth")
                deleted = cur.rowcount
    finally:
        conn.close()
    print("Usunięto konfigurację 2FA." if deleted else "2FA nie było skonfigurowane.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
