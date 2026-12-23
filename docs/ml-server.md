# ML Server And Logs

The ML server listens on port `3333` and exposes the Obico/TSD model used for
failure detection.

## Standalone Docker Compose

```bash
git clone https://github.com/hepter/ha-elegoo-spaghetti-detection.git
cd ha-elegoo-spaghetti-detection
echo "ML_API_TOKEN=$(openssl rand -hex 24)" > .env
docker compose up -d --build
```

Enter the token from `.env` in the integration. The image is built on your
machine, which downloads a few gigabytes the first time.

Default URL:

```text
http://<server-ip>:3333
```

Default token:

```text
obico_api_secret
```

It is used when `.env` does not set another one. This default is public: anyone
who can reach the port can use it to make the server fetch any URL from inside
your network. The server logs a warning on startup while it is in use. To change
it later, edit `.env`, run `docker compose up -d` and update the integration
options. The connection is plain HTTP, so keep the port inside a trusted network.

The image names are fully qualified, so `podman-compose up -d --build` works as well.

To update an existing installation, rebuild the image:

```bash
git pull
docker compose up -d --build
```

## Runtime Endpoints

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `/` | no | Small browser status page and recent redacted requests. |
| `/hc/` | no | Health check, returns `ok`. |
| `/api/status` | no | JSON status, model backend, threshold, request count. |
| `/api/logs?token=<token>` | yes | Recent request logs. Image query tokens are not shown in the dashboard. |
| `/debug/image?img=<url>&token=<token>` | yes | Fetch and decode a camera image without running inference. Used by setup validation. |
| `/p/?img=<url>` | yes | Prediction endpoint used by Home Assistant. |

The token can be passed as either:

```text
Authorization: Bearer <token>
```

or, for browser debugging only:

```text
?token=<token>
```

## CPU/GPU Behavior

The server is CPU-first by default:

```text
ML_USE_GPU=false
ML_MODEL_BACKEND=onnx
GUNICORN_TIMEOUT=120
GUNICORN_WORKERS=1
```

This avoids slow CUDA probing and gunicorn worker timeouts on machines without a
working NVIDIA runtime. Enable GPU only when Docker has working NVIDIA support:

```text
ML_USE_GPU=true
```

## Model Backend

Two model formats are included. Both are downloaded from the official Obico
model release and checked against their SHA-256 when the image is built.

| `ML_MODEL_BACKEND` | Notes |
| --- | --- |
| `onnx` | Default. Fastest option on a CPU. |
| `darknet` | Uses the darknet weights Obico improved in December 2025. Slower on a CPU. |

The two give somewhat different scores for the same picture. If you switch, watch
a few prints before relying on automatic pause or stop. In the Home Assistant
add-on the same setting is called `model_backend`. Earlier add-on versions always used
darknet because the ONNX runtime was missing, so scores can change after an update.

## Logs

Docker:

```bash
docker logs -f ha_elegoo_spaghetti_detection
```

Recent in-app request log:

```bash
curl -H "Authorization: Bearer <token>" "http://<server-ip>:3333/api/logs"
```

Health and model backend:

```bash
curl "http://<server-ip>:3333/api/status"
```

The server connects to cameras directly. Proxy settings such as `HTTP_PROXY` are
not used. Pictures larger than 20 MB, more than five redirects, and compressed
responses are rejected.

When testing a camera URL by hand, URL-encode the image URL:

```bash
curl --get "http://<server-ip>:3333/debug/image" \
  -H "Authorization: Bearer <token>" \
  --data-urlencode "img=http://homeassistant.local:8123/api/camera_proxy/camera.example?token=..."
```
