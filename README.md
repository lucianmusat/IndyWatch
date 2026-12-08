# IndyWatch

Local-first hallway monitoring for Indy. The project is being implemented in phases; see [PLAN.md](PLAN.md) for the architecture and acceptance criteria.

## Current hardware baseline

Probed on 2026-12-07:

| Item | Observed |
|---|---|
| Board | Raspberry Pi 4 Model B Rev 1.4 |
| CPU / memory | 4× Cortex-A72, 8 GB RAM |
| OS / userspace | Raspberry Pi OS Lite (Debian 13 Trixie), 64-bit `arm64` / `aarch64`, Python 3.13.5 |
| Docker | Docker 26.1.5, Compose 2.26.1, `arm64` |
| Camera | `usb-2K_Webcam_2K_Webcam-video-index0` (`/dev/video0`) |
| Camera modes | MJPEG up to 1920×1080 at 30 FPS; YUYV 1920×1080 at 5 FPS |
| Media tools | FFmpeg 7.1.5, ffprobe and v4l2-ctl installed |
| Storage | 116 GB root microSD, about 104 GB free; no separate data disk detected |
| Temperature | 58 °C shortly after boot; 66 °C after 3-minute concurrent inference and capture |

The Pi now runs native 64-bit userspace, Python and Docker after a clean OS install. Hardware probe output can be refreshed with `python3 scripts/hardware_probe.py` (local host) or run directly on the Pi.

## Phase 1 checks

Checks performed 2026-12-07; see [hardware validation report](docs/hardware-validation.md):

- The webcam is UVC capture at the stable `/dev/v4l/by-id/usb-2K_Webcam_2K_Webcam-video-index0` path. It streams 1920×1080 MJPEG at 30 FPS and identifies itself without a serial number.
- Native MJPEG passthrough to Matroska recorded 1080p for 180 seconds while the NCNN detector benchmark ran. It produced 2,690 frames (about 15 FPS actual) with no capture command failure.
- Offline 1080p15 H.264 conversion ran at 2.37× with `libx264` and 3.14× using the confirmed Pi V4L2 encoder (`/dev/video11`, `bcm2835-codec-encode`). A separate 720p conversion ran at 4.9× and 6.84× respectively. Conversion remains asynchronous as the revised architecture requires.
- NCNN 1.0.20261020 and NumPy 2.5.5 install and import on Python 3.13 ARM64. A temporary NanoDet-M NCNN artifact loaded and ran while native camera recording was active. At four threads, median forward latency was 69.77 ms at 320, 120.33 ms at 416, and 294.22 ms at 640. This is a compute benchmark only; it does not establish correct preprocessing, detection quality or visit recall.
- The Pi has no separate data disk detected. The 180-second 1080p native MJPEG file was 376 MB, about 2.09 MB/s. Keeping that stream for the plan's 25 visits/day × 30 seconds would use about 47 GB per 30 days. The worker now removes raw event segments after converting them to 2 Mbps H.264, which projects to about 5.6 GB per 30 days before snapshots and overhead.

Representative labeled hallway clips are not in the repository, so visit-level recall and empty-scene false positives remain unmeasured. The development host has an RTX 4090, suitable for model export. Detector preprocessing, outputs, model license and provenance still need review before choosing a deployable artifact.

## Development status

The repository now contains an initial runnable implementation of the monitor, NCNN inference API, FastAPI dashboard, SQLite migrations and background clip/notification worker. The Pi smoke check verified capture, preview, authentication, database startup and native ARM64 image builds. The NanoDet-M decoder now handles NCNN's cell-major output arrays and the aliased detection schema. On one saved 1920×1080 hallway frame, the detector returned a cat at 0.524 confidence with 416 input and a 0.40 cutoff; a clear reference cat returned 0.653. The running Pi monitor and inference services are healthy. This is a useful smoke check, not a visit-recall measurement; representative labeled hallway footage is still needed to measure missed visits and false alarms.

## Run on the Pi

The deployment maps the webcam's stable host path from `CAMERA_DEVICE` in `.env` to `/dev/video0` inside the container. Keep `camera.device: /dev/video0` in the settings file.

```sh
cp .env.example .env
```

Replace the dashboard password, session secret and internal token in `.env`, then prepare persistent directories and settings:

```sh
mkdir -p data/config models/active
cp settings.example.yaml data/config/settings.yaml
docker compose build
docker compose up -d
docker compose ps
```

The dashboard binds to `127.0.0.1:8080` by default. From another machine, use an SSH tunnel (`ssh -L 8080:127.0.0.1:8080 lucian@<pi-address>`) and open `http://127.0.0.1:8080`; alternatively set `DASHBOARD_BIND` to the Pi's LAN address in `.env`. Install a detector's `model.ncnn.param`, `model.ncnn.bin` and optional `metadata.json` under `models/active/` before expecting visit events. The inference container becomes healthy only when those files load.

`data/config/settings.yaml` is the single source of truth for camera, detector (`input_size`, `threads`, `confidence`), recording and retention/quota tunables; `.env` carries secrets and deployment bindings only. The former `MODEL_INPUT_SIZE`, `NCNN_THREADS`, `DETECTION_THRESHOLD`, `RETENTION_DAYS`, `MAX_STORAGE_GB` and `MIN_FREE_GB` environment variables are deprecated: if still set they win over the file but log a startup warning, so remove them from `.env` once the settings file reflects your values. Detector changes need `docker compose restart inference`; retention changes apply on the worker's next pass.

To inspect the services and stop them:

```sh
docker compose logs -f
docker compose down
```

The rolling MJPEG buffer lives in the monitor container's bounded tmpfs, avoiding continuous writes to the Pi's microSD. Event segments are copied to persistent storage while a visit is active, then converted to H.264 and the raw segments are removed. The worker applies the retention and quota values from `settings.yaml` (`recording.retention_days`, `max_storage_gb`, `min_free_gb`; defaults 30 days / 45 GB / 5 GB free), deleting oldest completed unpinned events and their database rows when needed; active events are never deleted. A `.pinned` file in an event directory excludes that event from cleanup. The quota counts event files, including thumbnails and clips. Manual snapshots live outside event directories and do not yet have a cleanup policy.

This is a development deployment: SMTP values are read by the worker, but the settings API does not yet update live service configuration. Keep the dashboard on loopback or behind a trusted HTTPS proxy.
