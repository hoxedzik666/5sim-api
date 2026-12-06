"""POST /d/<token>/session must hand the session file to exactly one request.

Two parallel requests with the same claim cookie both pass the "link is claimed" check before either
commits. The link transition claimed -> delivered is the gate: the request that loses it must not
return a second copy of the file or purge anything.
"""
from __future__ import annotations

import json
from unittest.mock import patch

from app.extensions import db
from app.models import DeliveryLink, StockItem
from tests.test_telegram import (
    SESSION_STRING,
    add_tg_stock_item,
    buyer_client,
    make_tg_product,
    new_link,
)

FAKE_FILE = {"phone": "+79001234567", "session": SESSION_STRING, "username": "u", "first_name": "T", "user_id": 1}


def test_losing_a_parallel_session_download_gets_no_file(app, admin):
    product_id = make_tg_product(app)
    item_id = add_tg_stock_item(app, product_id)
    link_id, token = new_link(admin, product_id)
    buyer = buyer_client(app)
    buyer.post(f"/d/{token}/claim")

    def winner_commits_first(*_args, **_kwargs):
        # Another request delivered this link while this one was talking to Telegram.
        with db.engine.begin() as conn:
            conn.execute(db.update(DeliveryLink).where(DeliveryLink.id == link_id).values(status="delivered"))
        return dict(FAKE_FILE)

    with patch("app.services.telegram.prepare_session_for_download", side_effect=winner_commits_first):
        resp = buyer.post(f"/d/{token}/session")

    assert resp.status_code == 409
    assert "attachment" not in resp.headers.get("Content-Disposition", "")
    assert SESSION_STRING not in resp.get_data(as_text=True)

    with app.app_context():
        # The loser changed nothing: the stored session is untouched and no second delivery is audited.
        assert db.session.get(StockItem, item_id).payload_enc != ""


def test_the_winning_session_download_still_returns_the_file(app, admin):
    product_id = make_tg_product(app)
    add_tg_stock_item(app, product_id)
    link_id, token = new_link(admin, product_id)
    buyer = buyer_client(app)
    buyer.post(f"/d/{token}/claim")

    with patch("app.services.telegram.prepare_session_for_download", return_value=dict(FAKE_FILE)):
        resp = buyer.post(f"/d/{token}/session")

    assert resp.status_code == 200
    assert json.loads(resp.get_data(as_text=True))["session"] == SESSION_STRING
    with app.app_context():
        assert db.session.get(DeliveryLink, link_id).status == "delivered"

    # A repeat after the delivery is refused, not served again.
    with patch("app.services.telegram.prepare_session_for_download", return_value=dict(FAKE_FILE)):
        again = buyer.post(f"/d/{token}/session")
    assert again.status_code == 409
    assert SESSION_STRING not in again.get_data(as_text=True)
