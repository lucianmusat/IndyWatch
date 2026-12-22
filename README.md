# IndyWatch

![IndyWatch events dashboard](docs/screenshot.png)

IndyWatch is a self-hosted, local-first camera monitor for recording pet activity at home. It captures a camera stream, uses an NCNN object detector to identify pet visits, saves event clips and snapshots, and provides a password-protected web dashboard for live viewing and review. The detected animal classes are configurable (default: cat and dog), and you can keep a registry of your pets and assign events to them during review.

The application is intended for a single camera and a Linux host running Docker Compose. Media and the SQLite database remain on the host. The dashboard is designed to bind to loopback by default.

> **Project status:** IndyWatch is an early, single-installation release. Core capture, event recording, review, zone configuration, retention and suspicious-activity email are implemented. Detection quality has not been measured on a representative labeled dataset, and long-duration reliability has not been validated. Treat alerts as prompts for human review, not as verified behavior or safety monitoring.

## Features

- Continuous camera capture with a bounded rolling buffer and event-based recording.
- Local pet detection through an NCNN inference service, with configurable target animal classes and model directory.
- Event timeline with snapshots, clips, confidence, zone dwell and review labels.
- A pet registry: name your pets, assign events to them during review, filter the timeline by pet, and see the pet name in alert emails.
- Live camera preview, manual snapshots and an editable polygon zone.
- Optional email alerts for events classified as suspicious by a simple dwell-time rule.
- Configurable media retention and storage quota.
- Docker Compose services for capture, inference, dashboard and background processing.

IndyWatch detects the configured animal classes; it does not identify an individual animal. Assigning an event to a pet is a manual review action. A long stay in the configured zone is labeled suspicious by a rule. The label does not establish urination or any other specific behavior. Optional vision-model settings are reserved and do not provide behavior analysis in this release.

## Requirements

- A 64-bit Linux host. Raspberry Pi 4 and similar ARM64 systems are the target; other Linux hosts may work but have not been broadly validated.
- Docker Engine with the Compose plugin.
- A supported USB Video Class (UVC) camera available through Video4Linux2.
- A compatible NCNN model artifact. Model weights are not distributed in this repository; see [Detector models](models/README.md).
- Persistent storage sized for the configured retention and event rate. A USB SSD is preferable to a system microSD card for regular recording.

Camera frame rate, detector throughput, storage use and thermals depend on the host, camera, model and settings. See [Hardware validation](docs/hardware-validation.md) for one Raspberry Pi 4 measurement set.

## Install

Clone the repository and enter the project directory:

```sh
git clone https://github.com/lucianmusat/IndyWatch.git
cd IndyWatch
```

Create the deployment environment file and settings file:

```sh
cp .env.example .env
mkdir -p data/config models/active
cp settings.example.yaml data/config/settings.yaml
```

Edit `.env` before starting the stack. Set unique values for `DASHBOARD_PASSWORD`, `SESSION_SECRET` and `INDYWATCH_INTERNAL_TOKEN`. Use a long random password and secrets. Set `CAMERA_DEVICE` to a stable device path when available; list camera links with:

```sh
ls -l /dev/v4l/by-id/
```

Set `VIDEO_GID` to the host group ID that can access the camera device. If the camera is available at `/dev/video0`, the defaults may be suitable. Keep the in-container `camera.device` setting at `/dev/video0`.

Install a compatible detector artifact under `models/active/`. The inference service expects `model.ncnn.param` and `model.ncnn.bin`; see [Detector models](models/README.md) for the supported graph and provenance requirements. The service will not become ready without a loadable model.

Start the services:

```sh
docker compose up --build -d
docker compose ps
docker compose logs -f
```

Open [http://127.0.0.1:8080](http://127.0.0.1:8080) on the host and sign in with the dashboard credentials from `.env`. Live preview requires a working camera. Pet detection and visit recording also require a detector that has loaded successfully. Add your pets under **Pets** in the dashboard navigation.

To access the dashboard from another computer while keeping it bound to loopback, use an SSH tunnel:

```sh
ssh -L 8080:127.0.0.1:8080 <user>@<host-address>
```

Then open `http://127.0.0.1:8080` on that computer. If you choose to bind the dashboard to a network interface, put it behind a trusted HTTPS reverse proxy or VPN. The dashboard signs in through a login page that sets a session cookie; the same `DASHBOARD_USER`/`DASHBOARD_PASSWORD` credentials also work as HTTP Basic auth for API and `/metrics` clients. Do not expose it directly to the public internet. When serving over HTTPS, set `COOKIE_SECURE=1` so the session cookie is flagged secure.

## Configuration

`data/config/settings.yaml` contains camera, inference, recording, behavior-rule, notification and interface settings. Start from [settings.example.yaml](settings.example.yaml). The main options include:

| Setting | Purpose |
|---|---|
| `camera.*` | Capture device, frame dimensions, rate, pixel format, and the camera id/display name used across the UI |
| `inference.*` | NCNN input size, sampling rates, thread count, confidence threshold, timeout, target animal classes (`target_classes`) and model directory (`model_dir`) |
| `recording.*` | Pre-roll, visit timeout, clip limit and storage cleanup thresholds |
| `behaviour.suspicious_dwell_seconds` | Zone dwell threshold for the rule-based suspicious label |
| `ui.*` | Display timezone, preview rate and viewer limit |

To detect additional animals, add any COCO class name to `inference.target_classes` (for example `bird` or `horse`) and restart the stack. To swap the detector model, place the NCNN artifact in its own directory under `models/` and point `inference.model_dir` at it.

`.env` holds deployment bindings and secrets, including the camera host path, dashboard credentials and internal service token. SMTP fields are optional and used for suspicious-event email. The legacy environment overrides for detector and retention tuning are deprecated; configure those values in `settings.yaml` instead.

The current settings file is read by services at startup. Restart the affected containers after changing settings:

```sh
docker compose restart monitor inference worker
```

Settings exposed in the dashboard are not a complete replacement for editing the YAML file. In particular, SMTP and service configuration are not dynamically reloaded.

## Storage and privacy

The Compose stack stores application data under `data/`:

- `data/indywatch.db` contains event and configuration records.
- `data/events/` contains event manifests, snapshots and clips.
- `data/snapshots/` contains manual snapshots.
- `data/config/settings.yaml` contains runtime settings.

The monitor keeps its rolling camera buffer in bounded temporary storage. Event media is written to the persistent data directory. The background worker converts event segments to MP4 and removes raw segments after successful conversion. Retention and quota cleanup remove older, unpinned completed events; pinning is represented by a `.pinned` marker in an event directory. Manual snapshots currently have no automatic cleanup policy.

All camera access is local by default. Email alerts send event details and an image attachment through the SMTP server you configure. Do not enable a remote vision provider unless you understand where its image data will be processed; behavior-provider options are not active in this release.

Back up `data/` while the stack is stopped or use a SQLite-aware backup procedure. Include event media and settings in the backup. A database-only backup does not preserve the associated clips and snapshots.

## Operations

View service status and logs:

```sh
docker compose ps
docker compose logs -f backend monitor inference worker
```

Stop the stack without deleting persistent data:

```sh
docker compose down
```

The backend and monitor expose health endpoints on the internal Compose network. The inference service is ready only when a compatible model loads. If the dashboard is available but no visits appear, check camera access, inference readiness, and the detector logs first.

## Known limitations

- The NCNN adapter currently supports a NanoDet-M style COCO detection head. Arbitrary NCNN exports are not interchangeable.
- There is no published visit-level recall or false-positive measurement. The prototype frame checks are not an accuracy evaluation.
- Zone dwell is a geometric heuristic based on the bottom center of a detected box. Camera angle and calibration affect results.
- The suspicious label is rule-based and must not be interpreted as a diagnosis or proof of an action.
- Full-stack soak testing, camera disconnect recovery, multi-viewer load and backup restoration have not been validated as release guarantees.
- The dashboard is a compact local interface, not a multi-user administration system.

See the [engineering roadmap](docs/roadmap.md) for the current validation priorities and [hardware report](docs/hardware-validation.md) for measured platform results.

## License and model weights

IndyWatch is released under the [MIT License](LICENSE). Detector model weights are not part of this repository; review any model's upstream license and provenance separately before using or redistributing weights.
