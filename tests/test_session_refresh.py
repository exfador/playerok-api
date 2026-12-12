import base64
import json
import threading
from types import SimpleNamespace

import pytest

from pok import session as sess
from pok.conn import Conn
from pok.defs import RequestFailedError
from pok.session import SessionKeeper


def jwt(**claims):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return f"{part({'alg': 'HS256'})}.{part(claims)}.sig"


class Headers(dict):
    def __init__(self, data=None, cookies=()):
        super().__init__({k.lower(): v for k, v in (data or {}).items()})
        self._cookies = list(cookies)

    def get(self, key, default=None):
        return super().get(key.lower(), default)

    def get_list(self, key):
        return self._cookies if key.lower() == "set-cookie" else []


class Response:
    def __init__(self, status, body=None, headers=None, cookies=()):
        self.status_code = status
        self._body = body
        self.headers = Headers(headers, cookies)
        self.content = json.dumps(body).encode() if body is not None else b""
        self.text = self.content.decode()

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


USER = "11111111-1111-1111-1111-111111111111"


def pair_conn(clock, access_exp=None, **extra):
    access = jwt(sub=USER, type="access", exp=access_exp or clock.now + 900, iat=clock.now - 10)
    refresh = jwt(sub=USER, sid="s1", type="refresh", iat=clock.now - 10)
    conn = Conn(cookies={"access": access, "refresh": refresh, "__ddg5_": "d", **extra})
    conn.session_keeper = SessionKeeper(conn, clock=clock, sleep=lambda _s: None)
    return conn


def refresh_ok(clock, ttl=900, iat_shift=5):
    new_access = jwt(sub=USER, type="access", exp=clock.now + ttl, iat=clock.now + iat_shift)
    new_refresh = jwt(sub=USER, sid="s1", type="refresh", iat=clock.now + iat_shift)
    return Response(204, headers={"X-Auth-Access-Expires-At": str(int(clock.now + ttl))}, cookies=[
        f"access={new_access}; Domain=.playerok.com; Path=/; HttpOnly; Secure",
        f"refresh={new_refresh}; Domain=.playerok.com; Path=/auth/v1/auth; HttpOnly; Secure",
    ]), new_access, new_refresh


def test_conn_accepts_new_scheme_without_token():
    conn = Conn(cookies={"access": jwt(sub=USER, type="access"), "refresh": jwt(sub=USER, sid="s")})
    assert conn.can_refresh_session
    with pytest.raises(ValueError):
        Conn(cookies={"__ddg5_": "x"})


def test_refresh_credential_falls_back_to_session_token():
    assert sess.refresh_credential({"token": jwt(sub=USER, sid="s", type="refresh")})
    assert sess.refresh_credential({"token": jwt(sub=USER, type="access")}) is None
    assert sess.refresh_credential({"token": "legacy"}) is None


def test_access_is_refreshed_ahead_of_expiry_and_cookies_rotate():
    clock = Clock()
    conn = pair_conn(clock, access_exp=clock.now + 30)
    response, new_access, new_refresh = refresh_ok(clock)
    calls = []
    conn._post_refresh = lambda credential: calls.append(credential) or response
    assert conn.ensure_fresh_access() is True
    assert conn.cookies["access"] == new_access
    assert conn.cookies["refresh"] == new_refresh
    assert conn.session_keeper.access_seconds_left() == pytest.approx(900)
    assert len(calls) == 1
    assert conn.ensure_fresh_access() is False


def test_fresh_access_is_not_refreshed():
    clock = Clock()
    conn = pair_conn(clock)
    conn._post_refresh = lambda credential: pytest.fail("should not refresh")
    assert conn.ensure_fresh_access() is False


def test_stale_set_cookie_does_not_roll_back_token():
    clock = Clock()
    conn = pair_conn(clock)
    current = conn.cookies["access"]
    older = jwt(sub=USER, type="access", iat=clock.now - 500)
    conn._ingest_cookie_header(f"access={older}; Domain=.playerok.com; Path=/")
    assert conn.cookies["access"] == current


def test_foreign_domain_auth_cookie_is_ignored():
    clock = Clock()
    conn = pair_conn(clock)
    current = conn.cookies["access"]
    newer = jwt(sub=USER, type="access", iat=clock.now + 100)
    conn._ingest_cookie_header(f"access={newer}; Domain=evil.com; Path=/")
    conn._ingest_cookie_header(f"access={newer}; Domain=playerok.com.evil.com; Path=/")
    assert conn.cookies["access"] == current


def test_legacy_session_disables_refresh():
    clock = Clock()
    conn = pair_conn(clock)
    conn._post_refresh = lambda credential: Response(401, headers={"X-Auth-Refresh": "skip"})
    assert conn.refresh_session() == sess.NO_REFRESH_SESSION
    clock.now += 10_000
    assert conn.refresh_session() == sess.NOT_APPLICABLE


def test_session_end_is_reported_once_and_paused():
    clock = Clock()
    conn = pair_conn(clock)
    ended = []
    conn.session_keeper.on_session_ended = lambda: ended.append(1)
    sent = []
    conn._post_refresh = lambda credential: sent.append(1) or Response(401)
    assert conn.refresh_session() == sess.SESSION_ENDED
    assert len(sent) == 2
    assert conn.refresh_session() == sess.NOT_APPLICABLE
    assert ended == [1]
    clock.now += 601
    assert conn.refresh_session() == sess.SESSION_ENDED


def test_transient_error_backs_off():
    clock = Clock()
    conn = pair_conn(clock)
    sent = []

    def boom(credential):
        sent.append(1)
        raise OSError("down")

    conn._post_refresh = boom
    assert conn.refresh_session() == sess.FAILED
    assert conn.refresh_session() == sess.FAILED
    assert len(sent) == 1
    clock.now += 31
    conn._post_refresh = lambda credential: Response(500)
    assert conn.refresh_session() == sess.FAILED


def test_concurrent_callers_refresh_once():
    clock = Clock()
    conn = pair_conn(clock, access_exp=clock.now + 10)
    response, _, _ = refresh_ok(clock)
    started, release, calls = threading.Event(), threading.Event(), []

    def slow(credential):
        calls.append(1)
        started.set()
        release.wait(2)
        return response

    conn._post_refresh = slow
    generation = conn.session_keeper.generation
    results = []
    first = threading.Thread(target=lambda: results.append(conn.session_keeper.recover(generation)))
    first.start()
    started.wait(2)
    second = threading.Thread(target=lambda: results.append(conn.session_keeper.recover(generation)))
    second.start()
    release.set()
    first.join(2)
    second.join(2)
    assert results == [True, True]
    assert calls == [1]


def graphql_conn(clock, responses, refresh_response=None):
    conn = pair_conn(clock)
    sent = []

    def perform(method, headers, prepared, original, files):
        sent.append((prepared["operationName"], headers.get("cookie")))
        return responses.pop(0)

    conn._transport.perform = perform
    if refresh_response is not None:
        conn._post_refresh = lambda credential: refresh_response
    return conn, sent


def test_unauthenticated_read_is_retried_after_refresh():
    clock = Clock()
    response, new_access, _ = refresh_ok(clock)
    denied = Response(200, {"errors": [{"message": "no", "extensions": {"code": "UNAUTHENTICATED"}}]})
    ok = Response(200, {"data": {"viewerBalance": {"id": "x"}}})
    conn, sent = graphql_conn(clock, [denied, ok], response)
    data = conn._graphql("viewerBalance", {})
    assert data == {"viewerBalance": {"id": "x"}}
    assert len(sent) == 2
    assert new_access in sent[1][1]


def test_viewer_null_triggers_refresh():
    clock = Clock()
    response, _, _ = refresh_ok(clock)
    viewer = {"id": USER, "username": "u"}
    conn, sent = graphql_conn(clock, [Response(200, {"data": {"viewer": None}}),
                                      Response(200, {"data": {"viewer": viewer}})], response)
    conn._apply_viewer(conn._graphql("viewer", {})["viewer"])
    assert conn.id == USER


def test_unauthenticated_mutation_retried_once_then_fails_cleanly():
    clock = Clock()
    conn, sent = graphql_conn(clock, [Response(401, None), Response(401, None)],
                              Response(401, headers={"X-Auth-Refresh": "skip"}))
    with pytest.raises(RequestFailedError):
        conn.read_chat("chat-1")
    assert len(sent) == 1


def test_unauthenticated_mutation_retried_after_refresh():
    clock = Clock()
    response, _, _ = refresh_ok(clock)
    chat = {"id": "chat-1", "__typename": "Chat"}
    conn, sent = graphql_conn(clock, [Response(401, None), Response(200, {"data": {"markChatAsRead": chat}})],
                              response)
    assert conn.read_chat("chat-1").id == "chat-1"
    assert len(sent) == 2


def test_honeypot_uses_any_auth_cookie_subject():
    from pok.defs import HoneypotDetectedException
    clock = Clock()
    conn = pair_conn(clock)
    with pytest.raises(HoneypotDetectedException):
        conn._apply_viewer({"id": "someone-else"})


def test_replace_cookies_resets_session_state():
    clock = Clock()
    conn = pair_conn(clock)
    conn._post_refresh = lambda credential: Response(401)
    conn.refresh_session()
    assert not conn.session_keeper.enabled
    conn.replace_cookies({"access": jwt(sub=USER, type="access", exp=clock.now + 900),
                          "refresh": jwt(sub=USER, sid="s2")})
    assert conn.session_keeper.enabled


def test_refresh_request_shape():
    clock = Clock()
    conn = pair_conn(clock)
    captured = {}

    class Session:
        def post(self, url, **options):
            captured.update(url=url, **options)
            return Response(204)

    conn._session = Session()
    conn._post_refresh(conn.cookies["refresh"])
    assert captured["url"] == "https://sapi.playerok.com/auth/v1/auth/refresh"
    assert captured["headers"]["origin"] == "https://playerok.com"
    assert captured["headers"]["sec-fetch-site"] == "same-site"
    assert "refresh=" in captured["headers"]["cookie"]
    assert captured["discard_cookies"] is True


def test_util_accepts_refresh_only_cookie_export(tmp_path):
    from lib import util
    path = tmp_path / "cookies.json"
    path.write_text(json.dumps([{"name": "refresh", "value": jwt(sub=USER, sid="s"), "domain": ".playerok.com",
                                 "path": "/"}]))
    jar, error = util.load_cookies_json(str(path))
    assert error is None and "refresh" in jar
    assert util.cookies_ok(f"refresh={jwt(sub=USER, sid='s')};")


def test_engine_persists_rotated_new_scheme_cookies(monkeypatch):
    from bot import core
    clock = Clock()
    conn = pair_conn(clock)
    stored = {"account": {"cookies": "; ".join(f"{k}={v}" for k, v in conn.cookies.items()), "token": "", "ddg5": "d"}}
    writes = []
    monkeypatch.setattr(core.cfg, "read", lambda name: json.loads(json.dumps(stored)))
    monkeypatch.setattr(core.cfg, "write", lambda name, data: writes.append(data))
    engine = SimpleNamespace(account=conn, config=stored)
    engine._config_cookie_jar = core.MarketBridge._config_cookie_jar
    assert core.MarketBridge._persist_rotated_cookies(engine) is False
    response, new_access, _ = refresh_ok(clock)
    conn._post_refresh = lambda credential: response
    conn.refresh_session()
    core.MarketBridge._persist_rotated_cookies(engine)
    assert writes and new_access in writes[-1]["account"]["cookies"]
