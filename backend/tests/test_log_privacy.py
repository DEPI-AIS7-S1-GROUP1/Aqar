"""No personal data in logs: signup and login never log an email, a phone or a password.

Runs without a database (the session is a small fake), so it runs everywhere.
tests/test_auth.py has the same check against Postgres.
"""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import auth as auth_api
from app.core import config
from app.core.auth import hash_password
from app.core.db import get_session
from app.core.privacy import install_log_redaction, mask_email, redact
from app.main import app

EMAIL = "manal.secret@gmail.com"
PHONE = "01012345678"
PASSWORD = "Sup3rSecretPass"
NAME = "منال الاختبار"


class FakeDb:
    """Answers the few queries signup and login run, by SQL text."""

    def __init__(self, existing: bool = False):
        self.existing = existing
        self.hash = hash_password(PASSWORD)

    def execute(self, statement, params=None):
        sql = str(statement)
        row = None
        if "FROM users WHERE email" in sql:
            if "password_hash" in sql:
                row = SimpleNamespace(user_id="usr_log", password_hash=self.hash, role="customer")
            elif self.existing:
                row = SimpleNamespace(user_id="usr_log")
        elif "FROM users WHERE user_id" in sql:
            row = SimpleNamespace(user_id="usr_log", email=EMAIL, name=NAME, role="customer",
                                  created_at=datetime.now(UTC))
        elif "COUNT(*)" in sql:
            row = SimpleNamespace(count=0)
        return SimpleNamespace(fetchone=lambda: row)

    def commit(self):
        pass


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config.settings, "JWT_SECRET", "test-secret-for-log-privacy")
    auth_api._rate_limit_store.clear()

    def build(db=None):
        app.dependency_overrides[get_session] = lambda: db or FakeDb()
        return TestClient(app, raise_server_exceptions=False)

    yield build
    app.dependency_overrides.clear()
    auth_api._rate_limit_store.clear()


def _all_logged(caplog) -> str:
    """Every message, traceback and extra field of every captured record."""
    parts = []
    for record in caplog.records:
        parts.append(record.getMessage())
        parts.append(record.exc_text or "")
        parts.extend(str(v) for k, v in vars(record).items() if k not in {"msg", "args"})
    return "\n".join(parts)


def _assert_no_personal_data(logged: str):
    assert EMAIL not in logged
    assert "manal.secret" not in logged
    assert PHONE not in logged
    assert PASSWORD not in logged
    assert NAME not in logged


def test_signup_and_login_logs_contain_no_email(client, caplog):
    caplog.set_level(logging.DEBUG)
    c = client()
    signup = c.post("/api/v1/auth/signup", json={
        "email": EMAIL, "password": PASSWORD, "name": NAME,
        "phone": PHONE, "contact_consent": True})
    assert signup.status_code == 201, signup.text
    login = c.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert login.status_code == 200, login.text

    logged = _all_logged(caplog)
    _assert_no_personal_data(logged)
    assert "m**@gmail.com" in logged  # the signup line is still useful, just masked


def test_failed_signup_and_login_logs_contain_no_email(client, caplog):
    caplog.set_level(logging.DEBUG)
    c = client(FakeDb(existing=True))
    assert c.post("/api/v1/auth/signup", json={
        "email": EMAIL, "password": PASSWORD, "name": NAME}).status_code == 409
    assert c.post("/api/v1/auth/login", json={
        "email": EMAIL, "password": "wrong-password"}).status_code == 401
    _assert_no_personal_data(_all_logged(caplog))


def test_validation_errors_do_not_log_the_submitted_values(client, caplog):
    """pydantic puts the submitted value in the error ("input"); it must not reach the log."""
    caplog.set_level(logging.DEBUG)
    c = client()
    bad_phone = c.post("/api/v1/auth/signup", json={
        "email": EMAIL, "password": PASSWORD, "name": NAME, "phone": "call 01012345678 now"})
    short_password = c.post("/api/v1/auth/signup", json={
        "email": EMAIL, "password": "Sup3r", "name": NAME})
    bad_email = c.post("/api/v1/auth/login", json={"email": "manal.secret@", "password": PASSWORD})
    assert {bad_phone.status_code, short_password.status_code, bad_email.status_code} == {422}

    logged = _all_logged(caplog)
    _assert_no_personal_data(logged)
    assert "Sup3r'" not in logged and "manal.secret@" not in logged
    assert "Validation error occurred" in logged  # still logged, with field and reason


# ------------------------------------------------------------------ helpers

@pytest.mark.parametrize(("email", "masked"), [
    ("manal@gmail.com", "m**@gmail.com"),
    ("a@x.io", "a**@x.io"),
    ("not an email", "***"),
    (None, "***"),
])
def test_mask_email(email, masked):
    assert mask_email(email) == masked


def test_redact_masks_emails_and_removes_phones_but_keeps_ids_and_timings():
    text = ("user usr_123 manal@gmail.com +201012345678 / 0101 234 5678 "
            "conv_9a50f648 took 1234.56 ms on 2026-12-06")
    out = redact(text)
    assert "manal@" not in out and "m**@gmail.com" in out
    assert "1012345678" not in out and "0101 234 5678" not in out
    assert "usr_123" in out and "conv_9a50f648" in out
    assert "1234.56" in out and "2026-12-06" in out


def test_exception_text_in_a_log_is_redacted(caplog):
    install_log_redaction()
    caplog.set_level(logging.ERROR)
    try:
        raise ValueError(f'duplicate key: Key (email)=({EMAIL}) already exists')
    except ValueError:
        logging.getLogger("tests.privacy").exception("insert failed for %s", EMAIL)
    _assert_no_personal_data(_all_logged(caplog))


# ------------------------------------------------------------------ uvicorn access log

def _through_factory(msg, args):
    install_log_redaction()
    factory = logging.getLogRecordFactory()
    return factory("uvicorn.access", logging.INFO, __file__, 1, msg, args, None)


def test_uvicorn_access_record_keeps_its_args_and_is_redacted():
    from uvicorn.logging import AccessFormatter

    args = ("127.0.0.1:5000", "GET", "/api/v1/x?email=a@b.com", "1.1", 200)
    record = _through_factory('%s - "%s %s HTTP/%s" %d', args)

    # uvicorn unpacks exactly five values: the shape must survive.
    assert isinstance(record.args, tuple) and len(record.args) == 5
    assert record.args[4] == 200  # numbers untouched (%d)

    line = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s',
                           use_colors=False).format(record)
    assert "a@b.com" not in line and "a**@b.com" in line
    assert '127.0.0.1:5000 - "GET /api/v1/x?email=a**@b.com HTTP/1.1" 200' in line
    assert record.getMessage() == '127.0.0.1:5000 - "GET /api/v1/x?email=a**@b.com HTTP/1.1" 200'


def test_dict_args_keep_their_keys_and_no_args_collapses():
    record = _through_factory("user %(email)s count %(n)d", {"email": "manal@gmail.com", "n": 3})
    assert record.args == {"email": "m**@gmail.com", "n": 3}
    assert record.getMessage() == "user m**@gmail.com count 3"

    plain = _through_factory("call 01012345678 or manal@gmail.com", ())
    assert plain.getMessage() == "call [phone] or m**@gmail.com"
    assert plain.args == ()
