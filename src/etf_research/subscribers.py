"""Newsletter sign-ups, kept in Cloudflare KV by the public sign-up page (deploy/signup-worker/worker.js).

Keys (the email address is lowercased):
  pending:<email>  signed up on the page, not confirmed yet (expires after 3 days)
  sub:<email>      confirmed, or added by the owner (mailing_list.json); metadata has the unsubscribe token
  unsub:<email>    opted out: never emailed again until they sign up again

Metadata on pending/sub keys: {"t": token, "m": wants morning, "e": wants evening, "at": time, ...}.
Everything here is optional: without the Cloudflare settings the mailing list works as before.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

API = "https://api.cloudflare.com/client/v4"
ENV_TOKEN, ENV_ACCOUNT = "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"
ENV_NAMESPACE, ENV_SIGNUP = "DAILYPICKS_KV_NAMESPACE", "DAILYPICKS_SIGNUP_URL"
MAX_CONFIRMATIONS_PER_RUN = 25


class KVError(RuntimeError):
    pass


@dataclass
class Recipient:
    email: str
    unsubscribe_url: str | None = None


@dataclass
class KV:
    """The small part of Cloudflare's KV REST API this needs."""
    token: str
    account: str
    namespace: str
    timeout: float = 30

    def _url(self, path: str, query: dict[str, Any] | None = None) -> str:
        q = {k: v for k, v in (query or {}).items() if v not in (None, "")}
        return (f"{API}/accounts/{self.account}/storage/kv/namespaces/{self.namespace}/{path}"
                + (f"?{urllib.parse.urlencode(q)}" if q else ""))

    def _call(self, method: str, url: str, data: bytes | None = None, ctype: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"}
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=ssl.create_default_context()) as r:
                body = r.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 404 and method == "DELETE":
                return {"success": True}
            raise KVError(f"Cloudflare KV answered {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise KVError(f"couldn't reach Cloudflare KV: {exc}") from exc
        out = json.loads(body or b"{}")
        if not out.get("success", True):
            raise KVError(f"Cloudflare KV error: {out.get('errors')}")
        return out

    def list(self, prefix: str) -> list[dict[str, Any]]:
        keys, cursor = [], None
        while True:
            out = self._call("GET", self._url("keys", {"prefix": prefix, "limit": 1000, "cursor": cursor}))
            keys += out.get("result") or []
            cursor = (out.get("result_info") or {}).get("cursor")
            if not cursor:
                return keys

    def put(self, key: str, metadata: dict[str, Any] | None = None, value: str = "1",
            expiration: int | None = None) -> None:
        boundary = "dp" + secrets.token_hex(12)
        parts = [("value", value)] + ([("metadata", json.dumps(metadata))] if metadata is not None else [])
        body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{n}"\r\n\r\n{v}\r\n' for n, v in parts)
        body += f"--{boundary}--\r\n"
        url = self._url(f"values/{urllib.parse.quote(key, safe='')}", {"expiration": expiration})
        self._call("PUT", url, body.encode(), f"multipart/form-data; boundary={boundary}")

    def delete(self, key: str) -> None:
        self._call("DELETE", self._url(f"values/{urllib.parse.quote(key, safe='')}"))


def kv_from_env() -> KV | None:
    token, account, ns = (os.environ.get(k, "").strip() for k in (ENV_TOKEN, ENV_ACCOUNT, ENV_NAMESPACE))
    return KV(token, account, ns) if token and account and ns else None


def signup_url(cfg=None) -> str | None:
    url = os.environ.get(ENV_SIGNUP, "").strip() or (getattr(getattr(cfg, "mail", None), "signup_url", "") or "")
    url = url.rstrip("/")
    return url if url.startswith("https://") else None


def action_link(base_url: str | None, action: str, email: str, token: str) -> str | None:
    """A link to the sign-up page's confirm or unsubscribe page for one person."""
    if not base_url:
        return None
    return f"{base_url}/{action}?" + urllib.parse.urlencode({"e": email, "t": token})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Subscribers:
    """Who gets an edition: the owner's list plus confirmed sign-ups, minus anyone who unsubscribed."""

    def __init__(self, kv: KV, base_url: str | None):
        self.kv = kv
        self.base_url = base_url
        self.subs = {k["name"].split(":", 1)[1]: (k.get("metadata") or {}) for k in kv.list("sub:")}
        self.unsub = {k["name"].split(":", 1)[1] for k in kv.list("unsub:")}

    def link(self, action: str, email: str, token: str) -> str | None:
        return action_link(self.base_url, action, email, token)

    def recipients(self, edition: str, owner: list[dict[str, Any]]) -> list[Recipient]:
        key = "m" if edition == "morning" else "e"
        wanted: dict[str, bool] = {}
        for r in owner:   # the owner's list (mailing_list.json): their choices for each person win
            wanted[r["email"].lower()] = bool(r.get(edition))
        for email, meta in self.subs.items():
            if email not in wanted:
                wanted[email] = bool(meta.get(key, True))
        out = []
        for email, wants in sorted(wanted.items()):
            if not wants or email in self.unsub:
                continue
            meta = self.subs.get(email)
            if not meta or not meta.get("t"):   # someone the owner added: give them an unsubscribe token
                meta = {"t": secrets.token_urlsafe(18), "m": True, "e": True, "at": _now(), "src": "owner"}
                try:
                    self.kv.put(f"sub:{email}", meta)
                    self.subs[email] = meta
                except KVError as exc:
                    log.warning("couldn't save an unsubscribe token for a recipient: %s", exc)
                    meta = {}
            out.append(Recipient(email, self.link("unsubscribe", email, meta["t"]) if meta.get("t") else None))
        return out


def pending_confirmations(kv: KV) -> list[tuple[str, dict[str, Any], int | None]]:
    """Sign-ups whose confirmation email hasn't gone out yet: (email, metadata, expiration)."""
    out = []
    for k in kv.list("pending:"):
        meta = k.get("metadata") or {}
        if not meta.get("sent") and meta.get("t"):
            out.append((k["name"].split(":", 1)[1], meta, k.get("expiration")))
    return out[:MAX_CONFIRMATIONS_PER_RUN]


def mark_confirmation_sent(kv: KV, email: str, meta: dict[str, Any], expiration: int | None) -> None:
    kv.put(f"pending:{email}", {**meta, "sent": True, "sent_at": _now()},
           expiration=expiration if expiration and expiration > time.time() + 60 else None)
