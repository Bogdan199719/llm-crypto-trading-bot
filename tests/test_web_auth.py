from unittest.mock import patch

from itsdangerous import SignatureExpired

from app.web import auth


class DummyRequest:
    def __init__(self, token: str | None):
        self.cookies = {auth.SESSION_COOKIE: token} if token is not None else {}


def test_get_session_username_returns_none_when_cookie_missing():
    assert auth.get_session_username(DummyRequest(None)) is None


def test_get_session_username_enforces_server_side_ttl():
    request = DummyRequest("signed-token")
    serializer = type(
        "ExpiredSerializer",
        (),
        {"loads": lambda self, token, max_age=None: (_ for _ in ()).throw(SignatureExpired("expired"))},
    )()

    with patch("app.web.auth.get_serializer", return_value=serializer):
        assert auth.get_session_username(request) is None
