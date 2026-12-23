# Configuration

Open:

```text
Settings -> Devices & services -> Add integration -> Elegoo Spaghetti Detection
```

![Elegoo Spaghetti Detection setup form](images/config-flow-add-hub.png)

The setup form creates one detector. Add another detector for another camera.
Existing detector settings are reused as defaults to reduce repeated server
entry.

## Fields

| Field | Notes |
| --- | --- |
| `Detector name` | Display name for this camera/detector. |
| `Entity prefix` | Stable entity ID prefix, for example `elegoo_spaghetti_detection` or `elegoo_cc2_left`. |
| `Home Assistant Host` | URL reachable by the ML server. For Docker on another LAN host, prefer the HA LAN URL, for example `http://192.168.1.90:8123`. Do not use `homeassistant.local` unless the Docker host can resolve mDNS. |
| `Obico ML API Host` | Base URL of this project's ML server, for example `http://192.168.1.100:3333`. Do not enter `/hc/` or `/p/`. |
| `Obico ML API Auth Token` | Must match `ML_API_TOKEN` / `obico_api_secret` configured on the ML server. |
| `Camera` | Any HA camera entity. Example: `camera.elegoo_centauri_carbon2_chamber_camera`. Your device name may differ. |
| `Direct snapshot URL` | Optional. Leave empty to use the selected camera's HA camera proxy image. Use this only for unusual camera integrations. |
| `Print status sensor` | Optional but recommended. Example: `sensor.elegoo_centauri_carbon2_print_status`. Scheduled detection runs only when this entity is in an active print state. For Elegoo-style entity names, a matching `sensor.<printer>_current_status` is used automatically as an extra guard; you do not select it separately. |
| `Active print states` | Comma-separated states that mean printing. For Elegoo CC2, `printing` is usually enough. You can use `printing,printing_recovery`. |
| `Chamber light` | Optional. Example: `light.elegoo_centauri_carbon2_chamber_light`. |
| `Light control` | `Do not control light`, `Turn on before detection and leave on`, or `Restore previous state after detection`. Restore mode only turns the light off again when it was off before this detection cycle. |
| `Light settle delay` | Seconds to wait after the integration turns on an off light before taking the snapshot. Default is `3`; useful for camera exposure/focus. |
| `Run scheduled detection without print status` | Keep off unless this detector is camera-only and has no print status entity. |
| `Detection interval` | Seconds between scheduled checks while the print status is active. Default is `30`. When a snapshot is above the failure threshold, quick extra checks follow 10 seconds apart, so a slow interval such as `60` or `300` still confirms a failure within minutes and is easier on the printer camera. |
| `Quiet time at print start` | Seconds without scheduled checks after a new print starts. Default is `300`. A purge line and an empty bed are easy to misread. Set `0` to check from the first layer on. Resuming a paused print, a filament change, or a lost connection never starts a new quiet time. |
| `Create timelapse videos` | Off by default. Makes a [video](timelapse.md) of every print from the checked snapshots. |
| `Sensitivity` | High, normal, low, or custom thresholds. |
| `Warning/Failure threshold` | Used when sensitivity is `Custom thresholds`. |
| `Detected event cooldown` | Minimum seconds between detected events. Default is `900` seconds. Scheduled checks with a print status sensor use the active print window limit instead, so this is mainly a fallback for camera-only setups and manual testing. |

## How A Failure Is Scored

One suspicious box is weak evidence: lighting, a purge line, or a busy background
can each produce one. Scheduled checks therefore never trust a single snapshot.
Following [Obico's guidance](https://github.com/TheSpaghettiDetective/obico-server/tree/release/ml_api#what-the-scores-mean-and-when-to-alert),
`confidence` is a weighted average over about the last 12 snapshots, and that
average is compared with the warning and failure thresholds.

- `raw_score` is the score of the latest snapshot alone.
- `detected` also needs at least two of the last 12 snapshots above the failure
  threshold, and `critical` at least three. One bad picture is never enough, not even
  on a busy background. Three snapshots in a row below the warning threshold start the
  count again.
- Once a snapshot is above the failure threshold, clear spaghetti is reported
  within half a minute. A small failure takes one to five minutes, the longest when
  it stays just at the threshold.
- The quick extra checks end after three clear snapshots or the critical event. If
  the picture stays undecided they pause after 30 snapshots or 45 requests, for about
  5 minutes. After the `detected` event they end after three snapshots below the
  critical level.
- When the average reaches 1.75 times the failure threshold, the integration also
  fires `elegoo_spaghetti_detection_critical`. Use it to pause the printer. With low
  sensitivity this needs more than one large box.
- The `Test Spaghetti Detection` button and `run_detection` with `force: true`
  judge the current picture on its own and do not affect the average.
- After repeated camera or ML server errors, checks slow down to at most one every
  5 minutes and return to normal after the first success.

Upgrading from 1.0? See [what changes for existing setups](upgrading.md).

## Print-State Guarding

The setup form asks for one status entity: `Print status sensor`.

For Elegoo printers, select the `print_status` entity:

```text
sensor.elegoo_centauri_carbon2_print_status
```

If the selected entity ends with `_print_status`, the integration automatically
checks for a sibling `_current_status` entity:

```text
sensor.elegoo_centauri_carbon2_current_status
```

There is no separate field for `current_status`. It is an automatic fallback
guard. Scheduled detection runs only when the selected `print_status` is active
and the inferred `current_status`, when present, is also active.

Example:

```text
print_status = printing
current_status = idle
result: scheduled detection does not run
```

This protects against printer/integration states where `print_status` remains
`printing` during homing, idle, or other non-print movement states.

## Repeated Notification Guarding

When a `Print status sensor` is selected, scheduled detection emits at most one
`elegoo_spaghetti_detection_detected` and one
`elegoo_spaghetti_detection_critical` event per active print window. A new print or
resuming a paused one allows new events. A lost connection, a filament change, or a
change of only the automatic `current_status` guard does not.

This is separate from the fallback guard above. The fallback guard decides
whether scheduled detection should run. The repeated-notification guard decides
whether a detected result should fire another notification/action event.

## Example Elegoo CC2 Values

These are examples from one `elegoo-homeassistant` install. Your entity IDs may
change if the Home Assistant device name differs.

```text
Entity prefix: elegoo_spaghetti_detection
Home Assistant Host: http://192.168.1.90:8123
Obico ML API Host: http://192.168.1.100:3333
Obico ML API Auth Token: obico_api_secret
Camera: camera.elegoo_centauri_carbon2_chamber_camera
Print status sensor: sensor.elegoo_centauri_carbon2_print_status
Active print states: printing
Chamber light: light.elegoo_centauri_carbon2_chamber_light
Light control: Restore previous state after detection
Light settle delay: 3
```

With restore mode, a scheduled check does this:

```text
light was off -> turn on -> wait -> snapshot/detect -> turn off
light was on  -> snapshot/detect -> keep on
```

## Created Entities

With prefix `elegoo_spaghetti_detection`, the integration creates:

```text
binary_sensor.elegoo_spaghetti_detection_spaghetti_detected
sensor.elegoo_spaghetti_detection_confidence
sensor.elegoo_spaghetti_detection_raw_score
sensor.elegoo_spaghetti_detection_detections
sensor.elegoo_spaghetti_detection_status
sensor.elegoo_spaghetti_detection_last_error
sensor.elegoo_spaghetti_detection_last_run
sensor.elegoo_spaghetti_detection_next_run
button.elegoo_spaghetti_detection_test_spaghetti_detection
button.elegoo_spaghetti_detection_reset_detection_state
switch.elegoo_spaghetti_detection_detection_enabled
```

Press `Test Spaghetti Detection` to run one check immediately from the current
camera image, even if the printer is not printing.

Turn `Scheduled detection` off to pause the scheduled checks: the detector stays
configured but takes no snapshots and sends no ML requests. Turn it back on to
resume. The `Test Spaghetti Detection` button and the `run_detection` service
(with `force`) keep working while paused.
