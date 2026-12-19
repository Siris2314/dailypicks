"""One certificate bundle for every HTTP client the app uses: the standard public authorities (certifi)
plus whatever the operating system trusts.

Why: security software that inspects HTTPS (antivirus web shields, company proxies)
re-signs websites' certificates with its own root, which it adds to the operating system's store. Libraries
that ship their own certificate list (requests, curl_cffi used by yfinance) then reject every site.
Adding the OS store keeps certificate checking on while trusting what the computer itself trusts.
"""
from __future__ import annotations

import functools
import logging
import os
import ssl
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def ca_bundle() -> str:
    import certifi

    parts = [Path(certifi.where()).read_text(encoding="ascii", errors="ignore")]
    try:
        ctx = ssl.create_default_context()  # loads the OS store (on Windows: the system certificate store)
        extra = [ssl.DER_cert_to_PEM_cert(der) for der in ctx.get_ca_certs(binary_form=True)]
        parts += extra
        log.debug("CA bundle: certifi + %d certificates from the OS store", len(extra))
    except Exception as exc:  # never make things worse than certifi alone
        log.warning("couldn't read the OS certificate store (%s); using certifi only", exc)
    path = Path(tempfile.gettempdir()) / f"etf-research-ca-{os.getpid()}.pem"
    path.write_text("\n".join(parts), encoding="ascii")
    return str(path)


@functools.lru_cache(maxsize=1)
def yf_session():
    """A curl_cffi session for yfinance that verifies against ca_bundle()."""
    from curl_cffi import requests as curl_requests

    return curl_requests.Session(impersonate="chrome", verify=ca_bundle())
