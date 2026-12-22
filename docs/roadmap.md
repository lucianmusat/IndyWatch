# Engineering roadmap

This document describes the scope and validation work for IndyWatch. It is a forward-looking engineering plan; planned items are not current product capabilities. The project is currently suitable for evaluation on a single Linux host, not as a validated security, safety or behavior-classification system.

## Current release scope

The repository currently provides a Docker Compose deployment with four services:

| Service | Current responsibility |
|---|---|
| `monitor` | Own the camera, maintain a bounded rolling buffer, run visit tracking, write event media and serve a preview to the backend |
| `inference` | Load a NanoDet-M style NCNN model and return pet detections (configurable target classes) over an internal HTTP API |
| `backend` | Serve the authenticated dashboard, persist events and zones in SQLite, and stream authorized media |
| `worker` | Convert event segments, synchronize event manifests, send configured suspicious-event email and enforce media retention |

Implemented dashboard workflows include recent-event review, false-positive labeling, manual snapshots, live preview, and editing a normalized polygon zone. The detector recognizes COCO animal classes (configurable; default `cat` and `dog`) and cannot distinguish one animal from another.

Suspicious activity is currently a rule label based on time spent in the configured zone. It is not a vision-model behavior classification. Settings for optional behavior providers, daily summaries and camera-offline notifications are reserved and should not be treated as active features.

## Validation priorities

### 1. Detector provenance and quality

- Select and document a detector with a clear code and weight license, pinned source, checksum and export procedure.
- Validate preprocessing, model outputs and postprocessing against the model's reference implementation.
- Build a representative, consented indoor dataset covering empty scenes, lighting changes, partial occlusion and fast crossings.
- Report visit-level recall, false alarms, missed visits and evaluation sample size before making accuracy claims.

### 2. Capture and recording reliability

- Test sustained capture, inference and clip conversion under realistic load on target hardware.
- Measure dropped frames, queue pressure, memory, CPU temperature and storage use.
- Verify camera disconnect/reconnect, process restart, interrupted event recovery and low-disk behavior.
- Validate clip boundaries, timestamps, playback and event-media cleanup.

### 3. Operations and data protection

- Complete a long-duration soak test and document observed resource use.
- Verify backup and restore for both SQLite metadata and media files.
- Review authentication, session handling, CSRF coverage, reverse-proxy deployment and dependency updates.
- Document upgrade and recovery steps for a single-host Compose installation.

### 4. Optional behavior enrichment

Only after reliable capture and detector evaluation, consider an opt-in provider interface for analyzing event frames. Any output must retain uncertainty, source/model details and evidence timestamps. Human review must remain authoritative, and no model output should be presented as proof of urination or other behavior.

## Architecture and operating assumptions

The current deployment uses Docker Compose, internal service networking, FastAPI, SQLite and host-mounted media. The monitor is the sole camera owner. Only the backend publishes a host port, bound to loopback by default. Camera access is required by the monitor container; detector weights are mounted read-only into inference.

The system targets one camera and a 64-bit Linux host, especially ARM64 single-board computers. Performance depends on the camera mode, model, input size, thermal environment and storage. Hardware measurements are reported separately in [hardware validation](hardware-validation.md) and are not guarantees for other installations.

## Explicit non-goals

The current project does not provide individual-pet identification (re-identification), continuous archival recording, multi-camera management, a cloud service, mobile applications, a trained pet-specific model, or definitive medical/behavioral diagnosis. It is not an alarm system and should not replace direct supervision or professional assessment.
