"""Bootstrap CLI shared by the panels: `python -m panels.<panel>.cli <command>`.

    create-owner --email <e-mail>    asks for the password twice with getpass; TOTP is enrolled in
                                     the browser at first login (contract section 7)
    reset-totp --email <e-mail>      lost authenticator: clears the seed (re-enrolment at next login)
                                     and signs the account out everywhere
    setup-code                       prints a one-time code for the browser first-run wizard (/setup),
                                     valid 30 minutes, single use; only works while no user exists

Nothing secret is ever printed: no password, TOTP seed, key or token. Each command writes an audit
event with the actor `cli`.
"""

from __future__ import annotations

import argparse
import getpass
import re
import sys
from collections.abc import Callable

import sqlalchemy as sa
from flask import Flask

from panels.common import audit, runtime
from panels.common.auth import hash_password, password_problem
from panels.common.extensions import db
from panels.common.i18n import catalog

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}$")


def _ask_password(prompt: Callable[[str], str]) -> str | None:
    first = prompt("Password: ")
    problem = password_problem(first)
    if problem:
        print(f"error: {catalog('en').get(problem, problem)}", file=sys.stderr)
        return None
    if prompt("Repeat password: ") != first:
        print("error: the passwords differ", file=sys.stderr)
        return None
    return first


def create_owner(app: Flask, email: str, prompt: Callable[[str], str] = getpass.getpass) -> int:
    email = email.strip().lower()
    if not _EMAIL.match(email):
        print("error: invalid e-mail address", file=sys.stderr)
        return 2
    with app.app_context():
        User = runtime.User()
        if db.session.scalar(sa.select(User.id).where(User.email == email)):
            print("error: a user with this e-mail already exists", file=sys.stderr)
            return 1
        password = _ask_password(prompt)
        if password is None:
            return 2
        user = User(email=email, role="owner", password_hash=hash_password(password))
        db.session.add(user)
        db.session.flush()
        audit.record("users.created", f"user:{user.id}", None, {"email": email, "role": "owner"}, actor_label="cli")
        db.session.commit()
    print(f"owner {email} created; sign in at the panel to enrol the authenticator")
    return 0


def reset_totp(app: Flask, email: str) -> int:
    email = email.strip().lower()
    with app.app_context():
        User = runtime.User()
        user = db.session.scalar(sa.select(User).where(User.email == email))
        if user is None:
            print("error: no such user", file=sys.stderr)
            return 1
        user.totp_secret_enc = None
        user.totp_last_step = None
        user.session_version += 1
        audit.record("users.reset_totp", f"user:{user.id}", actor_label="cli")
        db.session.commit()
    print(f"authenticator of {email} cleared; it is enrolled again at the next sign-in")
    return 0


def setup_code(app: Flask) -> int:
    """Print a one-time code for the /setup wizard (hash only in Redis, 30 minutes, single use).

    Only works while no user exists; the code is shown here once and never logged.
    """
    from panels.common import setup_views

    with app.app_context():
        try:
            present = setup_views.users_exist()
        except Exception as exc:
            print(f"error: database unavailable or not migrated ({type(exc).__name__})", file=sys.stderr)
            return 1
        if present:
            print("error: setup is closed; a user already exists (use create-owner)", file=sys.stderr)
            return 1
        try:
            code = setup_views.generate_code()
        except Exception as exc:
            print(f"error: Redis unavailable ({type(exc).__name__})", file=sys.stderr)
            return 1
        print(f"setup code: {code}")
        print(f"valid once for {setup_views.CODE_TTL_SEC // 60} minutes; open /setup/ in the browser and enter it")
    return 0


def main(make_app: Callable[[], Flask], prog: str, argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=prog)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_owner = sub.add_parser("create-owner", help="create an owner account (password via getpass)")
    p_owner.add_argument("--email", required=True)
    p_reset = sub.add_parser("reset-totp", help="clear a user's authenticator (lost phone)")
    p_reset.add_argument("--email", required=True)
    sub.add_parser("setup-code", help="print a one-time code for the browser first-run wizard")
    args = parser.parse_args(argv)
    app = make_app()
    if args.cmd == "create-owner":
        return create_owner(app, args.email)
    if args.cmd == "setup-code":
        return setup_code(app)
    return reset_totp(app, args.email)
