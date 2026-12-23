"""Hand the ML server the same picture that goes into the timelapse."""

from __future__ import annotations

from collections import deque
from datetime import timedelta
import secrets

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant

from .const import DOMAIN, FRAME_URL, RUNTIME_DATA

# Long enough to open the notification of an alert.
LINK_LIFETIME = timedelta(hours=1)
# One for the detected event and one for the critical event.
KEPT_PICTURES = 2


def picture_type(picture: bytes) -> str | None:
    """Return the content type of a picture that is safe to serve.

    The camera is not trusted here: its answer is served from the address of Home
    Assistant, where a web page could act as the user.
    """
    if picture.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if picture.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


class PictureStore:
    """The latest picture of a detector and those of its last alerts."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self._path = f"{FRAME_URL}/{entry_id}"
        self._latest: tuple[str, bytes] | None = None
        self._kept: deque[tuple[str, bytes]] = deque(maxlen=KEPT_PICTURES)

    def add(self, picture: bytes) -> str:
        """Store the latest picture and return a signed path to only this one."""
        key = secrets.token_urlsafe(16)
        self._latest = (key, picture)
        return async_sign_path(
            self.hass, f"{self._path}/{key}", LINK_LIFETIME, use_content_user=True
        )

    def is_link(self, url: str) -> bool:
        """Return whether a URL opens a picture of this store."""
        return f"{self._path}/" in url

    def keep_latest(self) -> None:
        """Keep the latest picture for the notification of an alert."""
        if self._latest is not None and self._latest not in self._kept:
            self._kept.append(self._latest)

    def get(self, key: str) -> bytes | None:
        """Return the picture with this key."""
        for stored_key, picture in (*self._kept, *filter(None, [self._latest])):
            if secrets.compare_digest(stored_key.encode(), key.encode()):
                return picture
        return None


class FrameView(HomeAssistantView):
    """Serve pictures of a detector through signed links."""

    url = FRAME_URL + "/{entry_id}/{key}"
    name = f"api:{DOMAIN}:frame"

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, entry_id: str, key: str) -> web.Response:
        """Return the picture."""
        runtime = self.hass.data[DOMAIN][RUNTIME_DATA].get(entry_id)
        picture = runtime.pictures.get(key) if runtime is not None else None
        content_type = picture_type(picture) if picture is not None else None
        if content_type is None:
            raise web.HTTPNotFound
        return web.Response(
            body=picture,
            content_type=content_type,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "X-Content-Type-Options": "nosniff",
            },
        )
