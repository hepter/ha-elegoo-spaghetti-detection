# Changelog

## 1.1.0 - 2026-12-24

Read [Upgrading from 1.0](docs/upgrading.md) before you update: alerts work
differently, and automations that pause the printer should use the new `critical`
event. Update the integration and the ML server together.

### Added

- `elegoo_spaghetti_detection_critical` event, fired when the averaged score reaches
  1.75 times the failure threshold. The new
  [warn_then_pause.yaml](examples/warn_then_pause.yaml) example warns on `detected` and
  pauses the printer only on this event.
- `switch.<prefix>_detection_enabled` pauses scheduled detection without removing the
  integration. Thanks to @svicens (#6).
- Optional [timelapse videos](docs/timelapse.md) made from the checked snapshots, so
  the camera is not used more often. Off by default. Suggested in #3.
- `model_backend` option for the Home Assistant add-on.

### Changed

- The score is averaged over about 12 snapshots, so one odd picture no longer raises
  an alert (#1).
- The first 5 minutes of a new print are not checked. The time can be changed or
  turned off in the options (#1).
- A suspicious snapshot is followed by quick extra checks, so the regular interval can
  be slower. New detectors start with 30 seconds; existing ones keep their value (#3).
- Checks slow down after repeated camera or ML server errors (#3).
- A lost connection or a filament change no longer counts as a new print.
- The Home Assistant add-on uses the ONNX model. Until now it always fell back to
  Darknet, because the ONNX runtime was missing. Scores can differ; set
  `model_backend` to `darknet` to go back. The Darknet model itself is newer as well.
- The ML server connects to cameras directly and no longer uses `HTTP_PROXY` or
  `HTTPS_PROXY`. It rejects pictures above 20 MB, more than five redirects, and
  compressed responses.
- The standalone ML server uses the Obico base image 1.4 (#8). Only GPU setups can be
  affected: the exception for old NVIDIA Tesla drivers (R418 and R450) is gone. The
  default CPU mode does not need a driver.

### Fixed

- The ML server can be built and run with podman (#2).
- Results that arrive after the print ended or detection was paused are ignored.
- The documentation describes the camera freeze caused by versions of the Elegoo
  printer integration before 2.12.1 (#3).

### Security

- The ML server limits the size of camera downloads and does not unpack them.
- The public status page shows only the host and port of the camera. The request logs,
  which need the token, omit user names, passwords, and query strings of camera
  addresses but keep the path.
- Flask and gunicorn are updated, unused packages are removed, and the model files are
  verified with SHA-256.
- The ML server warns while the public default token is in use, and the token can be set
  in `.env`. See [ML server](docs/ml-server.md) to change it.

## 1.0.0 - 2026-05-03

Initial release.
