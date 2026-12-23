"""Load the ML server app without the real model."""

import importlib
from pathlib import Path
import sys
import types

import pytest

APP_DIR = Path(__file__).parents[2] / "addon" / "rootfs" / "app"


@pytest.fixture
def load_server(monkeypatch):
    """Import server.py with a chosen token and a fake detector."""

    def _load(token="a-private-token"):
        monkeypatch.syspath_prepend(str(APP_DIR))
        if token is None:
            monkeypatch.delenv("ML_API_TOKEN", raising=False)
        else:
            monkeypatch.setenv("ML_API_TOKEN", token)
        fake = types.ModuleType("lib.detection_model")
        fake.load_net = lambda *args, **kwargs: object()
        fake.detect = lambda *args, **kwargs: [("failure", 0.5, (1, 2, 3, 4))]
        monkeypatch.setitem(sys.modules, "lib.detection_model", fake)
        for name in ("auth", "server"):
            monkeypatch.delitem(sys.modules, name, raising=False)
        server = importlib.import_module("server")
        monkeypatch.setitem(sys.modules, "server", server)
        return server

    return _load
