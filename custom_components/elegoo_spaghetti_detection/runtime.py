"""Runtime detection logic for Elegoo spaghetti detection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from math import ceil
import re
from typing import Any

import aiohttp
from homeassistant.components.camera import async_get_image
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_CONFIDENCE,
    ATTR_DETECTED,
    ATTR_DETECTIONS,
    ATTR_IMAGE_URL,
    ATTR_LAST_ERROR,
    ATTR_LAST_RUN,
    ATTR_NEXT_RUN,
    ATTR_RAW_SCORE,
    ATTR_STATUS,
    CONF_ACTIVE_PRINT_STATES,
    CONF_CAMERA,
    CONF_CHAMBER_LIGHT,
    CONF_COOLDOWN_SECONDS,
    CONF_DETECTION_INTERVAL,
    CONF_ENABLED,
    CONF_FAILURE_THRESHOLD,
    CONF_HOME_ASSISTANT_HOST,
    CONF_INSTANCE_ID,
    CONF_LIGHT_CONTROL_MODE,
    CONF_LIGHT_SETTLE_SECONDS,
    CONF_OBICO_AUTH_TOKEN,
    CONF_OBICO_HOST,
    CONF_PRINT_STATUS_SENSOR,
    CONF_RUN_WITHOUT_PRINTING,
    CONF_SENSITIVITY,
    CONF_SNAPSHOT_URL,
    CONF_STARTUP_GRACE_SECONDS,
    CONF_TIMELAPSE,
    CONF_WARNING_THRESHOLD,
    CONFIRMATION_INTERVAL,
    DEFAULT_ACTIVE_PRINT_STATES,
    DEFAULT_COOLDOWN_SECONDS,
    DEFAULT_DETECTION_INTERVAL,
    DEFAULT_FAILURE_THRESHOLD,
    DEFAULT_LIGHT_CONTROL_MODE,
    DEFAULT_LIGHT_SETTLE_SECONDS,
    DEFAULT_SENSITIVITY,
    DEFAULT_STARTUP_GRACE_SECONDS,
    DEFAULT_WARNING_THRESHOLD,
    DOMAIN,
    EVENT_DETECTION_RESULT,
    EVENT_SPAGHETTI_CRITICAL,
    EVENT_SPAGHETTI_DETECTED,
    LIGHT_CONTROL_LEAVE_ON,
    LIGHT_CONTROL_OFF,
    LIGHT_CONTROL_RESTORE,
    MAX_ERROR_DELAY,
    PRINT_ENDED_STATES,
    PRINT_INTERRUPTED_STATES,
    RUNTIME_ML_LOCK,
    SENSITIVITY_THRESHOLDS,
)
from .http import PictureStore, picture_type
from .scoring import (
    CRITICAL_FACTOR,
    CRITICAL_SNAPSHOTS,
    DETECTED_SNAPSHOTS,
    CloserLook,
    SmoothedScore,
)
from .timelapse import TimelapseRecorder, get_recorder

LOGGER = logging.getLogger(__name__)

# A light that does not answer must not stop detection.
LIGHT_TIMEOUT = 10
MAX_PICTURE_BYTES = 20 * 1024 * 1024
# How long the ML server reads the camera itself when Home Assistant cannot.
DIRECT_CAMERA_TIME = timedelta(minutes=5)
# A threshold of zero would match a picture without any failure.
MIN_THRESHOLD = 0.01


def _parse_states(value: str | None) -> set[str]:
    """Parse a comma-separated list of states."""
    if not value:
        value = DEFAULT_ACTIVE_PRINT_STATES
    return {item.strip().lower() for item in value.split(",") if item.strip()}


def _normalize_state(value: Any) -> str:
    """Normalize a Home Assistant state string for comparisons."""
    return str(value).strip().lower()


def _score_detections(result: dict[str, Any]) -> tuple[float, int]:
    """Return the summed box confidences and the number of boxes."""
    score = 0.0
    detections = result.get("detections") or []
    for detection in detections:
        try:
            score += float(detection[1])
        except (TypeError, ValueError, IndexError):
            continue
    return max(0.0, score), len(detections)


class SpaghettiDetectorRuntime:
    """Manage one camera/detector target."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.data = {**entry.data, **entry.options}
        self.detector_id: str = self.data[CONF_INSTANCE_ID]
        self.name = entry.title
        self.listeners: list[Callable[[], None]] = []
        self.unsubscribers: list[CALLBACK_TYPE] = []

        self.enabled: bool = entry.data.get(CONF_ENABLED, True)
        self.running = False
        self._scheduled_run: asyncio.Task[dict[str, Any]] | None = None
        self._light_turn_off: asyncio.Task[None] | None = None
        self.status = "idle" if self.enabled else "paused"
        self.printer_state: str | None = None
        self.confidence = 0.0
        self.raw_score = 0.0
        self.detection_count = 0
        self.detected = False
        self.warning = False
        self.last_run: datetime | None = None
        self.last_detected: datetime | None = None
        self.next_run: datetime | None = None
        self.last_error: str | None = None
        self.last_image_url: str | None = None
        self.last_result: dict[str, Any] = {"detections": []}
        self.lifetime_frames = 0
        self.detected_event_sent_for_active_period = False
        self.critical_event_sent_for_active_period = False
        self.last_critical: datetime | None = None

        self.timelapse: TimelapseRecorder | None = None
        if self.data.get(CONF_TIMELAPSE) and self.data.get(CONF_PRINT_STATUS_SENSOR):
            self.timelapse = get_recorder(hass, self.detector_id)
        self.pictures = PictureStore(hass, entry.entry_id)
        self._warned_about_format = False
        self._direct_camera_until: datetime | None = None
        self._last_frame: datetime | None = None

        self._score = SmoothedScore()
        self._closer_look = CloserLook()
        self._cancel_confirmation: CALLBACK_TYPE | None = None
        self._errors_in_a_row = 0
        self._retry_at: datetime | None = None
        self._next_interval = dt_util.utcnow() + self.detection_interval
        self._last_request: datetime | None = None
        self._new_print = False
        self._quiet_until: datetime | None = None
        self._inactive_states: set[str] = set()

    @property
    def active_states(self) -> set[str]:
        """Return states that mean the printer is actively printing."""
        return _parse_states(self.data.get(CONF_ACTIVE_PRINT_STATES))

    @property
    def warning_threshold(self) -> float:
        """Return warning threshold for this detector."""
        sensitivity = self.data.get(CONF_SENSITIVITY, DEFAULT_SENSITIVITY)
        default_warning, _ = SENSITIVITY_THRESHOLDS.get(
            sensitivity,
            SENSITIVITY_THRESHOLDS[DEFAULT_SENSITIVITY],
        )
        if sensitivity != "custom":
            return float(default_warning)
        return max(
            MIN_THRESHOLD, float(self.data.get(CONF_WARNING_THRESHOLD, default_warning))
        )

    @property
    def failure_threshold(self) -> float:
        """Return failure threshold for this detector."""
        sensitivity = self.data.get(CONF_SENSITIVITY, DEFAULT_SENSITIVITY)
        _, default_failure = SENSITIVITY_THRESHOLDS.get(
            sensitivity,
            SENSITIVITY_THRESHOLDS[DEFAULT_SENSITIVITY],
        )
        if sensitivity != "custom":
            return float(default_failure)
        return max(
            MIN_THRESHOLD, float(self.data.get(CONF_FAILURE_THRESHOLD, default_failure))
        )

    @property
    def cooldown(self) -> timedelta:
        """Return notification/action cooldown."""
        return timedelta(
            seconds=int(self.data.get(CONF_COOLDOWN_SECONDS, DEFAULT_COOLDOWN_SECONDS))
        )

    @property
    def detection_interval(self) -> timedelta:
        """Return scheduled detection interval."""
        return timedelta(
            seconds=int(
                self.data.get(CONF_DETECTION_INTERVAL, DEFAULT_DETECTION_INTERVAL)
            )
        )

    @property
    def startup_grace(self) -> timedelta:
        """Return how long the start of a print is left unchecked."""
        return timedelta(
            seconds=int(
                self.data.get(CONF_STARTUP_GRACE_SECONDS, DEFAULT_STARTUP_GRACE_SECONDS)
            )
        )

    @property
    def light_control_mode(self) -> str:
        """Return how the detector should manage the configured light."""
        mode = self.data.get(CONF_LIGHT_CONTROL_MODE, DEFAULT_LIGHT_CONTROL_MODE)
        if mode in {LIGHT_CONTROL_OFF, LIGHT_CONTROL_LEAVE_ON, LIGHT_CONTROL_RESTORE}:
            return mode
        return DEFAULT_LIGHT_CONTROL_MODE

    @property
    def light_settle_seconds(self) -> int:
        """Return seconds to wait after turning on a light before snapshot."""
        try:
            seconds = int(
                float(
                    self.data.get(
                        CONF_LIGHT_SETTLE_SECONDS,
                        DEFAULT_LIGHT_SETTLE_SECONDS,
                    )
                )
            )
        except (TypeError, ValueError):
            seconds = DEFAULT_LIGHT_SETTLE_SECONDS
        return max(0, seconds)

    async def async_setup(self) -> None:
        """Start scheduled detection."""
        if self.timelapse is not None:
            state = self.hass.states.get(self.data[CONF_PRINT_STATUS_SENSOR])
            if state and _normalize_state(state.state) in PRINT_ENDED_STATES:
                # The print ended while Home Assistant was not running.
                self._finish_timelapse()
            else:
                self.hass.async_create_background_task(
                    self.timelapse.async_create_videos(), f"{DOMAIN} timelapse"
                )
        interval = self.detection_interval
        self.next_run = self._next_interval = dt_util.utcnow() + interval
        self.unsubscribers.append(
            async_track_time_interval(
                self.hass,
                self._async_interval_update,
                interval,
            )
        )

        if status_entity := self.data.get(CONF_PRINT_STATUS_SENSOR):
            status_entities = [status_entity]
            if guard_entity := self._inferred_guard_entity(status_entity):
                status_entities.append(guard_entity)
            self.unsubscribers.append(
                async_track_state_change_event(
                    self.hass,
                    status_entities,
                    self._async_status_changed,
                )
            )

    async def async_unload(self) -> None:
        """Stop scheduled detection."""
        self._stop_confirmations()
        self._cancel_scheduled_run()
        for unsubscribe in self.unsubscribers:
            unsubscribe()
        self.unsubscribers.clear()
        self.listeners.clear()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Add a listener for runtime state changes."""
        self.listeners.append(listener)

        @callback
        def remove_listener() -> None:
            self.listeners.remove(listener)

        return remove_listener

    @callback
    def _notify_listeners(self) -> None:
        """Notify entities that runtime state changed."""
        for listener in list(self.listeners):
            listener()

    async def _async_interval_update(self, now: datetime) -> None:
        """Run detection on interval if the target is active."""
        self._next_interval = now + self.detection_interval
        if self._cancel_confirmation is not None:
            # A quick extra check comes first.
            return
        self.next_run = self._next_regular_run()
        self._notify_listeners()
        blocked_until = self._blocked_until()
        if self.running or (blocked_until is not None and now < blocked_until):
            return
        if self._should_run_scheduled():
            await self.async_run_detection(manual=False)

    def _blocked_until(self) -> datetime | None:
        """Return until when regular checks are skipped.

        That is after repeated errors, or when a quick extra check was just made.
        """
        gap = timedelta(seconds=CONFIRMATION_INTERVAL)
        blocks = [self._retry_at] if self._retry_at is not None else []
        if self._last_request is not None and self.detection_interval > gap:
            blocks.append(self._last_request + gap)
        return max(blocks, default=None)

    def _next_regular_run(self) -> datetime:
        """Return the next interval that is not skipped."""
        run = self._next_interval
        blocked_until = self._blocked_until()
        if blocked_until is not None and run < blocked_until:
            run += self.detection_interval * ceil(
                (blocked_until - run) / self.detection_interval
            )
        return run

    async def _async_confirm(self, now: datetime) -> None:
        """Take a closer look after a suspicious snapshot."""
        self._cancel_confirmation = None
        self.next_run = self._next_regular_run()
        frames = self.lifetime_frames
        if not self.running:
            await self.async_run_detection(manual=False)
        if self.lifetime_frames == frames:
            # An error or a lost connection must not end the closer look.
            self._schedule_confirmation()

    @callback
    def _plan_confirmations(self, frame_score: float, started_over: bool) -> None:
        """Decide whether a snapshot needs a closer look.

        Once the failure is reported, only a picture at the critical level does.
        """
        suspicious_level = self.failure_threshold
        clear_level = self.warning_threshold
        if not self._can_fire_detected_event(manual=False):
            suspicious_level *= CRITICAL_FACTOR
            clear_level = suspicious_level
        self._closer_look.add(
            suspicious=frame_score >= suspicious_level,
            clear=frame_score < clear_level,
            started_over=started_over,
            now=dt_util.utcnow(),
        )
        self.next_run = self._next_regular_run()
        self._schedule_confirmation()

    @callback
    def _schedule_confirmation(self) -> None:
        """Check again soon instead of waiting for a long interval."""
        if (
            self._cancel_confirmation is not None
            or not self._closer_look.wants_check(dt_util.utcnow())
            or not self._can_fire_critical_event()
            or self.detection_interval.total_seconds() <= CONFIRMATION_INTERVAL
            # Continues with the next status change.
            or (self.data.get(CONF_PRINT_STATUS_SENSOR) and not self._is_printing())
        ):
            return
        delay = float(CONFIRMATION_INTERVAL)
        if self._retry_at is not None:
            delay = max(delay, (self._retry_at - dt_util.utcnow()).total_seconds())
        self.next_run = dt_util.utcnow() + timedelta(seconds=delay)
        self._cancel_confirmation = async_call_later(
            self.hass, delay, self._async_confirm
        )

    @callback
    def _stop_confirmations(self) -> None:
        """Cancel a pending extra check."""
        self._closer_look.reset()
        if self._cancel_confirmation is not None:
            self._cancel_confirmation()
            self._cancel_confirmation = None
            self.next_run = self._next_regular_run()

    @callback
    def _async_status_changed(self, event) -> None:
        """Reset state when a print starts or resumes.

        Losing the connection or changing filament in the middle of a print keeps
        the evidence. Only a print that follows an ended one gets the quiet time,
        so detection is never held back while a print is already running. The
        companion status only delays the quiet time until the machine is ready.
        """
        if event.data["entity_id"] == self.data.get(CONF_PRINT_STATUS_SENSOR):
            self._track_print(event.data.get("old_state"), event.data.get("new_state"))
        if self._new_print and self._is_printing():
            self._new_print = False
            self._quiet_until = dt_util.utcnow() + self.startup_grace
        if not self.running:
            self._schedule_confirmation()
            self._notify_listeners()

    @callback
    def _track_print(self, old_state: State | None, new_state: State | None) -> None:
        """Find out whether a print started, resumed or was only interrupted."""
        if new_state is None:
            return
        for state in (old_state, new_state):
            if state is not None:
                self._inactive_states.add(_normalize_state(state.state))
        self._inactive_states -= self.active_states
        if _normalize_state(new_state.state) in PRINT_ENDED_STATES:
            self._finish_timelapse()
        if _normalize_state(new_state.state) not in self.active_states:
            return

        inactive_states, self._inactive_states = self._inactive_states, set()
        if inactive_states <= PRINT_INTERRUPTED_STATES:
            return
        self.reset()
        self._quiet_until = None
        self._new_print = bool(inactive_states & PRINT_ENDED_STATES)
        if self._new_print:
            # Frames can be left over when the end of a print was missed.
            self._finish_timelapse()

    @callback
    def _finish_timelapse(self) -> None:
        """Create the video without holding anything up."""
        if self.timelapse is not None:
            self.hass.async_create_background_task(
                self.timelapse.async_finish(), f"{DOMAIN} timelapse"
            )

    def _is_printing(self) -> bool:
        """Return if the print status and its companion are active."""
        status_entity = self.data[CONF_PRINT_STATUS_SENSOR]
        status = self.hass.states.get(status_entity)
        if status is None or _normalize_state(status.state) not in self.active_states:
            return False
        guard_entity = self._inferred_guard_entity(status_entity)
        guard = self.hass.states.get(guard_entity) if guard_entity else None
        return guard is None or _normalize_state(guard.state) in self.active_states

    def _should_run_scheduled(self) -> bool:
        """Return if scheduled detection should run."""
        if not self.enabled:
            return False
        status_entity = self.data.get(CONF_PRINT_STATUS_SENSOR)
        if not status_entity:
            self.printer_state = None
            if bool(self.data.get(CONF_RUN_WITHOUT_PRINTING, False)):
                return True
            self.status = "waiting_for_print"
            self._notify_listeners()
            return False

        state = self.hass.states.get(status_entity)
        if state is None:
            self.status = "status_unavailable"
            self.printer_state = None
            self._notify_listeners()
            return False

        self.printer_state = str(state.state)
        normalized_state = _normalize_state(state.state)
        if normalized_state not in self.active_states:
            self.status = (
                "status_unavailable"
                if normalized_state in {"unknown", "unavailable"}
                else "waiting_for_print"
            )
            self._notify_listeners()
            return False

        if not self._passes_inferred_guard_sensor(status_entity):
            if self.status != "status_unavailable":
                self.status = "waiting_for_print"
            self._notify_listeners()
            return False

        if self._quiet_until is not None:
            if dt_util.utcnow() < self._quiet_until:
                self.status = "warming_up"
                self._notify_listeners()
                return False
            self._quiet_until = None

        self._notify_listeners()
        return True

    def _passes_inferred_guard_sensor(self, status_entity: str) -> bool:
        """Return false when an inferred companion status says not active."""
        guard_entity = self._inferred_guard_entity(status_entity)
        if guard_entity is None:
            return True

        state = self.hass.states.get(guard_entity)
        if state is None:
            return True

        self.printer_state = f"{self.printer_state}; {guard_entity}={state.state}"
        normalized_state = _normalize_state(state.state)
        if normalized_state in {"unknown", "unavailable"}:
            self.status = "status_unavailable"
            return False
        return normalized_state in self.active_states

    def _inferred_guard_entity(self, status_entity: str) -> str | None:
        """Infer an Elegoo companion current-status sensor when available."""
        suffix = "_print_status"
        if not status_entity.endswith(suffix):
            return None
        candidate = f"{status_entity[: -len(suffix)]}_current_status"
        if candidate == status_entity:
            return None
        return candidate

    def reset(self) -> None:
        """Reset detection state."""
        self.status = "idle" if self.enabled else "paused"
        self.confidence = 0.0
        self.raw_score = 0.0
        self.detection_count = 0
        self.detected = False
        self.warning = False
        self.last_detected = None
        self.last_error = None
        self.last_result = {"detections": []}
        self.lifetime_frames = 0
        self.detected_event_sent_for_active_period = False
        self.critical_event_sent_for_active_period = False
        self.last_critical = None
        self._score.reset()
        self._stop_confirmations()
        # A picture of the previous print must not count for the next one.
        self._cancel_scheduled_run()
        self._notify_listeners()

    def set_enabled(self, enabled: bool) -> None:
        """Enable or pause scheduled detection and remember the choice."""
        if self.enabled == enabled:
            return
        self.enabled = enabled
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_ENABLED: enabled}
        )
        if not enabled:
            self._cancel_scheduled_run()
            self._stop_confirmations()
            self.status = "paused"
        elif self.status == "paused":
            self.status = "idle"
        self._notify_listeners()

    @callback
    def _cancel_scheduled_run(self) -> None:
        """Abort a scheduled run, wherever it is waiting."""
        if self._scheduled_run is not None:
            self._scheduled_run.cancel()
            self._scheduled_run = None

    async def async_run_detection(self, *, manual: bool) -> dict[str, Any]:
        """Run one detection request."""
        if self.running or self._scheduled_run is not None:
            self.status = "busy"
            self._notify_listeners()
            return self._service_result()

        if manual:
            result = await self._async_detect(manual=True)
            # A status change during the test could not continue the quick checks.
            self._schedule_confirmation()
            return result

        if not self._should_run_scheduled():
            return self._service_result()

        # Runs in its own task, so pausing can abort it without cancelling the caller.
        run = self.hass.async_create_task(
            self._async_detect(manual=False),
            f"{DOMAIN} scheduled detection",
            eager_start=False,
        )
        self._scheduled_run = run
        try:
            await asyncio.wait({run})
        except asyncio.CancelledError:
            run.cancel()
            raise
        finally:
            if self._scheduled_run is run:
                self._scheduled_run = None
        return self._service_result() if run.cancelled() else run.result()

    async def _async_detect(self, *, manual: bool) -> dict[str, Any]:
        """Take a snapshot, send it to the ML server and publish the result."""
        self.running = True
        self.status = "checking"
        self.last_run = dt_util.utcnow()
        self.last_error = None
        self._notify_listeners()

        restore_light: str | None = None
        try:
            restore_light = await self._async_prepare_light()
            if not manual and not self._should_run_scheduled():
                return self._service_result()

            image_url = await self._async_image_url(manual)
            if not image_url:
                self._set_error("camera_image_unavailable")
                return self._service_result()

            self.last_image_url = image_url

            try:
                ml_lock = self.hass.data[DOMAIN][RUNTIME_ML_LOCK]
                async with ml_lock:
                    if not manual:
                        self._last_request = dt_util.utcnow()
                        self._closer_look.count_request()
                    result = await self._async_predict(image_url)
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                # ValueError: the answer was not valid JSON.
                self._set_error(_error_text(err))
                if self.timelapse is not None:
                    # Maybe the ML server cannot reach Home Assistant, or not the camera.
                    # Try the other way next time.
                    self._direct_camera_until = (
                        dt_util.utcnow() + DIRECT_CAMERA_TIME
                        if self.pictures.is_link(image_url)
                        else None
                    )
                LOGGER.warning(
                    "Obico ML request failed for %s: %s",
                    self.detector_id,
                    self.last_error,
                )
                return self._service_result()

            if not manual and not self._should_run_scheduled():
                # The print ended or lost its status while the picture was checked.
                return self._service_result()

            self.last_result = result
            self._errors_in_a_row = 0
            self._retry_at = None
            frame_score, self.detection_count = _score_detections(result)
            self.raw_score = min(1.0, frame_score)
            started_over = False
            if manual:
                # A manual test judges the current picture on its own.
                score = self.raw_score
            else:
                started_over = self._score.add(
                    frame_score,
                    warning_threshold=self.warning_threshold,
                    failure_threshold=self.failure_threshold,
                    now=dt_util.utcnow(),
                )
                score = self._score.value
            self.confidence = min(1.0, score)
            if manual:
                self.warning = score >= self.warning_threshold
                self.detected = score >= self.failure_threshold
            else:
                self.warning = self._score.reaches(self.warning_threshold)
                self.detected = self._score.reaches(
                    self.failure_threshold, DETECTED_SNAPSHOTS
                )
            self.status = (
                "detected" if self.detected else "warning" if self.warning else "clear"
            )
            self.lifetime_frames += 1

            self._fire_result_event(manual)
            if self.detected and self._can_fire_detected_event(manual):
                self.last_detected = dt_util.utcnow()
                if not manual and self.data.get(CONF_PRINT_STATUS_SENSOR):
                    self.detected_event_sent_for_active_period = True
                self._fire_detected_event(manual)
            if not manual:
                if (
                    self._score.reaches(
                        self.failure_threshold * CRITICAL_FACTOR, CRITICAL_SNAPSHOTS
                    )
                    and self._can_fire_critical_event()
                ):
                    self.last_critical = dt_util.utcnow()
                    self.critical_event_sent_for_active_period = True
                    self._fire_critical_event()
                self._plan_confirmations(frame_score, started_over)

            self._notify_listeners()
            return self._service_result()
        finally:
            try:
                if restore_light is not None:
                    # Also when it still looks off: a slow light may turn on late.
                    await asyncio.wait({self._start_light_turn_off(restore_light)})
            finally:
                self.running = False
                if not self.enabled:
                    self.status = "paused"
                    self._notify_listeners()

    async def _async_predict(self, image_url: str) -> dict[str, Any]:
        """Call the Obico ML API."""
        session = async_get_clientsession(self.hass)
        async with session.get(
            f"{self.data[CONF_OBICO_HOST].rstrip('/')}/p/",
            params={"img": image_url},
            headers={"Authorization": f"Bearer {self.data[CONF_OBICO_AUTH_TOKEN]}"},
            timeout=aiohttp.ClientTimeout(total=60),
        ) as response:
            if response.status >= 400:
                error_message = await _response_error_message(response)
                raise aiohttp.ClientResponseError(
                    response.request_info,
                    response.history,
                    status=response.status,
                    message=error_message,
                    headers=response.headers,
                )
            response.raise_for_status()
            result = await response.json()
            if not isinstance(result, dict):
                return {"detections": []}
            return result

    async def _async_prepare_light(self) -> str | None:
        """Prepare the configured light before detection.

        Returns the entity ID to restore when the integration turned an off
        light on and the selected mode wants the previous state restored.
        """
        if self.light_control_mode == LIGHT_CONTROL_OFF:
            return None

        light_entity = self.data.get(CONF_CHAMBER_LIGHT)
        if not light_entity:
            return None
        if self._light_turn_off is not None:
            # Left over from a cancelled run. It must not darken this snapshot.
            await asyncio.wait({self._light_turn_off})
        state = self.hass.states.get(light_entity)
        if state is None or _normalize_state(state.state) != "off":
            return None

        restore_light = (
            light_entity if self.light_control_mode == LIGHT_CONTROL_RESTORE else None
        )

        try:
            async with asyncio.timeout(LIGHT_TIMEOUT):
                await self.hass.services.async_call(
                    "light",
                    "turn_on",
                    {"entity_id": light_entity},
                    blocking=True,
                )
            if self.light_settle_seconds:
                await asyncio.sleep(self.light_settle_seconds)
        except HomeAssistantError as err:
            LOGGER.warning("Could not turn on light %s: %s", light_entity, err)
            return None
        except TimeoutError:
            LOGGER.warning("Light %s did not answer in time", light_entity)
        except asyncio.CancelledError:
            if restore_light is not None:
                self._start_light_turn_off(restore_light)
            raise

        return restore_light

    @callback
    def _start_light_turn_off(self, light_entity: str) -> asyncio.Task[None]:
        """Turn off the light in a task that outlives a cancelled run."""
        self._light_turn_off = self.hass.async_create_task(
            self._async_turn_off_light(light_entity)
        )
        return self._light_turn_off

    async def _async_turn_off_light(self, light_entity: str) -> None:
        """Turn off the light."""
        try:
            async with asyncio.timeout(LIGHT_TIMEOUT):
                await self.hass.services.async_call(
                    "light",
                    "turn_off",
                    {"entity_id": light_entity},
                    blocking=True,
                )
        except HomeAssistantError as err:
            LOGGER.warning("Could not restore light %s: %s", light_entity, err)
        except TimeoutError:
            LOGGER.warning("Light %s did not answer in time", light_entity)

    async def _async_image_url(self, manual: bool) -> str | None:
        """Return the URL the ML server fetches.

        With a timelapse, Home Assistant takes the picture once and passes the same
        one on, so the camera is not used twice. Detection must not depend on that:
        some cameras can only be reached by the ML server.
        """
        now = dt_util.utcnow()
        if self.timelapse is None or (
            self._direct_camera_until is not None and now < self._direct_camera_until
        ):
            return self._build_image_url()
        try:
            picture = await self._async_take_picture()
        except (HomeAssistantError, aiohttp.ClientError, TimeoutError) as err:
            LOGGER.log(
                logging.WARNING if self._direct_camera_until is None else logging.DEBUG,
                "Could not take a picture for the timelapse of %s, the ML server reads "
                "the camera itself for now: %s",
                self.name,
                _error_text(err),
            )
            self._direct_camera_until = now + DIRECT_CAMERA_TIME
            return self._build_image_url()
        content_type = picture_type(picture)
        if content_type != "image/jpeg" and not self._warned_about_format:
            self._warned_about_format = True
            LOGGER.warning(
                "The camera of %s does not return JPEG pictures, so there is no "
                "timelapse",
                self.name,
            )
        if content_type is None:
            return self._build_image_url()
        # Extra checks would slow the video down, so keep to the regular interval.
        if (not manual and content_type == "image/jpeg" and self._is_printing()) and (
            self._last_frame is None
            or now - self._last_frame >= self.detection_interval * 0.9
        ):
            self._last_frame = now
            self.timelapse.offer_frame(picture)
        if self._direct_camera_until is not None:
            LOGGER.info("The timelapse of %s continues", self.name)
            self._direct_camera_until = None
        path = self.pictures.add(picture)
        return f"{self.data[CONF_HOME_ASSISTANT_HOST].rstrip('/')}{path}"

    async def _async_take_picture(self) -> bytes:
        """Read one picture from the snapshot URL or the camera."""
        if snapshot_url := self.data.get(CONF_SNAPSHOT_URL):
            async with async_get_clientsession(self.hass).get(
                snapshot_url, timeout=aiohttp.ClientTimeout(total=20)
            ) as response:
                response.raise_for_status()
                picture = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    picture.extend(chunk)
                    if len(picture) > MAX_PICTURE_BYTES:
                        raise HomeAssistantError("The snapshot is too large")
                return bytes(picture)
        image = await async_get_image(self.hass, self.data[CONF_CAMERA], timeout=20)
        if len(image.content) > MAX_PICTURE_BYTES:
            raise HomeAssistantError("The snapshot is too large")
        return image.content

    def _build_image_url(self) -> str | None:
        """Build a snapshot URL for the configured camera."""
        if snapshot_url := self.data.get(CONF_SNAPSHOT_URL):
            return snapshot_url

        camera_entity = self.data.get(CONF_CAMERA)
        state = self.hass.states.get(camera_entity)
        if state is None:
            return None
        entity_picture = state.attributes.get("entity_picture")
        if not entity_picture:
            return None
        return f"{self.data[CONF_HOME_ASSISTANT_HOST].rstrip('/')}{entity_picture}"

    def _cooldown_elapsed(self) -> bool:
        """Return whether a detected event can be fired."""
        if self.last_detected is None:
            return True
        return dt_util.utcnow() - self.last_detected >= self.cooldown

    def _can_fire_detected_event(self, manual: bool) -> bool:
        """Return whether the detected event should be emitted."""
        if not manual and self.data.get(CONF_PRINT_STATUS_SENSOR):
            return not self.detected_event_sent_for_active_period
        return self._cooldown_elapsed()

    def _can_fire_critical_event(self) -> bool:
        """Return whether the critical event should be emitted."""
        if self.data.get(CONF_PRINT_STATUS_SENSOR):
            return not self.critical_event_sent_for_active_period
        return (
            self.last_critical is None
            or dt_util.utcnow() - self.last_critical >= self.cooldown
        )

    def _event_data(self, manual: bool) -> dict[str, Any]:
        """Return event payload."""
        return {
            "config_entry": self.entry.entry_id,
            "detector": self.detector_id,
            "name": self.name,
            "camera": self.data.get(CONF_CAMERA),
            "manual": manual,
            "printer_state": self.printer_state,
            ATTR_CONFIDENCE: self.confidence,
            ATTR_RAW_SCORE: self.raw_score,
            ATTR_DETECTED: self.detected,
            ATTR_DETECTIONS: self.detection_count,
            ATTR_IMAGE_URL: self.last_image_url,
            ATTR_LAST_ERROR: self.last_error,
            ATTR_LAST_RUN: self.last_run.isoformat() if self.last_run else None,
            ATTR_NEXT_RUN: self.next_run.isoformat() if self.next_run else None,
            ATTR_STATUS: self.status,
        }

    def _fire_result_event(self, manual: bool) -> None:
        """Fire an event for every detection result."""
        self.hass.bus.async_fire(EVENT_DETECTION_RESULT, self._event_data(manual))

    def _fire_detected_event(self, manual: bool) -> None:
        """Fire an event when spaghetti is detected."""
        self.pictures.keep_latest()
        self.hass.bus.async_fire(EVENT_SPAGHETTI_DETECTED, self._event_data(manual))

    def _fire_critical_event(self) -> None:
        """Fire an event when a detected failure is certain enough to act on."""
        self.pictures.keep_latest()
        self.hass.bus.async_fire(EVENT_SPAGHETTI_CRITICAL, self._event_data(False))

    def _service_result(self) -> dict[str, Any]:
        """Return service response payload."""
        return {
            "result": self.last_result,
            ATTR_CONFIDENCE: self.confidence,
            ATTR_RAW_SCORE: self.raw_score,
            ATTR_DETECTED: self.detected,
            ATTR_DETECTIONS: self.detection_count,
            ATTR_IMAGE_URL: self.last_image_url,
            ATTR_LAST_ERROR: self.last_error,
            ATTR_NEXT_RUN: self.next_run.isoformat() if self.next_run else None,
            ATTR_STATUS: self.status,
        }

    def _set_error(self, error: str) -> None:
        """Set a runtime error, slow down after repeated ones and notify listeners."""
        self._errors_in_a_row += 1
        if self._errors_in_a_row > 1:
            delay = min(
                MAX_ERROR_DELAY,
                CONFIRMATION_INTERVAL * 2 ** min(self._errors_in_a_row - 1, 10),
            )
            self._retry_at = dt_util.utcnow() + timedelta(seconds=delay)
            self.next_run = self._next_regular_run()
        self.status = "error"
        # Home Assistant rejects longer states.
        self.last_error = error[:255]
        self.detected = False
        self.warning = False
        self.confidence = 0.0
        self.raw_score = 0.0
        self.detection_count = 0
        self._notify_listeners()


def _error_text(err: Exception) -> str:
    """Describe a request error without addresses, which can contain camera tokens."""
    if isinstance(err, aiohttp.InvalidURL):
        return type(err).__name__
    if isinstance(err, aiohttp.ClientResponseError):
        text = f"HTTP {err.status}: {err.message}"
    else:
        text = str(err) or type(err).__name__
    return re.sub(r"\S*(?:://|\?)\S*", "<address>", text)


async def _response_error_message(response: aiohttp.ClientResponse) -> str:
    """Return a useful error message from an ML server error response."""
    try:
        payload = await response.json()
    except (aiohttp.ContentTypeError, ValueError):
        return await response.text()
    if not isinstance(payload, dict):
        return str(payload)
    if error := payload.get("error"):
        message = payload.get("message")
        return f"{error}: {message}" if message else str(error)
    return str(payload)
