"""How often the camera is used."""

import aiohttp
import pytest


async def test_slow_interval_speeds_up_while_a_snapshot_looks_bad(detector):
    await detector.setup(detection_interval=600)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(599, step=30)
    assert detector.calls <= 1
    await detector.advance(60)
    assert len(detector.detected) == 1


async def test_slow_interval_stays_slow_while_the_print_looks_fine(detector):
    await detector.setup(detection_interval=600)
    detector.score(0.1)
    await detector.advance(1800, step=5)
    assert detector.calls == 3


async def test_background_noise_below_the_alert_level_costs_nothing(detector):
    await detector.setup(detection_interval=60)
    detector.score(0.45)
    await detector.advance(600, step=5)
    assert detector.calls == 10


async def test_noise_at_the_alert_level_has_a_limited_cost(detector):
    """A picture that keeps looking bad gets breaks between the quick checks."""
    await detector.setup(detection_interval=60)
    detector.score(0.51)
    await detector.advance(3600, step=5)
    assert detector.calls < 3600 / 10 * 0.6


async def test_quick_checks_stop_when_the_picture_is_fine_again(detector):
    await detector.setup(detection_interval=600)
    detector.score(0.9)
    await detector.advance(600, step=5)
    detector.score(0)
    await detector.advance(590, step=5)
    assert detector.calls <= 3


async def test_quick_checks_stop_after_the_critical_event(detector):
    await detector.setup(detection_interval=600)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(700, step=5)
    assert len(detector.critical) == 1
    calls = detector.calls
    await detector.advance(480, step=5)
    assert detector.calls == calls


async def test_one_error_does_not_end_the_quick_checks(detector):
    await detector.setup(detection_interval=3600)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(3600, step=10)
    detector.fail()
    await detector.advance(10)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(60)
    assert len(detector.detected) == 1


async def test_lost_connection_does_not_end_the_quick_checks(detector):
    await detector.setup(detection_interval=3600)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(3600, step=10)
    await detector.print_state("unavailable")
    await detector.advance(15)
    await detector.print_state("printing")
    await detector.advance(60)
    assert len(detector.detected) == 1


async def test_pausing_stops_the_extra_checks(detector):
    await detector.setup(detection_interval=600)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(600, step=5)
    await detector.switch(False)
    calls = detector.calls
    await detector.advance(120, step=5)
    assert detector.calls == calls


async def test_unloading_stops_the_extra_checks(detector, hass):
    await detector.setup(detection_interval=600)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(600, step=5)
    assert await hass.config_entries.async_unload(detector.entry.entry_id)
    calls = detector.calls
    await detector.advance(120, step=5)
    assert detector.calls == calls


async def test_repeated_errors_slow_down_and_recover(detector):
    await detector.setup()
    detector.fail()
    await detector.advance(600)
    assert 5 <= detector.calls <= 8
    assert detector.sensor("status") == "error"
    detector.score(0)
    await detector.advance(310)
    assert detector.sensor("status") == "clear"
    detector.score(0)
    await detector.advance(60)
    assert detector.calls == 6


async def test_single_error_is_retried_at_the_next_interval(detector):
    await detector.setup()
    detector.fail()
    await detector.advance(10)
    detector.score(0)
    await detector.advance(10)
    assert detector.calls == 1


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (aiohttp.InvalidURL("http://x?token=1"), "InvalidURL"),
        (
            aiohttp.ClientError("Refused with url: /api/camera?token=1 (timeout)"),
            "Refused with url: <address> (timeout)",
        ),
        (
            aiohttp.ClientResponseError(
                None, (), status=502, message="404 for url: http://u:p@cam/x"
            ),
            "HTTP 502: 404 for url: <address>",
        ),
    ],
)
async def test_error_text_does_not_contain_an_address(detector, error, text):
    """Older ML servers put the camera URL into their answer."""
    await detector.setup()
    detector.ml.clear_requests()
    detector.ml.get("http://ml.local:3333/p/", exc=error)
    await detector.advance(10)
    assert detector.sensor("last_error") == text


async def test_error_text_fits_into_a_state_and_names_timeouts(detector):
    await detector.setup()
    detector.ml.clear_requests()
    detector.ml.get("http://ml.local:3333/p/", exc=TimeoutError())
    await detector.advance(10)
    assert detector.sensor("last_error") == "TimeoutError"
    detector.ml.clear_requests()
    detector.ml.get(
        "http://ml.local:3333/p/", exc=aiohttp.ClientConnectionError("x" * 400)
    )
    await detector.advance(30)
    assert detector.sensor("last_error") == "x" * 255
