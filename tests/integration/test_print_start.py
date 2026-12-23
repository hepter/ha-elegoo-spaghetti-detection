"""What counts as a new print, and the quiet time after it starts."""

import pytest

BAD = (0.9, 0.9, 0.9)


async def test_start_of_a_print_is_not_checked(detector):
    await detector.setup(state="idle")
    detector.score(*BAD)
    await detector.print_state("homing", "leveling", "printing")
    await detector.advance(295, step=5)
    assert detector.calls == 0
    assert detector.sensor("status") == "warming_up"
    await detector.advance(60, step=5)
    assert len(detector.detected) == 1


async def test_quiet_time_can_be_turned_off(detector):
    await detector.setup(state="idle", startup_grace_seconds=0)
    await detector.print_state("printing")
    detector.score(0)
    await detector.advance(10)
    assert detector.calls == 1


async def test_running_print_is_protected_right_after_a_restart(detector):
    await detector.setup(state="unavailable")
    await detector.print_state("printing")
    detector.score(0)
    await detector.advance(10)
    assert detector.calls == 1


@pytest.mark.parametrize(
    "interruption",
    [
        "unavailable",
        "unknown",
        "loading",
        "auto_feeding",
        "filament_unloading",
        "filament_unload_paused",
        "filament_unload_abnormal",
    ]
)
async def test_interruptions_keep_the_evidence_and_do_not_blind(detector, interruption):
    await detector.setup()
    detector.score(0.9)
    for _ in range(12):
        await detector.advance(10)
        await detector.print_state(interruption, "printing")
    assert len(detector.detected) == 1


async def test_resuming_starts_fresh_without_quiet_time(detector):
    await detector.setup()
    detector.score(*BAD)
    await detector.advance(60)
    assert len(detector.detected) == 1
    await detector.print_state("pausing", "paused", "printing")
    assert detector.sensor("confidence") == "0.0"
    await detector.advance(60)
    assert len(detector.detected) == 2


async def test_next_print_can_alert_again(detector):
    await detector.setup(startup_grace_seconds=0)
    detector.score(*BAD)
    await detector.advance(60)
    await detector.print_state("complete", "printing")
    await detector.advance(60)
    assert len(detector.detected) == 2


async def test_unlisted_end_state_also_allows_the_next_alert(detector):
    await detector.setup()
    detector.score(*BAD)
    await detector.advance(60)
    await detector.print_state("some_vendor_state", "printing")
    await detector.advance(60)
    assert len(detector.detected) == 2


async def test_manual_test_works_during_the_quiet_time(detector):
    await detector.setup(state="idle")
    await detector.print_state("printing")
    detector.score(0.8)
    await detector.press("test_spaghetti_detection")
    assert detector.calls == 1


STATUS = "sensor.printer_print_status"
MACHINE = "sensor.printer_current_status"


async def test_companion_status_does_not_restart_a_running_print(detector, hass):
    hass.states.async_set(STATUS, "printing")
    hass.states.async_set(MACHINE, "printing")
    await detector.setup(print_status_sensor=STATUS)
    detector.score(0.9)
    await detector.advance(30)
    for state in ("idle", "printing"):
        hass.states.async_set(MACHINE, state)
        await hass.async_block_till_done()
    await detector.advance(30)
    assert len(detector.detected) == 1


async def test_quiet_time_starts_when_the_printer_really_prints(detector, hass):
    """The print status can say printing while the machine is still homing."""
    hass.states.async_set(STATUS, "idle")
    hass.states.async_set(MACHINE, "idle")
    await detector.setup(print_status_sensor=STATUS)
    detector.score(0)
    hass.states.async_set(STATUS, "printing")
    hass.states.async_set(MACHINE, "leveling")
    await detector.advance(400, step=5)
    assert detector.sensor("status") == "waiting_for_print"
    hass.states.async_set(MACHINE, "printing")
    await detector.advance(290, step=5)
    assert detector.calls == 0
    assert detector.sensor("status") == "warming_up"
    await detector.advance(30, step=5)
    assert detector.calls >= 1
