"""Timelapse videos made from the snapshots that are checked anyway."""

from __future__ import annotations

import asyncio
from itertools import pairwise
import logging
from pathlib import Path
import shutil

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, EVENT_TIMELAPSE

LOGGER = logging.getLogger(__name__)

RECORDERS = "timelapse_recorders"
FRAMES_DIR = ".frames"
# When a print reaches this many frames, every second one is dropped and only every
# second new one is kept, so long prints need no more space than short ones.
MAX_FRAMES = 1500
MIN_FRAMES = 10
MAX_FRAME_BYTES = 2 * 1024 * 1024
# A small file can still need a lot of memory once it is decoded.
MAX_PIXELS = 16_000_000
MIN_FREE_BYTES = 1024 * 1024 * 1024
MAX_FPS = 30
MIN_FPS = 5
TARGET_SECONDS = 20
ENCODE_TIMEOUT = 900


def _ffmpeg_binary(hass: HomeAssistant) -> str:
    """Return the ffmpeg binary configured in Home Assistant."""
    return getattr(hass.data.get("ffmpeg"), "binary", None) or "ffmpeg"


@callback
def get_recorder(hass: HomeAssistant, detector_id: str) -> TimelapseRecorder:
    """Return the recorder of a detector.

    It outlives a reload of the config entry, so a video that is being created is
    neither interrupted nor started twice.
    """
    recorders = hass.data[DOMAIN].setdefault(RECORDERS, {})
    if detector_id not in recorders:
        recorders[detector_id] = TimelapseRecorder(hass, detector_id)
    return recorders[detector_id]


class TimelapseRecorder:
    """Collect the frames of one print and turn them into a video."""

    def __init__(self, hass: HomeAssistant, detector_id: str) -> None:
        self.hass = hass
        media_dirs = hass.config.media_dirs
        self._media_source = "local" if "local" in media_dirs else next(iter(media_dirs))
        self._folder = Path(media_dirs[self._media_source]) / DOMAIN / detector_id
        self._frames = self._folder / FRAMES_DIR
        self._frames_lock = asyncio.Lock()
        self._video_lock = asyncio.Lock()
        self._storing: asyncio.Task[None] | None = None
        self._next_index: int | None = None
        self._keep_every = 1
        self._count = 0

    @callback
    def offer_frame(self, picture: bytes) -> None:
        """Store a JPEG snapshot without holding up the check it was taken for."""
        if self._storing is None or self._storing.done():
            self._storing = self.hass.async_create_background_task(
                self.async_add_frame(picture), f"{DOMAIN} timelapse frame"
            )

    async def async_add_frame(self, picture: bytes) -> None:
        """Store one JPEG snapshot."""
        async with self._frames_lock:
            try:
                await self.hass.async_add_executor_job(self._store, picture)
            except OSError as err:
                # Look at the folder again before the next frame.
                self._next_index = None
                LOGGER.warning("Could not store a timelapse frame: %s", err)

    async def async_finish(self) -> None:
        """Turn the frames of the finished print into a video."""
        name = dt_util.now().strftime("%Y-%m-%d_%H-%M-%S")
        async with self._frames_lock:
            self._next_index = None
            try:
                await self.hass.async_add_executor_job(self._set_aside, name)
            except OSError as err:
                LOGGER.warning("Could not finish the timelapse: %s", err)
        await self.async_create_videos()

    async def async_create_videos(self) -> None:
        """Create the videos of all finished prints, also after a restart."""
        async with self._video_lock:
            for frames in await self.hass.async_add_executor_job(self._finished):
                await self._async_create_video(frames)

    async def _async_create_video(self, frames: Path) -> None:
        """Create the video in the media folder and announce it."""
        video = self._folder / f"{frames.name.removeprefix(f'{FRAMES_DIR}-')}.mp4"
        try:
            count = await self._async_encode(frames, video)
        except (OSError, TimeoutError, RuntimeError) as err:
            LOGGER.warning(
                "Could not create the timelapse %s: %s",
                video.name,
                str(err) or type(err).__name__,
            )
            count = 0
        await self.hass.async_add_executor_job(shutil.rmtree, frames, True)
        if not count:
            return
        relative = video.relative_to(self._folder.parents[1]).as_posix()
        self.hass.bus.async_fire(
            EVENT_TIMELAPSE,
            {
                "detector": self._folder.name,
                "path": str(video),
                "url": f"/media/{self._media_source}/{relative}",
                "media_content_id": (
                    f"media-source://media_source/{self._media_source}/{relative}"
                ),
                "frames": count,
            },
        )

    def _load(self) -> None:
        """Continue with the frames of a print that is already running."""
        self._frames.mkdir(parents=True, exist_ok=True)
        indexes = sorted(int(frame.stem) for frame in self._frames.glob("*.jpg"))
        self._count = len(indexes)
        self._keep_every = min((b - a for a, b in pairwise(indexes)), default=1)
        self._next_index = indexes[-1] + 1 if indexes else 0

    def _store(self, picture: bytes) -> None:
        """Write one frame and thin out the folder when it is full."""
        if self._next_index is None:
            self._load()
        index = self._next_index
        self._next_index += 1
        if index % self._keep_every:
            return
        if len(picture) > MAX_FRAME_BYTES:
            raise OSError("the picture is larger than 2 MB")
        if shutil.disk_usage(self._frames).free < MIN_FREE_BYTES:
            raise OSError("less than 1 GB of disk space is left")
        (self._frames / f"{index:08d}.jpg").write_bytes(picture)
        self._count += 1
        if self._count >= MAX_FRAMES:
            self._thin_out()

    def _thin_out(self) -> None:
        """Drop every second frame. The names stay, so this can be repeated."""
        self._keep_every *= 2
        self._count = 0
        for frame in list(self._frames.glob("*.jpg")):
            if int(frame.stem) % self._keep_every:
                frame.unlink(missing_ok=True)
            else:
                self._count += 1

    def _set_aside(self, name: str) -> None:
        """Move the frames aside, so the next print can start right away."""
        if not self._frames.is_dir():
            return
        if len(list(self._frames.glob("*.jpg"))) < MIN_FRAMES:
            shutil.rmtree(self._frames, ignore_errors=True)
        else:
            self._frames.rename(self._folder / f"{FRAMES_DIR}-{name}")

    def _finished(self) -> list[Path]:
        """Return the frames of finished prints without a video."""
        return sorted(self._folder.glob(f"{FRAMES_DIR}-*"))

    async def _async_encode(self, frames: Path, video: Path) -> int:
        """Run ffmpeg and return the number of frames in the video."""
        count = len(await self.hass.async_add_executor_job(list, frames.glob("*.jpg")))
        fps = min(MAX_FPS, max(MIN_FPS, count // TARGET_SECONDS))
        process = await asyncio.create_subprocess_exec(
            _ffmpeg_binary(self.hass),
            *("-loglevel", "error", "-nostdin", "-y"),
            *("-max_pixels", str(MAX_PIXELS), "-framerate", str(fps)),
            *("-pattern_type", "glob", "-i", "*.jpg"),
            # H.264 needs even dimensions.
            *("-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p"),
            *("-c:v", "libx264", "-crf", "23", "-threads", "2"),
            *("-movflags", "+faststart", video.name),
            cwd=frames,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(ENCODE_TIMEOUT):
                _, errors = await process.communicate()
        finally:
            if process.returncode is None:
                process.kill()
        if process.returncode:
            raise RuntimeError(errors.decode(errors="replace").strip()[-300:])
        await self.hass.async_add_executor_job((frames / video.name).replace, video)
        return count
