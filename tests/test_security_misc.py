import json
import logging

import pytest

from common.config import Settings
from common.logging import JsonFormatter, redact
from common.security import constant_time_equals, hash_password, hash_token, new_token, verify_password


def test_password_hash_roundtrip_and_long_passphrase():
    h = hash_password("a" * 100 + "X")
    assert verify_password("a" * 100 + "X", h) and not verify_password("a" * 100 + "Y", h)  # not truncated at 72 bytes
    assert not verify_password("x", "garbage-hash")
    with pytest.raises(ValueError):
        hash_password("short")


def test_tokens_unique_and_keyed():
    a, b = new_token(), new_token()
    assert a != b and hash_token(a, "k1") != hash_token(a, "k2") and len(hash_token(a, "k")) == 64
    assert constant_time_equals("abc", "abc") and not constant_time_equals("abc", "abd")


def test_log_redaction_covers_telegram_token_and_passwords():
    t = "https://api.telegram.org/bot123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef/sendMessage"
    assert "ABCDEFGH" not in redact(t)
    assert "hunter2" not in redact("password=hunter2 user=x")
    assert "tok_abc" not in redact('{"access_token": "tok_abc"}')
    rec = logging.LogRecord("x", logging.INFO, "f", 1, "login with password=%s", ("s3cret",), None)
    rec.api_key = "api_key=zzz999"
    out = json.loads(JsonFormatter().format(rec))
    assert "s3cret" not in json.dumps(out) and "zzz999" not in json.dumps(out)
    assert out["level"] == "INFO" and out["ts"].endswith("+00:00")


def test_missing_credentials_downgrade_to_demo():
    assert Settings(provider="kite").provider == "demo" and Settings(provider="kite").demo_mode
    s = Settings(provider="kite", kite_api_key="k", kite_access_token="t")
    assert s.provider == "kite" and not s.demo_mode
    assert Settings(provider="csv_eod").provider == "demo"
    with pytest.raises(ValueError):
        Settings(provider="bogus")


def test_production_refuses_default_secrets():
    with pytest.raises(RuntimeError):
        Settings(env="production", api_secret="change-me").assert_production_safe()
    with pytest.raises(RuntimeError):
        Settings(env="production", api_secret="s" * 40).assert_production_safe()  # placeholder DB password
    Settings(env="production", api_secret="s" * 40, database_url="postgresql+psycopg://a:realpw@h/db").assert_production_safe()


def test_secrets_not_in_repr():
    s = Settings(telegram_bot_token="123:abc", kite_api_key="kk", api_secret="s" * 40)
    assert "123:abc" not in repr(s) and "kk" not in repr(s) and "s" * 40 not in repr(s)
