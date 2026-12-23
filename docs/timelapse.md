# Timelapse Videos

Turn on `Create timelapse videos` in the detector options to get a video of every
print. It is made from the snapshots of the regular checks: Home Assistant takes
each picture once, stores it, and passes the same one to the ML server, so the
printer camera is not used more often.

- The video is created when the print status changes to `complete`, `stopped`,
  `idle`, or a similar state. A pause does not split it.
- You find it in the media browser under `elegoo_spaghetti_detection/<detector>`. The
  file is in the same folder of your media directory, which is `/media` by default on
  Home Assistant OS and Container. Old videos are not deleted.
- Videos are up to 50 seconds long. Prints with fewer than 10 snapshots do not get
  one. The `Quiet time at print start` is missing in the video.
- While printing, up to 1500 snapshots are kept in a hidden folder next to the
  videos, usually less than 300 MB. Longer prints keep every second snapshot, then
  every fourth, and so on.
- Pictures above 2 MB or 16 megapixels do not get into the video, and no more
  snapshots are stored when less than 1 GB of disk space is left. Detection continues
  in all these cases.

Requirements: a print status sensor, a camera or snapshot URL that returns JPEG
pictures, and ffmpeg, which Home Assistant OS and Container include. The ML server
must be able to reach the configured `Home Assistant Host`, also if you use a
snapshot URL. If one of these connections fails, the ML server reads the camera
directly for up to 5 minutes, as without this option. Those snapshots are missing in
the video, and `image_url` points to the camera during that time.

The ML server gets a signed link that opens only this one picture. The same link is in
the `image_url` of the events, and anyone who has it can open the picture without
logging in. It works until the next snapshot is taken; the pictures of the last two
alerts stay available for notifications, for up to an hour. With a camera that does
not return JPEG pictures, detection works as before, but there is no video.

## Notification

`elegoo_spaghetti_detection_timelapse` fires when a video is ready:

```yaml
triggers:
  - trigger: event
    event_type: elegoo_spaghetti_detection_timelapse
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: "Timelapse is ready"
      message: "{{ trigger.event.data.frames }} frames"
      data:
        video: "{{ trigger.event.data.url }}"
```

The event also contains `detector`, `path`, and `media_content_id` for media player
actions.
