"""Tiny JSON-over-HTTP helper (stdlib only) with retries and an optional file cache."""
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path



def get_json(url: str, *, retries: int = 3, timeout: float = 20.0,
             cache: Path | None = None, cache_ttl: float = 0):
    if cache and cache.exists() and time.time() - cache.stat().st_mtime < cache_ttl:
        return json.loads(cache.read_text())
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            # Python's default User-Agent: ESPN's CDN refuses some custom ones.
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if cache:
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_suffix(".tmp")
                tmp.write_text(json.dumps(data))
                os.replace(tmp, cache)
            return data
        except Exception as err:  # network errors, bad JSON, HTTP errors
            last_err = err
            time.sleep(2 ** attempt)
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last_err}")


def get_text(url: str, *, retries: int = 3, timeout: float = 20.0) -> str:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as err:
            last_err = err
            time.sleep(2 ** attempt)
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last_err}")
