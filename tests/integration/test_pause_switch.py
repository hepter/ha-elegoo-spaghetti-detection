"""The switch that pauses scheduled detection."""

import asyncio

import pytest

from custom_components.elegoo_spaghetti_detection import runtime

SWITCH = "switch.elegoo_spaghetti_detection_detection_enabled"


async def test_pausing_stops_checks_and_resuming_restarts_them(detector):
    await detector.setup()
    await detector.switch(False)
    detector.score(0)
    await detector.advance(60)
    assert detector.calls == 0
    assert detector.sensor("status") == "paused"
    await detector.switch(True)
    await detector.advance(10)
    assert detector.calls == 1


async def test_forced_service_call_works_while_paused(detector, hass):
    await detector.setup()
    await detector.switch(False)
    detector.score(0)
    for force, expected in ((False, 0), (True, 1)):
        await hass.services.async_call(
            "elegoo_spaghetti_detection",
            "run_detection",
            {"detector": "elegoo_spaghetti_detection", "force": force},
            blocking=True,
            return_response=True,
        )
        assert detector.calls == expected


async def test_status_stays_paused_when_a_print_starts(detector):
    await detector.setup(state="idle")
    await detector.switch(False)
    await detector.print_state("printing")
    assert detector.sensor("status") == "paused"


async def test_status_stays_paused_after_a_reset(detector):
    await detector.setup()
    await detector.switch(False)
    await detector.press("reset_detection_state")
    assert detector.sensor("status") == "paused"


async def test_status_stays_paused_after_a_manual_test(detector):
    await detector.setup()
    await detector.switch(False)
    detector.score(0)
    await detector.press("test_spaghetti_detection")
    assert detector.calls == 1
    assert detector.sensor("status") == "paused"


async def test_choice_is_stored_and_survives_a_reload(detector, hass):
    await detector.setup()
    await detector.switch(False)
    assert detector.entry.data["scheduled_detection_enabled"] is False
    assert await hass.config_entries.async_reload(detector.entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "off"
    detector.score(0)
    await detector.advance(60)
    assert detector.calls == 0
    await detector.switch(True)
    assert detector.entry.data["scheduled_detection_enabled"] is True


@pytest.mark.parametrize("resume", [False, True])
async def test_pausing_drops_a_check_that_waits_for_the_ml_server(
    detector, hass, resume
):
    """Another detector is using the ML server while this one is paused."""
    await detector.setup()
    detector.score(0.9, 0.9, 0.9)
    async with hass.data["elegoo_spaghetti_detection"]["ml_lock"]:
        await detector.tick(10)
        assert detector.sensor("status") == "checking"
        await detector.switch(False)
        assert detector.sensor("status") == "paused"
        if resume:
            await detector.switch(True)
    await hass.async_block_till_done()
    assert detector.calls == 0
    await detector.press("test_spaghetti_detection")
    assert detector.calls == 1


async def test_unloading_drops_a_waiting_check(detector, hass):
    await detector.setup()
    detector.score(0)
    async with hass.data["elegoo_spaghetti_detection"]["ml_lock"]:
        await detector.tick(10)
        assert await hass.config_entries.async_unload(detector.entry.entry_id)
    await hass.async_block_till_done()
    assert detector.calls == 0


class SlowLight:
    """A light whose services can be held back."""

    def __init__(self, hass) -> None:
        self.hass = hass
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []
        self.hold = None
        for service in ("turn_on", "turn_off"):
            hass.services.async_register("light", service, self._handle)
        hass.states.async_set("light.chamber", "off")

    async def _handle(self, call):
        self.calls.append(call.service)
        if self.hold == call.service:
            self.waiting.set()
            await self.release.wait()
        self.hass.states.async_set("light.chamber", call.service.removeprefix("turn_"))


LIGHT = {"chamber_light": "light.chamber", "light_settle_seconds": 0}


async def test_slow_light_is_turned_off_again(detector, hass, monkeypatch):
    """It did not answer in time, so its state still says off."""
    monkeypatch.setattr(runtime, "LIGHT_TIMEOUT", 0)
    calls = []

    async def handle(call):
        calls.append(call.service)
        await asyncio.sleep(0)

    for service in ("turn_on", "turn_off"):
        hass.services.async_register("light", service, handle)
    hass.states.async_set("light.chamber", "off")
    await detector.setup(**LIGHT)
    detector.score(0)
    await detector.advance(10)
    assert detector.calls == 1
    assert calls == ["turn_on", "turn_off"]


async def test_pausing_while_the_light_turns_on_skips_the_snapshot(detector, hass):
    light = SlowLight(hass)
    light.hold = "turn_on"
    await detector.setup(**LIGHT)
    detector.score(0)
    await detector.tick(10)
    assert light.waiting.is_set()
    await detector.switch(False)
    await hass.async_block_till_done()
    assert detector.calls == 0
    assert light.calls == ["turn_on", "turn_off"]


async def test_pausing_while_the_light_turns_off_does_not_block_later_checks(
    detector, hass
):
    light = SlowLight(hass)
    light.hold = "turn_off"
    await detector.setup(**LIGHT)
    detector.score(0)
    await detector.tick(10)
    assert light.waiting.is_set()
    await detector.switch(False)
    light.release.set()
    await hass.async_block_till_done()
    assert hass.states.get("light.chamber").state == "off"
    await detector.switch(True)
    await detector.advance(10)
    assert detector.calls == 2
