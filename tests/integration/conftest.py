"""Fixtures for tests against a real Home Assistant core."""

import asyncio
from datetime import timedelta

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

# Imported here so this package wins over the empty one in the test helpers.
import custom_components.elegoo_spaghetti_detection as integration

DOMAIN = integration.DOMAIN
CAMERA = "camera.printer"
PRINT_STATUS = "sensor.printer_state"
ML_URL = "http://ml.local:3333/p/"


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Allow loading the integration from this repository."""


class Detector:
    """A configured detector with a scripted ML server."""

    def __init__(self, hass, aioclient_mock, freezer) -> None:
        self.hass = hass
        self.ml = aioclient_mock
        self.freezer = freezer
        self.detected = async_capture_events(hass, f"{DOMAIN}_detected")
        self.critical = async_capture_events(hass, f"{DOMAIN}_critical")

    async def setup(self, *, state="printing", **options):
        """Set up one detector, optionally while a print is already running."""
        self.score(0)
        self.hass.states.async_set(
            CAMERA, "idle", {"entity_picture": "/api/camera_proxy/camera.printer?token=x"}
        )
        self.hass.states.async_set(PRINT_STATUS, state)
        self.entry = MockConfigEntry(
            domain=DOMAIN,
            title="Detector",
            data={
                "instance_id": DOMAIN,
                "home_assistant_host": "http://ha.local:8123",
                "obico_host": "http://ml.local:3333",
                "obico_auth_token": "token",
                "camera": CAMERA,
                "print_status_sensor": PRINT_STATUS,
                "detection_interval": 10,
                **options,
            },
        )
        self.entry.add_to_hass(self.hass)
        assert await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()

    def score(self, *boxes) -> None:
        """Let the ML server return these box confidences."""
        self.ml.clear_requests()
        self.ml.get(
            ML_URL,
            json={"detections": [["failure", box, [1, 2, 3, 4]] for box in boxes if box]},
        )

    def fail(self) -> None:
        """Let the ML server fail."""
        self.ml.clear_requests()
        self.ml.get(ML_URL, exc=aiohttp.ClientConnectionError("unreachable"))

    @property
    def calls(self) -> int:
        """Return ML requests since the last score() or fail()."""
        return self.ml.call_count

    async def advance(self, seconds: float, step: float = 1) -> None:
        """Let time pass in small steps so every timer fires in order."""
        passed = 0.0
        while passed < seconds:
            self.freezer.tick(timedelta(seconds=step))
            passed += step
            async_fire_time_changed(self.hass)
            await self.hass.async_block_till_done()

    async def tick(self, seconds: float) -> None:
        """Let time pass without waiting for a check that is held back."""
        self.freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(self.hass)
        await self._settle()

    async def _settle(self) -> None:
        """Let ready tasks run, but do not wait for ones that are held back."""
        for _ in range(50):
            await asyncio.sleep(0)

    async def print_state(self, *states: str) -> None:
        """Move the printer through these states."""
        for state in states:
            self.hass.states.async_set(PRINT_STATUS, state)
            await self.hass.async_block_till_done()

    async def press(self, key: str) -> None:
        """Press one of the detector buttons."""
        await self.hass.services.async_call(
            "button", "press", {"entity_id": f"button.{DOMAIN}_{key}"}, blocking=True
        )
        await self.hass.async_block_till_done()

    async def switch(self, on: bool) -> None:
        """Pause or resume scheduled detection."""
        await self.hass.services.async_call(
            "switch",
            "turn_on" if on else "turn_off",
            {"entity_id": f"switch.{DOMAIN}_detection_enabled"},
            blocking=True,
        )
        await self._settle()

    def sensor(self, key: str) -> str:
        """Return a sensor state."""
        return self.hass.states.get(f"sensor.{DOMAIN}_{key}").state


@pytest.fixture
def detector(hass, aioclient_mock, freezer):
    """Return a detector that is not set up yet."""
    return Detector(hass, aioclient_mock, freezer)
