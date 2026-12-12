from __future__ import annotations

import base64
import json
import threading
import time
from email.utils import parsedate_to_datetime

from constants.transport import (
    AUTH_ACCESS_EXPIRES_HEADER,
    AUTH_COOKIE_NAMES,
    AUTH_REFRESH_AHEAD,
    AUTH_REFRESH_COOLDOWN,
    AUTH_REFRESH_MIN_INTERVAL,
    AUTH_REFRESH_SKIP_HEADER,
    AUTH_SESSION_ENDED_PAUSE,
)

REFRESHED = "refreshed"
NOT_APPLICABLE = "not-applicable"
NO_REFRESH_SESSION = "no-refresh-session"
SESSION_ENDED = "session-ended"
FAILED = "failed"


def jwt_claims(token) -> dict:
    if not isinstance(token, str) or token.count(".") != 2:
        return {}
    try:
        part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (ValueError, TypeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def has_auth_cookie(cookies) -> bool:
    return any((cookies or {}).get(name) for name in AUTH_COOKIE_NAMES)


def refresh_credential(cookies) -> str | None:
    cookies = cookies or {}
    if cookies.get("refresh"):
        return cookies["refresh"]
    token = cookies.get("token")
    claims = jwt_claims(token)
    if claims.get("sid") and claims.get("type") != "access":
        return token
    return None


def account_subject(cookies) -> str | None:
    for name in AUTH_COOKIE_NAMES:
        subject = jwt_claims((cookies or {}).get(name)).get("sub")
        if subject:
            return subject
    return None


def is_newer_token(candidate, current) -> bool:
    new_iat = jwt_claims(candidate).get("iat")
    old_iat = jwt_claims(current).get("iat")
    if not isinstance(new_iat, (int, float)) or not isinstance(old_iat, (int, float)):
        return True
    return new_iat >= old_iat


def is_unauthenticated(operation, response, body) -> bool:
    if getattr(response, "status_code", None) == 401:
        return True
    if not isinstance(body, dict):
        return False
    errors = body.get("errors") or []
    if any(isinstance(error, dict) and (error.get("extensions") or {}).get("code") == "UNAUTHENTICATED"
           for error in errors):
        return True
    data = body.get("data")
    return operation == "viewer" and not errors and isinstance(data, dict) and data.get("viewer", 0) is None


def server_expiry(response, clock) -> float | None:
    headers = getattr(response, "headers", None) or {}
    try:
        expires_at = float(headers.get(AUTH_ACCESS_EXPIRES_HEADER))
    except (TypeError, ValueError):
        return None
    try:
        skew = clock() - parsedate_to_datetime(headers.get("date")).timestamp()
    except (TypeError, ValueError, AttributeError):
        skew = 0.0
    return expires_at + skew


class SessionKeeper:
    def __init__(self, conn, clock=time.time, sleep=time.sleep):
        self.conn = conn
        self.clock = clock
        self.sleep = sleep
        self.on_session_ended = None
        self.on_refreshed = None
        self._lock = threading.Lock()
        self.generation = 0
        self.reset()

    def reset(self):
        self.access_expires_at = jwt_claims(self.conn.cookies.get("access")).get("exp")
        self.blocked_until = 0.0
        self.retry_at = 0.0
        self.refreshed_at = 0.0
        self.last_status = None

    @property
    def enabled(self) -> bool:
        return refresh_credential(self.conn.cookies) is not None and self.clock() >= self.blocked_until

    def access_seconds_left(self) -> float | None:
        if self.access_expires_at is None:
            return None
        return self.access_expires_at - self.clock()

    def ensure_fresh(self) -> bool:
        if not self.enabled:
            return False
        left = self.access_seconds_left()
        if left is None or left > AUTH_REFRESH_AHEAD:
            return False
        return self.refresh(self.generation) == REFRESHED

    def recover(self, seen_generation) -> bool:
        return self.refresh(seen_generation) == REFRESHED

    def refresh(self, seen_generation=None) -> str:
        with self._lock:
            status = self._refresh_locked(seen_generation)
            self.last_status = status
        callback = {REFRESHED: self.on_refreshed, SESSION_ENDED: self.on_session_ended}.get(status)
        if callback is not None:
            try:
                callback()
            except Exception as error:
                self.conn.logger.debug("Колбэк сессии упал: %s", error)
        return status

    def _refresh_locked(self, seen_generation):
        if seen_generation is not None and seen_generation != self.generation:
            return REFRESHED
        credential = refresh_credential(self.conn.cookies)
        now = self.clock()
        if not credential or now < self.blocked_until:
            return NOT_APPLICABLE
        if now < self.retry_at or now - self.refreshed_at < AUTH_REFRESH_MIN_INTERVAL:
            return FAILED
        try:
            response = self.conn._post_refresh(credential)
            if response.status_code == 401 and not self._skip(response):
                self.sleep(1)
                response = self.conn._post_refresh(credential)
        except Exception as error:
            self.conn.logger.warning("Продление сессии Playerok не удалось: %s", type(error).__name__)
            self.retry_at = self.clock() + AUTH_REFRESH_COOLDOWN
            return FAILED
        if response.status_code == 204:
            self.conn._absorb_refresh(response, credential)
            self.generation += 1
            self.refreshed_at = self.clock()
            self.blocked_until = 0.0
            self.access_expires_at = (server_expiry(response, self.clock)
                                      or jwt_claims(self.conn.cookies.get("access")).get("exp"))
            self.conn.logger.info("Сессия Playerok продлена")
            return REFRESHED
        if response.status_code != 401:
            self.conn.logger.warning("Продление сессии Playerok: код %s", response.status_code)
            self.retry_at = self.clock() + AUTH_REFRESH_COOLDOWN
            return FAILED
        if self._skip(response):
            self.blocked_until = float("inf")
            return NO_REFRESH_SESSION
        self.blocked_until = self.clock() + AUTH_SESSION_ENDED_PAUSE
        self.conn.logger.error("Playerok завершил сессию: продление отклонено")
        return SESSION_ENDED

    @staticmethod
    def _skip(response) -> bool:
        headers = getattr(response, "headers", None) or {}
        return (headers.get(AUTH_REFRESH_SKIP_HEADER) or "").lower() == "skip"
