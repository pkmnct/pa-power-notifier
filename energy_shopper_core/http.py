"""HTTP helpers shared by the market and utility clients."""

from __future__ import annotations

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def retrying_session() -> requests.Session:
    """
    A session that retries what is safe to retry: connection failures (before anything is
    sent, so a login POST included) and 502/503/504 on GETs, with a short backoff. One portal
    or market-site hiccup would otherwise fail a whole poll, and the next one is hours away.
    """
    retry = Retry(
        total=3,
        connect=3,
        read=2,
        backoff_factor=1.5,
        status_forcelist=(502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),
        raise_on_status=False,
    )
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session
