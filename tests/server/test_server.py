"""Behaviour of the ML server HTTP layer."""

import logging

AUTH = {"Authorization": "Bearer a-private-token"}


def test_prediction_requires_the_token(load_server):
    client = load_server().app.test_client()
    assert client.get("/p/?img=http://cam/x.jpg").status_code == 401
    assert client.get("/p/?img=http://cam/x.jpg&token=wrong").status_code == 401


def test_status_page_escapes_requested_image_urls(load_server):
    client = load_server().app.test_client()
    response = client.get(
        "/p/", query_string={"img": "http://<script>alert(1)</script>"}, headers=AUTH
    )
    assert response.status_code == 502

    page = client.get("/").get_data(as_text=True)
    assert "<script>" not in page
    assert "&lt;script&gt;" in page


def test_default_token_is_reported_in_the_log(load_server, caplog):
    with caplog.at_level(logging.WARNING):
        load_server(token="obico_api_secret")
    assert "ML_API_TOKEN" in caplog.text


def test_missing_token_is_reported_in_the_log(load_server, caplog):
    with caplog.at_level(logging.WARNING):
        load_server(token=None)
    assert "ML_API_TOKEN" in caplog.text


def test_private_token_is_not_reported(load_server, caplog):
    with caplog.at_level(logging.WARNING):
        load_server()
    assert "ML_API_TOKEN" not in caplog.text
