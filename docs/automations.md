# Automation Examples

The integration only detects failures and emits entities/events. Printer actions
use your own Home Assistant entities directly.

Example Elegoo CC2 entities used by the templates:

```text
button.elegoo_centauri_carbon2_pause_print
button.elegoo_centauri_carbon2_resume_print
button.elegoo_centauri_carbon2_stop_print
camera.elegoo_centauri_carbon2_chamber_camera
sensor.elegoo_centauri_carbon2_print_status
```

Your entity IDs may differ if your printer/device name differs.

## Included Examples

- [Notify only](../examples/notify_only.yaml)
- [Actionable mobile notification with pause/stop/resume](../examples/actionable_notification.yaml)
- [Warn first, pause when it is certain](../examples/warn_then_pause.yaml)
- [Manual test notification](../examples/manual_test_notification.yaml)

## Event Data

Use `elegoo_spaghetti_detection_detected` to warn yourself and
`elegoo_spaghetti_detection_critical` to pause the printer. `detected` is an early
warning and can be a false alarm; `critical` needs a clearly higher average and at
least three snapshots above the failure threshold. Both can arrive in the same check. A
failure that stays below that level never becomes critical, so keep the warning even if
you pause automatically.

When a print status sensor is configured, scheduled checks send each of the two once
per active print window to avoid repeated pause/notify loops. Without that sensor,
scheduled checks run only when `Run scheduled detection without print status` is on, and
each event can repeat after the `Detected event cooldown`. Use
`elegoo_spaghetti_detection_result` only when you intentionally want every
detection result, including clear and warning checks.

These events are intentionally different:

| Event | When it fires | Use for notifications/actions? |
| --- | --- | --- |
| `elegoo_spaghetti_detection_detected` | When a failure is detected, once per active print window. Without a print status sensor, and for manual tests, once per cooldown. | Yes. Use this for Pushbullet and mobile notifications, also with pause and stop buttons you press yourself. |
| `elegoo_spaghetti_detection_critical` | Once per active print window (without a print status sensor, once per cooldown), when the average reaches 1.75 times the failure threshold. It never fires for manual tests. | Yes. Use this to pause the printer automatically. |
| `elegoo_spaghetti_detection_result` | Every completed detection check, including clear, warning, and repeated detected checks. | Usually no. Use it only for logging, dashboards, or advanced automations that implement their own throttling. |

If an automation sends notifications from
`elegoo_spaghetti_detection_result`, it can still notify repeatedly every
detection interval. The included examples use the `detected` and `critical` events
to avoid that.

Use these fields in templates:

```text
trigger.event.data.confidence
trigger.event.data.raw_score
trigger.event.data.detected
trigger.event.data.detections
trigger.event.data.image_url
trigger.event.data.printer_state
trigger.event.data.status
trigger.event.data.last_error
```

For scheduled checks, `confidence` is the average over the last snapshots and
`raw_score` the score of the latest one. When `detected` fires, `confidence` is
therefore usually close to your failure threshold. Automations that waited for a high
confidence such as `0.85` in the `detected` event should use the `critical` event
instead.

Confidence is a number between `0` and `1`. For notification text:

```jinja
{{ (trigger.event.data.confidence | float(0) * 100) | round(1) }}%
```

The `image_url` field is the exact camera snapshot URL the ML server checked.
Mobile notifications can use it as an image attachment. If your phone is away
from the LAN, make sure the `Home Assistant Host` you configured is reachable
from that phone, or use a notification-only message without the image.
