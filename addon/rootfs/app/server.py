#!/usr/bin/env python
from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
from html import escape
from http.cookiejar import CookieJar
import logging
from os import environ, path
from time import perf_counter
from urllib.parse import SplitResult, unquote, urljoin, urlsplit, urlunsplit
from urllib.request import Request

import cv2
import flask
from flask import Response, jsonify, request
import numpy as np
import urllib3
from urllib3.exceptions import HTTPError

from auth import DEFAULT_ML_API_TOKEN, ML_API_TOKEN, token_required
from lib.detection_model import detect, load_net

THRESH = float(environ.get("ML_DETECTION_BOX_THRESHOLD", "0.08"))
REQUEST_TIMEOUT = urllib3.Timeout(
    connect=float(environ.get("ML_IMAGE_CONNECT_TIMEOUT", "2")),
    read=float(environ.get("ML_IMAGE_READ_TIMEOUT", "10")),
)
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_RECENT_REQUESTS = int(environ.get("ML_RECENT_REQUESTS", "100"))


class ImageFetchError(Exception):
    """The picture could not be downloaded. The message never contains the URL."""


app = flask.Flask(__name__)
app.config["DEBUG"] = environ.get("DEBUG") == "True"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
app.logger.setLevel(logging.INFO)

if not ML_API_TOKEN:
    app.logger.warning(
        "ML_API_TOKEN is not set: anyone who can reach this port can use the server."
    )
elif ML_API_TOKEN == DEFAULT_ML_API_TOKEN:
    app.logger.warning(
        "ML_API_TOKEN is still the published default. Set a private token here and "
        "in the Home Assistant integration."
    )

STARTED_AT = datetime.now(timezone.utc)
RECENT_REQUESTS: deque[dict] = deque(maxlen=MAX_RECENT_REQUESTS)

model_dir = path.join(path.dirname(path.realpath(__file__)), "model")
net_main = load_net(path.join(model_dir, "model.cfg"), path.join(model_dir, "model.meta"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact_url(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        return None
    return urlunsplit((parsed.scheme, _host(raw_url), parsed.path, "", ""))


def _host(raw_url: str | None) -> str:
    """Return host and port without the user name and password."""
    try:
        return urlsplit(raw_url or "").netloc.rpartition("@")[2]
    except ValueError:
        return ""


def _record_request(entry: dict) -> None:
    stored_entry = dict(entry)
    if "image_url" in stored_entry:
        stored_entry["image_url"] = _redact_url(stored_entry.get("image_url"))
    RECENT_REQUESTS.appendleft({"time": _now_iso(), **stored_entry})
    app.logger.info(
        "prediction status=%s detections=%s duration_ms=%s image_host=%s error=%s",
        entry.get("status"),
        entry.get("detections", 0),
        entry.get("duration_ms"),
        _host(entry.get("image_url")),
        entry.get("error"),
    )


def _origin(url: SplitResult) -> tuple:
    """Return scheme, host and port."""
    return url.scheme, url.hostname, url.port or {"http": 80, "https": 443}[url.scheme]


def _parse_image_url(image_url: str) -> SplitResult:
    """Split a camera URL and reject what cannot be fetched."""
    try:
        url = urlsplit(image_url)
        if url.scheme in ("http", "https") and url.hostname and url.port != 0:
            return url
    except ValueError:
        pass
    raise ImageFetchError("invalid_url")


def _download(image_url: str) -> bytes:
    """Read a limited, never unpacked body so a camera cannot exhaust the memory.

    This uses urllib3 directly: requests reads the whole body of a redirect even
    when it does not follow it.
    """
    url = _parse_image_url(image_url)
    login = None
    if url.username is not None:
        login = f"{unquote(url.username)}:{unquote(url.password or '')}"
    login_origin = _origin(url)
    # One jar per origin: a shared one could hand a session to another host.
    cookies: defaultdict[tuple, CookieJar] = defaultdict(CookieJar)

    with urllib3.PoolManager() as http:
        for _ in range(MAX_REDIRECTS + 1):
            headers = {"Accept-Encoding": "identity"}
            if login is not None and _origin(url) == login_origin:
                headers.update(urllib3.make_headers(basic_auth=login))
            address = urlunsplit((url.scheme, _host(url.geturl()), url.path, url.query, ""))
            cookie_request = Request(address)
            cookies[_origin(url)].add_cookie_header(cookie_request)
            if cookie_request.has_header("Cookie"):
                headers["Cookie"] = cookie_request.get_header("Cookie")
            try:
                response = http.request(
                    "GET",
                    address,
                    headers=headers,
                    preload_content=False,
                    decode_content=False,
                    redirect=False,
                    retries=False,
                    timeout=REQUEST_TIMEOUT,
                )
                try:
                    cookies[_origin(url)].extract_cookies(response, cookie_request)
                    if redirect := response.get_redirect_location():
                        url = _parse_image_url(urljoin(address, redirect))
                        continue
                    if response.status >= 400:
                        raise ImageFetchError(f"HTTP {response.status}")
                    encoding = response.headers.get("Content-Encoding", "identity")
                    if encoding.lower() != "identity":
                        # Rejected before read(), which sets up decoders in any case.
                        raise ImageFetchError("unsupported_content_encoding")
                    body = response.read(MAX_IMAGE_BYTES + 1, decode_content=False)
                finally:
                    response.close()
            except HTTPError as err:
                raise ImageFetchError(type(err).__name__) from err
            if len(body) > MAX_IMAGE_BYTES:
                raise ValueError("image_too_large")
            return body
    raise ImageFetchError("too_many_redirects")


def _fetch_image(image_url: str) -> np.ndarray:
    img_array = np.frombuffer(_download(image_url), dtype=np.uint8)
    image = cv2.imdecode(img_array, -1)
    if image is None:
        raise ValueError("image_decode_failed")
    return image


def _status_payload() -> dict:
    return {
        "ok": net_main is not None,
        "started_at": STARTED_AT.isoformat(),
        "model": {
            "classes": ["failure"],
            "box_threshold": THRESH,
            "backend": type(net_main).__name__ if net_main is not None else None,
            "use_gpu": environ.get("ML_USE_GPU", "false"),
            "model_backend_preference": environ.get("ML_MODEL_BACKEND", "onnx"),
        },
        "requests": {
            "recent_count": len(RECENT_REQUESTS),
            "max_recent": MAX_RECENT_REQUESTS,
        },
    }


@app.route("/", methods=["GET"])
def dashboard():
    """Render a small operational status page."""
    status = _status_payload()
    rows = "\n".join(
        "<tr>"
        f"<td>{entry['time']}</td>"
        f"<td>{entry.get('status', '')}</td>"
        f"<td>{entry.get('detections', 0)}</td>"
        f"<td>{entry.get('duration_ms', '')}</td>"
        f"<td>{escape(entry.get('error') or '')}</td>"
        f"<td>{escape(_host(entry.get('image_url')))}</td>"
        "</tr>"
        for entry in list(RECENT_REQUESTS)[:20]
    )
    body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Elegoo Spaghetti Detection ML Server</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 24px; color: #1f2933; }}
    code {{ background: #eef2f7; padding: 2px 5px; border-radius: 4px; }}
    table {{ border-collapse: collapse; width: 100%; margin-top: 16px; }}
    th, td {{ border-bottom: 1px solid #d9e2ec; padding: 8px; text-align: left; font-size: 14px; }}
    .ok {{ color: #137333; font-weight: 700; }}
    .bad {{ color: #b3261e; font-weight: 700; }}
  </style>
</head>
<body>
  <h1>Elegoo Spaghetti Detection ML Server</h1>
  <p>Status: <span class="{'ok' if status['ok'] else 'bad'}">{'ok' if status['ok'] else 'error'}</span></p>
  <p>Backend: <code>{status['model']['backend']}</code> | GPU opt-in: <code>{status['model']['use_gpu']}</code> | Box threshold: <code>{status['model']['box_threshold']}</code></p>
  <p>Health: <code>/hc/</code> | JSON status: <code>/api/status</code> | Token-protected logs: <code>/api/logs?token=&lt;token&gt;</code></p>
  <h2>Recent Requests</h2>
  <table>
    <thead><tr><th>Time</th><th>Status</th><th>Detections</th><th>ms</th><th>Error</th><th>Image host</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
</body>
</html>"""
    return Response(body, mimetype="text/html")


@app.route("/api/status", methods=["GET"])
def api_status():
    """Return JSON server status."""
    return jsonify(_status_payload())


@app.route("/api/logs", methods=["GET"])
@token_required
def api_logs():
    """Return recent request logs."""
    return jsonify({"requests": list(RECENT_REQUESTS)})


@app.route("/debug/image", methods=["GET"])
@token_required
def debug_image():
    """Check whether the server can fetch and decode an image URL."""
    image_url = request.args.get("img")
    if not image_url:
        return jsonify({"ok": False, "error": "missing_image_url"}), 400
    started = perf_counter()
    try:
        image = _fetch_image(image_url)
        return jsonify(
            {
                "ok": True,
                "duration_ms": round((perf_counter() - started) * 1000),
                "shape": list(image.shape),
                "image_url": _redact_url(image_url),
            }
        )
    except ImageFetchError as err:
        return jsonify({"ok": False, "error": "image_fetch_failed", "message": str(err)}), 502
    except ValueError as err:
        return jsonify({"ok": False, "error": str(err)}), 422


@app.route("/p/", methods=["GET"])
@token_required
def get_p():
    """Run prediction for the image URL in the img query parameter."""
    image_url = request.args.get("img")
    if not image_url:
        _record_request({"status": 400, "error": "missing_image_url", "detections": 0})
        return jsonify(
            {
                "detections": [],
                "error": "missing_image_url",
                "message": "Missing img query parameter.",
            }
        ), 400

    started = perf_counter()
    try:
        image = _fetch_image(image_url)
        detections = detect(net_main, image, thresh=THRESH)
        duration_ms = round((perf_counter() - started) * 1000)
        _record_request(
            {
                "status": 200,
                "detections": len(detections),
                "duration_ms": duration_ms,
                "image_url": image_url,
            }
        )
        return jsonify({"detections": detections, "duration_ms": duration_ms})
    except ImageFetchError as err:
        duration_ms = round((perf_counter() - started) * 1000)
        _record_request(
            {
                "status": 502,
                "error": "image_fetch_failed",
                "message": str(err),
                "duration_ms": duration_ms,
                "image_url": image_url,
                "detections": 0,
            }
        )
        return jsonify(
            {
                "detections": [],
                "error": "image_fetch_failed",
                "message": str(err),
            }
        ), 502
    except ValueError as err:
        duration_ms = round((perf_counter() - started) * 1000)
        _record_request(
            {
                "status": 422,
                "error": str(err),
                "duration_ms": duration_ms,
                "image_url": image_url,
                "detections": 0,
            }
        )
        return jsonify(
            {
                "detections": [],
                "error": str(err),
                "message": "The image URL did not return a decodable image.",
            }
        ), 422
    except Exception as err:
        duration_ms = round((perf_counter() - started) * 1000)
        app.logger.exception("Unable to process image")
        _record_request(
            {
                "status": 500,
                "error": "prediction_failed",
                "message": str(err),
                "duration_ms": duration_ms,
                "image_url": image_url,
                "detections": 0,
            }
        )
        return jsonify(
            {
                "detections": [],
                "error": "prediction_failed",
                "message": str(err),
            }
        ), 500


@app.route("/hc/", methods=["GET"])
def health_check():
    """Health check for Home Assistant and Docker."""
    if net_main is not None:
        return "ok", 200
    return "error", 503


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=3333, threaded=False)
