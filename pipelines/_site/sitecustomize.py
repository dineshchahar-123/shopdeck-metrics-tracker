"""Run-scoped Metabase result cache -- each card / native query runs at most ONCE per workflow run.

Why (owner, 2026-12-14): the nightly runs ~28 pipelines as separate processes and each one
fetches its cards itself, so the same card ran up to 8 times a night (card 7753 in 8 pipelines,
card 10992 -- a 22 GiB changeslogs scan -- in 5). BigQuery quota is spent per run, not per
distinct question, so the duplicates were pure waste.

How: Python imports `sitecustomize` at start-up from any directory on PYTHONPATH. The workflows
put pipelines/_site on PYTHONPATH and set MB_CACHE_DIR to a directory inside the runner's temp
space, so every pipeline in the job shares one cache with no change to the pipelines themselves:
urllib.request.urlopen is wrapped, and a POST to /api/card/<id>/query[/fmt] or /api/dataset[/fmt]
is answered from MB_CACHE_DIR when the same request (path + body) already succeeded in this run.

Safety:
  * Off unless MB_CACHE_DIR is set (local runs behave exactly as before).
  * Only successful results are cached (HTTP 200 and a body of the shape a success has); an error
    or a quota refusal always goes back to Metabase on the next call.
  * The directory lives in the runner's temp space and dies with the runner. It is deliberately
    NOT persisted with actions/cache: this repo is public, and fork pull requests can restore the
    base branch's cache, so raw card results must never be stored there.
"""
import hashlib
import io
import json
import os
import re
import time
import urllib.request

_DIR = os.environ.get("MB_CACHE_DIR")
_TTL = float(os.environ.get("MB_CACHE_TTL_H", "6")) * 3600
_PAT = re.compile(r"/api/(card/\d+/query|dataset)(/(json|csv|xlsx))?/?$")


class _Resp(io.BytesIO):
    """Just enough of http.client.HTTPResponse for the pipelines' `with urlopen(..) as r`."""

    def __init__(self, data, status=200, headers=None, url=""):
        super().__init__(data)
        self.status = self.code = status
        self.headers = self.msg = headers or {}
        self.url = url

    def getcode(self):
        return self.status

    def info(self):
        return self.headers

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _ok(path, data):
    """Does this body look like a SUCCESS for that endpoint? Errors come back as JSON objects."""
    fmt = path.rstrip("/").rsplit("/", 1)[-1]
    if fmt == "csv":
        return bool(data) and not data.lstrip().startswith(b"{")
    if fmt == "xlsx":
        return data[:2] == b"PK"
    try:
        v = json.loads(data.decode("utf-8"))
    except Exception:                                            # noqa: BLE001
        return False
    if fmt == "json":
        return isinstance(v, list)
    return isinstance(v, dict) and v.get("status") == "completed" and not v.get("error")


if _DIR:
    os.makedirs(_DIR, exist_ok=True)
    _real = urllib.request.urlopen

    def urlopen(req, *a, **k):
        url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
        method = req.get_method() if isinstance(req, urllib.request.Request) else "GET"
        path = re.sub(r"^https?://[^/]+", "", url).split("?", 1)[0]
        if method != "POST" or not _PAT.search(path):
            return _real(req, *a, **k)
        body = (req.data or b"") if isinstance(req, urllib.request.Request) else b""
        if body.strip() in (b"", b"{}", b"null"):
            body = b"{}"
        key = hashlib.sha1(path.encode() + b"\0" + body).hexdigest()
        f = os.path.join(_DIR, key)
        if os.path.exists(f) and time.time() - os.path.getmtime(f) < _TTL:
            with open(f, "rb") as fh:
                data = fh.read()
            print(f"[mbcache] hit {path}", flush=True)
            return _Resp(data, url=url)
        resp = _real(req, *a, **k)
        data = resp.read()
        status = getattr(resp, "status", 200)
        headers = getattr(resp, "headers", {})
        try:
            resp.close()
        except Exception:                                        # noqa: BLE001
            pass
        if status == 200 and _ok(path, data):
            tmp = f + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, f)
        return _Resp(data, status, headers, url)

    urllib.request.urlopen = urlopen
