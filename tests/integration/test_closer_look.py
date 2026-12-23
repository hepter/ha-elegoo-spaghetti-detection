"""Quick extra checks after a snapshot above the failure threshold."""

from datetime import datetime, timedelta

from homeassistant.util import dt as dt_util
import pytest

BAD = (0.9, 0.9, 0.9)


def _patch_predict(detector, hass, before):
    """Run a hook while the ML server is working and record the request times."""
    runtime = hass.data["elegoo_spaghetti_detection"]["runtime"][detector.entry.entry_id]
    predict = runtime._async_predict
    times = []

    async def patched(image_url):
        times.append(dt_util.utcnow())
        result = await predict(image_url)
        await before(len(times))
        return result

    runtime._async_predict = patched
    return times


async def test_undecided_picture_gets_a_break_also_with_a_slow_ml_server(
    detector, hass
):
    async def slow_and_undecided(count):
        # Above the failure threshold now and then, but not on average.
        detector.score(0.6 if count % 2 else 0.35)
        detector.freezer.tick(timedelta(seconds=12))

    await detector.setup(detection_interval=60)
    detector.score(0.6)
    times = _patch_predict(detector, hass, slow_and_undecided)
    await detector.advance(1500, step=5)
    gaps = [
        (after - before).total_seconds()
        for before, after in zip(times, times[1:], strict=False)
    ]
    assert detector.detected == []
    assert max(gaps[:29]) < 40
    assert len([gap for gap in gaps[30:] if gap >= 55]) >= 4


@pytest.mark.parametrize("score", [0.51, 0.7])
async def test_camera_is_left_alone_after_the_alert(detector, score):
    """Only a picture at the critical level is worth more quick checks."""
    await detector.setup(detection_interval=60)
    detector.score(score)
    await detector.advance(3600, step=5)
    assert len(detector.detected) == 1
    assert detector.critical == []
    assert detector.calls <= 60 + 30


async def test_failure_that_grows_after_the_alert_becomes_critical(detector):
    await detector.setup(detection_interval=300)
    detector.score(0.6)
    await detector.advance(1500, step=5)
    assert (len(detector.detected), len(detector.critical)) == (1, 0)
    detector.score(0.9, 0.9)
    await detector.advance(400, step=5)
    assert len(detector.critical) == 1


def _longest_quick_round(times, gap=45):
    longest = streak = 0
    for before, after in zip(times[:-1], times[1:], strict=False):
        streak = streak + 1 if after - before < timedelta(seconds=gap) else 0
        longest = max(longest, streak)
    return longest


@pytest.mark.parametrize(
    ("scores", "requests"), [((0.51,), 85), ((0.6, 0.35), 130)]
)
async def test_unstable_camera_is_not_flooded(detector, hass, scores, requests):
    """Every second request fails. Regular checks alone would be 30 requests."""

    async def unstable(count):
        if count % 2:
            detector.fail()
        else:
            detector.score(scores[count // 2 % len(scores)])

    await detector.setup(detection_interval=60)
    detector.score(scores[0])
    runtime = hass.data["elegoo_spaghetti_detection"]["runtime"][detector.entry.entry_id]
    predict = runtime._async_predict
    times = []

    async def patched(image_url):
        times.append(dt_util.utcnow())
        try:
            return await predict(image_url)
        finally:
            await unstable(len(times))

    runtime._async_predict = patched
    await detector.advance(1800, step=5)
    assert (len(times) <= requests, _longest_quick_round(times) <= 46) == (True, True), (
        len(times),
        _longest_quick_round(times),
    )


async def test_manual_test_does_not_end_the_quick_checks(detector, hass):
    async def reconnect(count):
        if count == 2:
            hass.states.async_set("sensor.printer_state", "printing")

    await detector.setup(detection_interval=3600)
    detector.score(0.6)
    times = _patch_predict(detector, hass, reconnect)
    await detector.advance(3600, step=10)
    await detector.print_state("unavailable")
    await detector.advance(20)
    await detector.press("test_spaghetti_detection")
    assert len(times) == 2
    await detector.advance(30)
    assert len(times) >= 4


async def test_real_failure_after_a_false_alarm_is_confirmed_at_once(detector):
    await detector.setup(detection_interval=300)
    detector.score(*BAD)
    await detector.advance(300, step=5)
    detector.score(0)
    await detector.advance(100, step=5)
    assert detector.detected == []
    detector.score(*BAD)
    await detector.advance(260, step=5)
    assert len(detector.detected) == 1


@pytest.mark.parametrize("interval", [60, 300, 3600])
async def test_failure_exactly_at_the_threshold_is_found(detector, interval):
    await detector.setup(detection_interval=interval)
    detector.score(0.5)
    await detector.advance(interval + 400, step=10)
    assert len(detector.detected) == 1


async def test_picture_of_the_previous_print_does_not_count(detector, hass):
    async def next_print(count):
        if count == 3:
            await detector.print_state("complete", "printing")

    await detector.setup(startup_grace_seconds=0)
    detector.score(0.9, 0.9)
    _patch_predict(detector, hass, next_print)
    await detector.advance(30)
    assert detector.sensor("confidence") == "0.0"
    await detector.advance(10)
    assert float(detector.sensor("confidence")) < 30


async def test_zero_thresholds_do_not_match_a_clean_picture(detector):
    await detector.setup(
        sensitivity="custom", warning_threshold=0, failure_threshold=0
    )
    detector.score(0)
    await detector.advance(60)
    assert detector.detected == []
    assert detector.critical == []
    assert detector.sensor("status") == "clear"


async def test_malformed_answer_does_not_end_the_quick_checks(detector):
    await detector.setup(detection_interval=3600)
    detector.score(*BAD)
    await detector.advance(3600, step=10)
    detector.ml.clear_requests()
    detector.ml.get("http://ml.local:3333/p/", text="{")
    await detector.advance(10)
    assert detector.sensor("status") == "error"
    detector.score(*BAD)
    await detector.advance(60)
    assert len(detector.detected) == 1


async def test_next_run_skips_the_intervals_lost_to_errors(detector):
    await detector.setup(detection_interval=30)
    detector.fail()
    await detector.advance(90)
    calls = detector.calls
    announced = datetime.fromisoformat(detector.sensor("next_run"))
    while detector.calls == calls:
        await detector.advance(1)
    assert abs(dt_util.utcnow() - announced) <= timedelta(seconds=1)


async def test_checks_are_never_closer_than_ten_seconds(detector, hass):
    async def nothing(count):
        if count == 2:
            detector.score(0)

    await detector.setup(detection_interval=15)
    detector.score(*BAD)
    times = _patch_predict(detector, hass, nothing)
    await detector.advance(120)
    gaps = [after - before for before, after in zip(times, times[1:], strict=False)]
    assert min(gaps) >= timedelta(seconds=10)


async def test_error_at_the_end_of_a_round_only_delays_the_break(detector, hass):
    async def undecided(count):
        # The first request and 30 extra checks. The last one fails.
        if count == 30:
            detector.fail()
        elif count < 30:
            detector.score(0.6 if count % 2 else 0.35)

    await detector.setup(detection_interval=60)
    detector.score(0.6)
    times = _patch_predict(detector, hass, undecided)
    await detector.advance(365, step=5)
    assert len(times) == 31
    detector.score(0.35)
    await detector.advance(290, step=5)
    # One successful retry, then regular checks only.
    assert len(times) <= 31 + 3 + 5


async def test_steady_score_just_below_the_threshold_is_no_failure(detector):
    await detector.setup()
    detector.score(0.499)
    await detector.advance(900, step=5)
    assert detector.detected == []


@pytest.mark.parametrize("interval", [300, 3600])
async def test_lost_connection_does_not_use_up_the_quick_checks(detector, interval):
    await detector.setup(detection_interval=interval)
    detector.score(0.5)
    await detector.advance(interval, step=10)
    await detector.print_state("unavailable")
    calls = detector.calls
    await detector.advance(100)
    assert detector.calls == calls
    await detector.print_state("printing")
    await detector.advance(330, step=5)
    assert len(detector.detected) == 1


async def test_slow_light_does_not_push_two_requests_together(detector, hass):
    """Only the time of the picture counts, not when its preparation began."""

    async def turn_on(call):
        if len(times) == 4:
            detector.freezer.tick(timedelta(seconds=19))

    async def turn_off(call):
        """Nothing to do."""

    async def nothing(count):
        if count == 2:
            detector.score(0)

    hass.services.async_register("light", "turn_on", turn_on)
    hass.services.async_register("light", "turn_off", turn_off)
    hass.states.async_set("light.chamber", "off")
    await detector.setup(
        detection_interval=30, chamber_light="light.chamber", light_settle_seconds=0
    )
    detector.score(*BAD)
    times = _patch_predict(detector, hass, nothing)
    await detector.advance(200)
    gaps = [after - before for before, after in zip(times, times[1:], strict=False)]
    assert min(gaps) >= timedelta(seconds=10)


async def test_next_run_is_right_after_the_quick_checks(detector, hass):
    async def nothing(count):
        if count == 2:
            detector.score(0)

    await detector.setup(detection_interval=15)
    detector.score(*BAD)
    times = _patch_predict(detector, hass, nothing)
    while len(times) < 5:
        await detector.advance(1)
    announced = datetime.fromisoformat(detector.sensor("next_run"))
    while len(times) < 6:
        await detector.advance(1)
    assert abs(times[-1] - announced) <= timedelta(seconds=1)


@pytest.mark.parametrize("interval", [300, 3600])
@pytest.mark.parametrize("outage", [15, 80, 200])
async def test_outage_does_not_use_up_the_quick_checks(detector, interval, outage):
    await detector.setup(detection_interval=interval)
    detector.score(0.501)
    await detector.advance(interval, step=10)
    detector.fail()
    await detector.advance(outage, step=5)
    detector.score(0.501)
    await detector.advance(560, step=5)
    assert len(detector.detected) == 1


async def test_flickering_status_does_not_add_requests(detector, hass):
    """The status changes while the light of a quick check is slow."""

    async def turn_on(call):
        if len(times) == 1:
            for state in ("unavailable", "printing"):
                hass.states.async_set("sensor.printer_state", state)
            detector.freezer.tick(timedelta(seconds=9))

    async def turn_off(call):
        """Nothing to do."""

    async def nothing(count):
        """Nothing to do."""

    hass.services.async_register("light", "turn_on", turn_on)
    hass.services.async_register("light", "turn_off", turn_off)
    hass.states.async_set("light.chamber", "off")
    await detector.setup(
        detection_interval=300, chamber_light="light.chamber", light_settle_seconds=0
    )
    detector.score(0.6)
    times = _patch_predict(detector, hass, nothing)
    await detector.advance(360)
    gaps = [after - before for before, after in zip(times, times[1:], strict=False)]
    assert min(gaps) >= timedelta(seconds=10)


async def test_next_run_is_updated_when_the_connection_returns(detector):
    await detector.setup(detection_interval=3600)
    detector.score(0.6)
    await detector.advance(3600, step=10)
    await detector.print_state("unavailable")
    await detector.advance(30)
    await detector.print_state("printing")
    announced = datetime.fromisoformat(detector.sensor("next_run"))
    assert announced - dt_util.utcnow() <= timedelta(seconds=10)


@pytest.mark.parametrize("interval", [300, 3600])
@pytest.mark.parametrize("checks_before", [5, 20, 25])
async def test_outage_late_in_a_round_does_not_hide_a_failure(
    detector, interval, checks_before
):
    await detector.setup(detection_interval=interval)
    detector.score(0.501)
    await detector.advance(interval, step=10)
    await detector.advance(checks_before * 10)
    assert detector.detected == []
    detector.fail()
    await detector.advance(80)
    detector.score(0.501)
    await detector.advance(420, step=5)
    assert len(detector.detected) == 1


@pytest.mark.parametrize(
    ("errors", "ml_seconds"), [(3, 12), (1, 55)]
)
async def test_slow_and_unstable_camera_is_checked_with_few_requests(
    detector, hass, errors, ml_seconds
):
    """Only every second or fourth request succeeds, and each one takes long."""
    await detector.setup(detection_interval=300)
    runtime = hass.data["elegoo_spaghetti_detection"]["runtime"][detector.entry.entry_id]
    predict = runtime._async_predict
    times = []

    async def patched(image_url):
        times.append(dt_util.utcnow())
        if (len(times) - 1) % (errors + 1):
            detector.fail()
        else:
            detector.score(0.51)
        detector.freezer.tick(timedelta(seconds=ml_seconds))
        return await predict(image_url)

    runtime._async_predict = patched
    await detector.advance(4500, step=5)
    assert _longest_quick_round(times, gap=90) <= 46
    # On average not more often than a new detector checks by default.
    assert len(times) <= 4500 / 30
    if errors == 1:
        assert len(detector.detected) == 1
        # The alert ends the quick checks for good.
        requests = len(times)
        await detector.advance(3000, step=5)
        assert len(times) - requests <= 3000 / 300 + 4


@pytest.mark.parametrize("interval", [60, 300, 600])
@pytest.mark.parametrize(
    "options",
    [
        {},
        {"sensitivity": "high"},
        {
            "sensitivity": "custom",
            "warning_threshold": 0.1,
            "failure_threshold": 0.2,
        },
    ],
)
@pytest.mark.parametrize("share", [0, 0.99])
async def test_repeated_false_alarms_do_not_add_up(
    detector, hass, interval, options, share
):
    """Every regular snapshot looks bad, and every closer look is clean.

    Clean can also be a busy background just below the warning threshold.
    """
    warning = {"high": 0.2, "custom": 0.1}.get(options.get("sensitivity"), 0.3)
    clean = warning * share

    async def nothing(count):
        """Nothing to do."""

    await detector.setup(detection_interval=interval, **options)
    detector.score(0.9, 0.9)
    times = _patch_predict(detector, hass, nothing)
    for _ in range(12):
        seen = len(times)
        while len(times) == seen:
            await detector.advance(5, step=5)
        detector.score(clean)
        await detector.advance(35, step=5)
        detector.score(0.9, 0.9)
    assert detector.detected == []
    assert detector.critical == []
