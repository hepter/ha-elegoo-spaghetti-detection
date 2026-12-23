# Upgrading From 1.0

Your detectors, entity IDs, thresholds, and intervals stay as they are. These
things behave differently:

- **Several snapshots decide.** `detected` fires when the average over about 12
  snapshots reaches your failure threshold, not on the first bad picture. Expect it
  up to a few minutes later, and with a `confidence` close to the threshold.
- **Automations that compare `confidence` in the `detected` event need a look.** The
  old `smart_pause_stop_by_confidence.yaml` example stopped the print at `0.85` and
  paused it below that. With the new average it practically always pauses. Switch to
  [warn_then_pause.yaml](../examples/warn_then_pause.yaml), which warns on `detected`
  and pauses on the new `critical` event.
- **The first 5 minutes of a new print are not checked.** This also applies to
  existing detectors. Set `Quiet time at print start` to `0` in the options to check
  from the first layer on.
- **Stored intervals are kept.** New detectors start with 30 seconds, existing ones
  keep their value, for example 10. Raise it if your printer camera freezes; see
  [troubleshooting](troubleshooting.md#printer-camera-freezes-or-goes-unavailable).
- **A lost connection or a filament change no longer counts as a new print.** It
  keeps the average and does not allow a second `detected` event. Resuming a paused
  print still does.
- **Custom thresholds of `0` count as `0.01`,** so a picture without any failure
  never matches.
- **Manual tests work as before.** They judge one picture on its own.
