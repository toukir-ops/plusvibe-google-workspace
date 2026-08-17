import pytest

from plusvibe_gw.errors import ApiError, AuthError
from plusvibe_gw.http import HttpTransport, redact
from plusvibe_gw.ratelimit import RateLimiter

from conftest import FakeResponse, FakeSession


def transport(routes, **kwargs):
    return HttpTransport(
        "https://api.test/api/v1",
        session=FakeSession(routes),
        rate_limiter=RateLimiter(rate=1000),
        sleep=lambda _s: None,
        **kwargs,
    )


def test_redact_hides_secrets_recursively():
    payload = {"pipl_password": "s3cret", "accounts": [{"smtp_password": "x", "email": "a@b.c"}]}
    assert redact(payload) == {"pipl_password": "***", "accounts": [{"smtp_password": "***", "email": "a@b.c"}]}


def test_code_zero_with_credential_message_raises_auth_error():
    t = transport({"GET /ping": {"code": 0, "message": "User not found.", "data": {}}})
    with pytest.raises(AuthError):
        t.request("GET", "/ping")


def test_code_zero_with_other_message_raises_api_error():
    t = transport({"GET /ping": {"code": 0, "message": "provider disabled"}})
    with pytest.raises(ApiError) as excinfo:
        t.request("GET", "/ping")
    assert "provider disabled" in str(excinfo.value)
    assert not isinstance(excinfo.value, AuthError)


def test_code_one_passes_through():
    t = transport({"GET /ping": {"code": 1, "message": "success", "data": {"ok": True}}})
    assert t.request("GET", "/ping")["data"] == {"ok": True}


def test_retries_then_succeeds():
    attempts = {"n": 0}

    def handler(_call):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return FakeResponse({"message": "slow down"}, status=429)
        return FakeResponse({"code": 1, "data": []})

    t = transport({"GET /flaky": handler})
    assert t.request("GET", "/flaky")["code"] == 1
    assert attempts["n"] == 3


def test_retries_are_bounded_and_surface_the_error():
    t = transport({"GET /down": FakeResponse({"message": "boom"}, status=503)}, max_retries=2)
    with pytest.raises(ApiError) as excinfo:
        t.request("GET", "/down")
    assert excinfo.value.status == 503


def test_401_is_auth_error():
    t = transport({"GET /x": FakeResponse({"message": "nope"}, status=401)})
    with pytest.raises(AuthError):
        t.request("GET", "/x")
