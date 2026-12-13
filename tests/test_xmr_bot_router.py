from decimal import Decimal

from app.bot.router import dispatch
from app.common.i18n import t_for
from app.extensions import db
from app.models import BotCustomer, Order, Product
from tests.test_delivery import make_product


class Messenger:
    def __init__(self):
        self.messages = []
        self.answered = []

    def send_message(self, chat_id, text, *, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))

    def answer_callback_query(self, callback_id):
        self.answered.append(callback_id)


def _update(user_id, *, chat_type="private", chat_id=None, callback=None):
    chat_id = user_id if chat_id is None else chat_id
    sender = {"id": user_id, "language_code": "en"}
    message = {"message_id": 1, "chat": {"type": chat_type, "id": chat_id}}
    if callback is not None:
        return {"callback_query": {"id": "test", "data": callback, "from": sender, "message": message}}
    return {"message": {**message, "from": sender, "text": "/catalog"}}


def test_groups_and_mismatched_sender_leave_no_customer(app):
    api = Messenger()
    with app.app_context():
        dispatch(_update(22, chat_type="group"), api)
        dispatch(_update(22, chat_id=21), api)
        assert db.session.scalar(db.select(db.func.count()).select_from(BotCustomer)) == 0
    assert not api.messages


def test_order_reference_cannot_disclose_another_customers_order(app):
    product_id = make_product(app)
    with app.app_context():
        customer = BotCustomer(telegram_user_id=21, language="en")
        db.session.add(customer)
        db.session.flush()
        db.session.add(Order(public_ref="HB-12345678", channel="telegram", bot_customer_id=customer.id,
                             product_id=product_id, price_usd=Decimal("3.55")))
        db.session.commit()
        api = Messenger()
        dispatch(_update(22, callback="v1:order:HB-12345678"), api)
        assert api.messages == [(22, t_for("en", "bot.order.unavailable"), None)]
        dispatch(_update(21, callback="v1:order:HB-12345678"), api)
        assert "HB-12345678" in api.messages[-1][1]


def test_catalog_lists_only_supported_visible_products(app):
    product_ids = [make_product(app, kind=kind, name=name) for name, kind in (
        ("In catalog", "secret_bundle"), ("Hidden", "secret_bundle"), ("Unsupported", "telegram_account"),
    )]
    with app.app_context():
        for index, product_id in enumerate(product_ids):
            product = db.session.get(Product, product_id)
            product.price_usd = Decimal("5")
            product.bot_visible = index != 1
        db.session.commit()
        api = Messenger()
        dispatch(_update(21), api)
        buttons = api.messages[0][2]["inline_keyboard"]
        assert [row[0]["callback_data"] for row in buttons] == [f"v1:buy:{product_ids[0]}", "v1:orders"]
