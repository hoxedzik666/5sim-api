"""Payment values in free text (job errors, logs) are shortened, never shown whole (plan §0.8)."""
from app.common.logs import redact
from app.config import Config

DONATION = "44AFFq5kSiGBoZ4NMDwYtN18obc8AemS33DBLWs3H7otXft3XjrpDtQGv7SqSsaBYBb98uNbr2VBBEt7f2wfn3RVGQBEP3A"
TX_HASH = "ab" * 32


def test_monero_address_is_shortened():
    out = redact(f'DETAIL: Key (external_id)=({DONATION}) already exists.')
    assert DONATION not in out
    assert f"{DONATION[:8]}…{DONATION[-8:]}" in out


def test_integrated_length_address_is_shortened():
    integrated = DONATION + "1" * 11
    assert integrated not in redact(integrated) and DONATION not in redact(integrated)


def test_hex64_is_shortened_and_short_hex_kept():
    out = redact(f"tx {TX_HASH} job 1234abcd")
    assert TX_HASH not in out and f"{TX_HASH[:8]}…{TX_HASH[-8:]}" in out and "1234abcd" in out


def test_ordinary_text_untouched():
    text = "PermanentJobError: invalid_integration: choose a Telegram bot integration"
    assert redact(text) == text


def test_engine_hides_statement_parameters():
    assert Config.SQLALCHEMY_ENGINE_OPTIONS["hide_parameters"] is True
