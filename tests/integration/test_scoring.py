"""When a detected or critical event may fire."""

import pytest


@pytest.mark.parametrize("sensitivity", ["high", "normal", "low"])
async def test_one_bad_snapshot_never_raises_an_alert(detector, sensitivity):
    await detector.setup(sensitivity=sensitivity)
    detector.score(0.9, 0.9, 0.9, 0.9, 0.9)
    await detector.advance(10)
    detector.score(0)
    await detector.advance(120)
    assert detector.detected == []


async def test_real_spaghetti_is_reported_within_a_minute(detector):
    await detector.setup()
    detector.score(0.6, 0.5, 0.5, 0.4, 0.37)
    await detector.advance(60)
    assert len(detector.detected) == 1
    assert detector.detected[0].data["confidence"] >= 0.5


async def test_moderate_failure_is_reported_when_it_persists(detector):
    await detector.setup()
    detector.score(0.7)
    await detector.advance(40)
    assert detector.detected == []
    await detector.advance(80)
    assert len(detector.detected) == 1


async def test_critical_follows_when_the_failure_keeps_growing(detector):
    await detector.setup()
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(30)
    assert len(detector.detected) == 1
    assert detector.critical == []
    await detector.advance(200)
    assert len(detector.detected) == 1
    assert len(detector.critical) == 1


async def test_manual_test_still_judges_a_single_snapshot(detector):
    await detector.setup(state="idle")
    detector.score(0.8)
    await detector.press("test_spaghetti_detection")
    assert detector.sensor("confidence") == "80.0"
    assert len(detector.detected) == 1
    assert detector.critical == []


async def test_manual_test_does_not_count_towards_the_print(detector):
    await detector.setup()
    detector.score(0.9, 0.9, 0.9)
    for _ in range(5):
        await detector.press("test_spaghetti_detection")
    detector.detected.clear()
    detector.score(0)
    await detector.advance(10)
    assert detector.sensor("confidence") == "0.0"


async def test_old_evidence_is_dropped_after_a_long_gap(detector):
    await detector.setup(detection_interval=900)
    detector.score(0.25)
    await detector.advance(9000, step=30)
    assert float(detector.sensor("confidence")) == pytest.approx(3.8, abs=0.1)


async def test_alerts_without_a_status_sensor_follow_the_cooldown(detector):
    await detector.setup(
        print_status_sensor=None, run_without_printing=True, cooldown_seconds=300
    )
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(290)
    assert (len(detector.detected), len(detector.critical)) == (1, 1)
    await detector.advance(120)
    assert (len(detector.detected), len(detector.critical)) == (2, 2)


@pytest.mark.parametrize("interval", [5, 10, 15, 30, 60, 120, 125, 300, 3600])
@pytest.mark.parametrize(
    ("options", "score"),
    [
        ({"sensitivity": "high"}, 0.36),
        ({"sensitivity": "normal"}, 0.51),
        ({"sensitivity": "low"}, 0.71),
        (
            {
                "sensitivity": "custom",
                "warning_threshold": 0.1,
                "failure_threshold": 0.15,
            },
            0.16,
        ),
    ],
)
async def test_lasting_failure_is_found_at_every_interval(
    detector, interval, options, score
):
    await detector.setup(detection_interval=interval, **options)
    detector.score(score)
    await detector.advance(interval + 400, step=5 if interval < 3600 else 10)
    assert len(detector.detected) == 1


@pytest.mark.parametrize("interval", [10, 60, 300])
async def test_single_large_box_can_become_critical(detector, interval):
    await detector.setup(detection_interval=interval)
    detector.score(0.9)
    await detector.advance(interval + 500, step=5)
    assert len(detector.critical) == 1


@pytest.mark.parametrize("failure", [0.05, 0.15, 0.3])
async def test_one_bad_snapshot_is_not_enough_for_low_custom_thresholds(
    detector, failure
):
    await detector.setup(
        sensitivity="custom", warning_threshold=0.03, failure_threshold=failure
    )
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(10)
    detector.score(0)
    await detector.advance(120)
    assert detector.detected == []
    assert detector.critical == []


async def test_result_that_arrives_after_the_print_is_ignored(detector, hass):
    await detector.setup()
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(10)
    original = hass.data["elegoo_spaghetti_detection"]["runtime"][
        detector.entry.entry_id
    ]
    predict = original._async_predict

    async def slow_predict(image_url):
        result = await predict(image_url)
        await detector.print_state("complete")
        return result

    original._async_predict = slow_predict
    await detector.tick(10)
    await hass.async_block_till_done()
    assert detector.detected == []
    assert detector.sensor("status") == "waiting_for_print"


@pytest.mark.parametrize(
    ("options", "background"),
    [
        ({}, 0.29),
        ({}, 0.49),
        ({"sensitivity": "high"}, 0.34),
        (
            {
                "sensitivity": "custom",
                "warning_threshold": 0.28,
                "failure_threshold": 0.3,
            },
            0.279,
        ),
    ],
)
async def test_one_bad_snapshot_on_a_busy_background_is_not_enough(
    detector, options, background
):
    await detector.setup(detection_interval=10, **options)
    detector.score(background)
    await detector.advance(400, step=5)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(10)
    detector.score(background)
    await detector.advance(300, step=5)
    assert detector.detected == []
    assert detector.critical == []


async def test_critical_needs_more_snapshots_than_detected(detector):
    await detector.setup(
        sensitivity="custom", warning_threshold=0.28, failure_threshold=0.3
    )
    detector.score(0.279)
    await detector.advance(400, step=5)
    detector.score(0.9, 0.9, 0.9)
    await detector.advance(20)
    assert (len(detector.detected), len(detector.critical)) == (1, 0)
    await detector.advance(10)
    assert len(detector.critical) == 1
