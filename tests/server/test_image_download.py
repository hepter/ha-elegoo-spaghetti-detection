"""Fetching pictures from cameras that may be broken or hostile."""

import base64
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import cv2
import numpy as np
import pytest

AUTH = {"Authorization": "Bearer a-private-token"}
PICTURE = cv2.imencode(".jpg", np.zeros((8, 8, 3), np.uint8))[1].tobytes()


class Camera(BaseHTTPRequestHandler):
    """A camera with a few bad habits."""

    sent = 0

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/moved":
            self._reply(302, b"", Location="/snapshot.jpg")
        elif path == "/moved-private":
            host = self.headers["Host"]
            self._reply(302, b"", Location=f"http://{host}/private")
        elif path == "/moved-away":
            port = self.server.server_port
            self._reply(302, b"", Location=f"http://localhost:{port}/private")
        elif path == "/moved-session":
            self._reply(302, b"", **{"Location": "/session", "Set-Cookie": "sid=1; Path=/"})
        elif path == "/moved-session-away":
            port = self.server.server_port
            target = f"http://localhost:{port}/session"
            self._reply(302, b"", **{"Location": target, "Set-Cookie": "sid=1; Path=/"})
        elif path == "/session":
            self._reply(200 if self.headers.get("Cookie") == "sid=1" else 403, PICTURE)
        elif path == "/moved-endless":
            self._stream(302, Location="/snapshot.jpg")
        elif path == "/private":
            login = base64.b64encode(b"us er:p@ss").decode()
            allowed = self.headers.get("Authorization") == f"Basic {login}"
            self._reply(200 if allowed else 401, PICTURE)
        elif path == "/loop":
            self._reply(302, b"", Location="/loop")
        elif path == "/snapshot.jpg":
            self._reply(200, PICTURE)
        elif path == "/zipped":
            self._reply(200, gzip.compress(PICTURE), **{"Content-Encoding": "gzip"})
        elif path == "/endless":
            self._stream(200)
        else:
            self._reply(404, b"")

    def _stream(self, status, **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            while type(self).sent < 200_000_000:
                self.wfile.write(bytes(1_000_000))
                type(self).sent += 1_000_000
        except OSError:
            pass

    def _reply(self, status, body, **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def camera():
    Camera.sent = 0
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Camera)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def client(load_server):
    return load_server().app.test_client()


def _predict(client, url):
    return client.get("/p/", query_string={"img": url}, headers=AUTH)


def test_picture_is_fetched_also_after_a_redirect(client, camera):
    assert _predict(client, f"http://{camera}/snapshot.jpg").status_code == 200
    assert _predict(client, f"http://{camera}/moved").status_code == 200
    assert _predict(client, f"http://{camera}/moved-session").status_code == 200


def test_endless_redirects_are_a_fetch_error(client, camera):
    response = _predict(client, f"http://{camera}/loop")
    assert (response.status_code, response.json["error"]) == (502, "image_fetch_failed")


def test_endless_response_is_cut_off(client, camera):
    response = _predict(client, f"http://{camera}/endless")
    assert (response.status_code, response.json["error"]) == (422, "image_too_large")
    assert Camera.sent < 40_000_000


def test_body_of_a_redirect_is_not_read(client, camera):
    assert _predict(client, f"http://{camera}/moved-endless").status_code == 200
    assert Camera.sent < 40_000_000


def test_login_in_the_url_is_used_only_for_the_same_camera(client, camera):
    login = "us%20er:p%40ss@"
    assert _predict(client, f"http://{login}{camera}/private").status_code == 200
    assert _predict(client, f"http://{login}{camera}/moved-private").status_code == 200
    away = _predict(client, f"http://{login}{camera}/moved-away")
    assert away.json["message"] == "HTTP 401"


def test_session_cookie_is_not_sent_to_another_host(client, camera):
    response = _predict(client, f"http://{camera}/moved-session-away")
    assert response.json["message"] == "HTTP 403"


@pytest.mark.parametrize("url", ["camera.jpg", "ftp://cam/x", "http://[bad/x", "http://cam:port/x"])
def test_unusable_urls_are_a_fetch_error(client, url):
    response = _predict(client, url)
    assert (response.status_code, response.json["message"]) == (502, "invalid_url")


def test_compressed_response_is_never_unpacked(client, camera):
    response = _predict(client, f"http://{camera}/zipped")
    assert response.status_code == 502
    assert response.json["message"] == "unsupported_content_encoding"


@pytest.mark.parametrize("host", ["{camera}", "127.0.0.1:9"])
def test_camera_secrets_stay_out_of_answers_logs_and_pages(client, camera, caplog, host):
    url = f"http://user:hunter2@{host.format(camera=camera)}/secret-path?token=abc123"
    response = _predict(client, url)
    assert response.status_code == 502
    outputs = (
        response.get_data(as_text=True)
        + client.get("/api/logs", headers=AUTH).get_data(as_text=True)
        + client.get("/").get_data(as_text=True)
        + client.get("/debug/image", query_string={"img": url}, headers=AUTH).get_data(as_text=True)
        + caplog.text
    )
    assert "hunter2" not in outputs
    assert "abc123" not in outputs
    assert "secret-path" not in client.get("/").get_data(as_text=True)


def test_http_errors_name_the_status(client, camera):
    assert _predict(client, f"http://{camera}/missing").json["message"] == "HTTP 404"
