"""Timelapse videos made from the snapshots that are checked anyway."""

import asyncio
from pathlib import Path
import re
from unittest.mock import patch

import aiohttp
from homeassistant.components.camera import Image
import imageio_ffmpeg
import pytest
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.elegoo_spaghetti_detection import runtime, timelapse
from custom_components.elegoo_spaghetti_detection.timelapse import TimelapseRecorder

SNAPSHOT_URL = "http://cam.local/snapshot.jpg"
FRAME_API = "/api/elegoo_spaghetti_detection/frame/"


@pytest.fixture
def media(hass, tmp_path):
    """Use a temporary media folder."""
    hass.config.media_dirs = {"local": str(tmp_path)}
    return tmp_path / "elegoo_spaghetti_detection"


@pytest.fixture
def encoded():
    """Collect the frames handed to ffmpeg instead of encoding them."""
    videos = []

    async def encode(self, frames: Path, video: Path) -> int:
        videos.append([frame.read_bytes() for frame in sorted(frames.glob("*.jpg"))])
        video.write_bytes(b"video")
        return len(videos[-1])

    with patch.object(TimelapseRecorder, "_async_encode", encode):
        yield videos


@pytest.fixture(autouse=True)
def _enough_disk_space(monkeypatch):
    """Do not depend on the machine that runs the tests."""
    monkeypatch.setattr(timelapse, "MIN_FREE_BYTES", 0)


PICTURE = b"\xff\xd8\xffpicture"


def _camera(detector, picture=PICTURE):
    detector.ml.get(SNAPSHOT_URL, content=picture, headers={"Content-Type": "image/jpeg"})


async def _record(recorder, count):
    for index in range(count):
        await recorder.async_add_frame(f"{index}".encode())


async def test_camera_is_read_once_per_check_and_shared_with_the_ml_server(
    detector, hass_client_no_auth, media
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    _camera(detector)
    await detector.advance(10)

    urls = [str(call[1]) for call in detector.ml.mock_calls]
    assert urls.count(SNAPSHOT_URL) == 1
    image_url = next(call[1] for call in detector.ml.mock_calls if "ml.local" in str(call[1]))
    image_url = image_url.query["img"]
    assert image_url.startswith("http://ha.local:8123" + FRAME_API)

    client = await hass_client_no_auth()
    path = image_url.removeprefix("http://ha.local:8123")
    response = await client.get(path)
    assert response.status == 200
    assert response.content_type == "image/jpeg"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert await response.read() == PICTURE
    assert (await client.get(path.split("?")[0])).status == 401


def _frame_paths(detector):
    urls = [call[1] for call in detector.ml.mock_calls if "ml.local" in str(call[1])]
    return [url.query["img"].removeprefix("http://ha.local:8123") for url in urls]


async def test_link_opens_only_the_picture_it_was_made_for(
    detector, hass_client_no_auth, media
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    _camera(detector)
    await detector.advance(20)
    first, second = _frame_paths(detector)
    client = await hass_client_no_auth()
    assert (await client.get(first)).status == 404
    assert (await client.get(second)).status == 200


async def test_picture_of_an_alert_stays_available_for_the_notification(
    detector, hass_client_no_auth, media
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0.9, 0.9, 0.9)
    _camera(detector)
    await detector.advance(40)
    (event,) = detector.detected
    client = await hass_client_no_auth()
    path = event.data["image_url"].removeprefix("http://ha.local:8123")
    assert (await client.get(path)).status == 200


@pytest.mark.parametrize("content", [b"<script>alert(1)</script>", b"RIFF0000WEBPVP8 "])
async def test_other_content_is_never_served_but_still_checked(
    detector, hass, media, caplog, content
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    _camera(detector, picture=content)
    await detector.advance(10)
    assert _frame_paths(detector) == [SNAPSHOT_URL]
    assert detector.sensor("status") == "clear"
    assert "JPEG" in caplog.text


async def test_without_the_option_nothing_is_downloaded_or_stored(detector, media):
    await detector.setup(snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    _camera(detector)
    await detector.advance(30)
    assert SNAPSHOT_URL not in [str(call[1]) for call in detector.ml.mock_calls]
    assert not media.exists()


async def test_finished_print_becomes_a_video(detector, hass, media, encoded):
    events = async_capture_events(hass, "elegoo_spaghetti_detection_timelapse")
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    _camera(detector)
    await detector.advance(200)
    await detector.print_state("complete")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(encoded) == 1
    assert len(encoded[0]) >= 15
    videos = list(media.rglob("*.mp4"))
    assert len(videos) == 1
    assert events[0].data["path"] == str(videos[0])
    assert events[0].data["media_content_id"].endswith(videos[0].name)
    assert events[0].data["url"] == (
        f"/media/local/elegoo_spaghetti_detection/{videos[0].parent.name}/{videos[0].name}"
    )
    assert [p for p in media.rglob("*") if p.name.startswith(".")] == []


async def test_pausing_a_print_does_not_split_the_video(detector, hass, media, encoded):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    _camera(detector)
    await detector.advance(100)
    await detector.print_state("paused", "printing")
    await detector.advance(100)
    await detector.print_state("complete")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(encoded) == 1


async def test_camera_that_only_the_ml_server_can_reach_is_still_checked(
    detector, media, caplog
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0.9, 0.9, 0.9)
    detector.ml.get(SNAPSHOT_URL, exc=aiohttp.ClientConnectionError("unreachable"))
    await detector.advance(40)
    assert len(detector.detected) == 1
    assert set(_frame_paths(detector)) == {SNAPSHOT_URL}
    assert "timelapse" in caplog.text
    own_attempts = [c for c in detector.ml.mock_calls if str(c[1]) == SNAPSHOT_URL]
    assert len(own_attempts) == 1


async def test_ml_server_that_cannot_reach_home_assistant_still_checks(
    detector, hass, media
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    _camera(detector)
    active = hass.data["elegoo_spaghetti_detection"]["runtime"][detector.entry.entry_id]
    urls = []

    async def predict(image_url):
        urls.append(image_url)
        if FRAME_API in image_url:
            raise aiohttp.ClientConnectionError("image_fetch_failed")
        return {"detections": [["failure", 2.0, [1, 2, 3, 4]]]}

    with patch.object(active, "_async_predict", predict):
        await detector.advance(50)
    assert urls[1:] == [SNAPSHOT_URL] * 4
    assert len(detector.detected) == 1


async def test_one_error_does_not_lock_out_a_camera_only_home_assistant_reaches(
    detector, hass, media
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    _camera(detector)
    active = hass.data["elegoo_spaghetti_detection"]["runtime"][detector.entry.entry_id]
    urls = []

    async def predict(image_url):
        urls.append(image_url)
        if len(urls) == 1 or FRAME_API not in image_url:
            raise aiohttp.ClientConnectionError("image_fetch_failed")
        return {"detections": []}

    with patch.object(active, "_async_predict", predict):
        await detector.advance(60)
    # One failed check, one direct attempt, then the working way again.
    assert [FRAME_API in url for url in urls][:3] == [True, False, True]
    assert detector.sensor("status") == "clear"


async def test_camera_problem_is_logged_once(detector, media, caplog):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    detector.ml.get(SNAPSHOT_URL, exc=aiohttp.ClientConnectionError("unreachable"))
    await detector.advance(1000, step=5)
    warnings = [r for r in caplog.records if "for the timelapse" in r.message]
    assert [record.levelname for record in warnings].count("WARNING") == 1


async def test_own_pictures_are_tried_again_later(detector, media):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    detector.ml.get(SNAPSHOT_URL, exc=aiohttp.ClientConnectionError("unreachable"))
    await detector.advance(20)
    detector.score(0)
    _camera(detector)
    await detector.advance(310)
    assert _frame_paths(detector)[-1].startswith(FRAME_API)


async def test_picture_that_arrives_after_the_print_is_not_stored(
    detector, hass, media, encoded
):
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    release = asyncio.Event()

    async def slow_camera():
        await release.wait()
        return PICTURE

    active = hass.data["elegoo_spaghetti_detection"]["runtime"][detector.entry.entry_id]
    with patch.object(active, "_async_take_picture", slow_camera):
        await detector.tick(10)
        hass.states.async_set("sensor.printer_state", "complete")
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert list(media.rglob("*.jpg")) == []


async def test_long_prints_keep_a_bounded_number_of_evenly_spread_frames(
    hass, media, encoded
):
    recorder = TimelapseRecorder(hass, "printer")
    with patch.object(timelapse, "MAX_FRAMES", 40):
        await _record(recorder, 200)
        # A restart must not change the pace either.
        recorder = TimelapseRecorder(hass, "printer")
        for index in range(200, 300):
            await recorder.async_add_frame(f"{index}".encode())
        frames = sorted((media / "printer/.frames").glob("*.jpg"))
        stored = [int(frame.read_text()) for frame in frames]
        assert len(stored) <= 40
        steps = [after - before for before, after in zip(stored, stored[1:], strict=False)]
        # Only the restart can leave one slightly larger gap.
        assert len(set(steps)) <= 2
        assert max(steps) < 2 * min(steps)
        assert steps.count(max(steps)) == 1 or len(set(steps)) == 1
        assert stored[-1] >= 285


async def test_very_short_prints_do_not_leave_anything_behind(hass, media, encoded):
    recorder = TimelapseRecorder(hass, "printer")
    await _record(recorder, 3)
    await recorder.async_finish()
    assert encoded == []
    assert list(media.rglob("*.*")) == []


async def test_recording_continues_after_a_restart(hass, media, encoded):
    await _record(TimelapseRecorder(hass, "printer"), 12)
    recorder = TimelapseRecorder(hass, "printer")
    await _record(recorder, 12)
    await recorder.async_finish()
    assert len(encoded[0]) == 24


async def test_video_interrupted_by_a_restart_is_created_later(hass, media, encoded):
    recorder = TimelapseRecorder(hass, "printer")
    await _record(recorder, 12)
    (media / "printer/.frames").rename(media / "printer/.frames-2026-01-02_03-04-05")
    await TimelapseRecorder(hass, "printer").async_create_videos()
    assert len(encoded[0]) == 12
    assert [p.name for p in media.rglob("*.*")] == ["2026-01-02_03-04-05.mp4"]


async def test_extra_checks_do_not_slow_the_video_down(detector, hass, media, encoded):
    await detector.setup(
        timelapse=True, snapshot_url=SNAPSHOT_URL, detection_interval=60
    )
    detector.score(0.51)
    _camera(detector)
    await detector.advance(1200, step=5)
    await detector.print_state("complete")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(encoded[0]) <= 20


async def test_endless_snapshot_is_cut_off(detector, hass, media, monkeypatch):
    monkeypatch.setattr(runtime, "MAX_PICTURE_BYTES", 1000)
    await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
    detector.score(0)
    _camera(detector, picture=PICTURE + bytes(5000))
    await detector.advance(10)
    assert _frame_paths(detector) == [SNAPSHOT_URL]


async def test_failed_encoding_is_logged_and_cleaned_up(hass, media, caplog):
    recorder = TimelapseRecorder(hass, "printer")
    await _record(recorder, 12)
    with patch.object(timelapse, "_ffmpeg_binary", return_value="does-not-exist"):
        await recorder.async_finish()
    assert "timelapse" in caplog.text.lower()
    assert [p for p in media.rglob("*") if p.is_file()] == []


async def _ffmpeg(*arguments: str) -> str:
    process = await asyncio.create_subprocess_exec(
        imageio_ffmpeg.get_ffmpeg_exe(),
        *("-hide_banner", "-nostdin", *arguments),
        stderr=asyncio.subprocess.PIPE,
    )
    return (await process.communicate())[1].decode()


async def test_huge_pictures_are_not_decoded(hass, media, tmp_path, caplog):
    """A small file can contain a picture that needs gigabytes of memory."""
    source = tmp_path / "source.jpg"
    await _ffmpeg("-f", "lavfi", "-i", "color=size=640x480", "-frames:v", "1", str(source))
    recorder = TimelapseRecorder(hass, "printer")
    for _ in range(12):
        await recorder.async_add_frame(source.read_bytes())
    with (
        patch.object(timelapse, "MAX_PIXELS", 640 * 480 - 1),
        patch.object(
            timelapse, "_ffmpeg_binary", return_value=imageio_ffmpeg.get_ffmpeg_exe()
        ),
    ):
        await recorder.async_finish()
    assert list(media.rglob("*.*")) == []
    assert "Could not create the timelapse" in caplog.text


async def test_ffmpeg_creates_a_playable_video(hass, media, tmp_path):
    source = tmp_path / "source.jpg"
    await _ffmpeg("-f", "lavfi", "-i", "testsrc=size=321x241", "-frames:v", "1", str(source))
    recorder = TimelapseRecorder(hass, "printer")
    for _ in range(12):
        await recorder.async_add_frame(source.read_bytes())
    with patch.object(
        timelapse, "_ffmpeg_binary", return_value=imageio_ffmpeg.get_ffmpeg_exe()
    ):
        await recorder.async_finish()
    (video,) = media.rglob("*.mp4")
    report = await _ffmpeg("-i", str(video), "-f", "null", "-")
    assert "Video: h264" in report
    assert "yuv420p" in report
    assert "320x240" in report
    assert re.findall(r"frame=\s*(\d+)", report)[-1] == "12"


async def test_slow_disk_does_not_hold_back_detection(detector, hass, media):
    release = asyncio.Event()

    async def stuck(self, picture):
        await release.wait()

    with patch.object(TimelapseRecorder, "async_add_frame", stuck):
        await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
        detector.score(0.9, 0.9, 0.9)
        _camera(detector)
        await detector.advance(30)
        assert len(detector.detected) == 1
        release.set()


async def test_reload_does_not_create_a_video_twice(detector, hass, media):
    running = []
    release = asyncio.Event()

    async def encode(self, frames, video):
        running.append(frames)
        await release.wait()
        video.write_bytes(b"video")
        return 12

    with patch.object(TimelapseRecorder, "_async_encode", encode):
        await detector.setup(timelapse=True, snapshot_url=SNAPSHOT_URL)
        detector.score(0)
        _camera(detector)
        await detector.advance(150)
        await detector.print_state("complete")
        assert await hass.config_entries.async_reload(detector.entry.entry_id)
        await hass.async_block_till_done()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(running) == 1
    assert len(list(media.rglob("*.mp4"))) == 1


async def test_print_that_ended_during_a_restart_gets_its_video(
    detector, hass, media, encoded
):
    await _record(TimelapseRecorder(hass, "elegoo_spaghetti_detection"), 12)
    await detector.setup(state="idle", timelapse=True, snapshot_url=SNAPSHOT_URL)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(encoded) == 1


async def test_interrupted_thinning_keeps_the_limit(hass, media):
    recorder = TimelapseRecorder(hass, "printer")
    unlink = Path.unlink
    failures = iter([False, True])

    def unreliable(self, missing_ok=False):
        if next(failures, False):
            raise OSError("disk error")
        unlink(self, missing_ok)

    with (
        patch.object(timelapse, "MAX_FRAMES", 8),
        patch.object(Path, "unlink", unreliable),
    ):
        await _record(recorder, 60)
    assert len(list((media / "printer/.frames").glob("*.jpg"))) <= 8


async def test_nothing_is_stored_when_the_disk_is_almost_full(
    hass, media, monkeypatch, caplog
):
    monkeypatch.setattr(timelapse, "MIN_FREE_BYTES", 10**18)
    await _record(TimelapseRecorder(hass, "printer"), 3)
    assert list(media.rglob("*.jpg")) == []
    assert "disk space" in caplog.text


async def test_oversized_camera_picture_is_not_kept(detector, hass, media, monkeypatch):
    monkeypatch.setattr(runtime, "MAX_PICTURE_BYTES", 1000)
    image = Image("image/jpeg", PICTURE + bytes(5000))
    with patch.object(runtime, "async_get_image", return_value=image):
        await detector.setup(timelapse=True)
        detector.score(0)
        await detector.advance(10)
    (path,) = _frame_paths(detector)
    assert path.startswith("/api/camera_proxy/")
