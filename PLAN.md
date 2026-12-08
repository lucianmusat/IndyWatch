# IndyWatch — Architecture and implementation plan

## 1. Objective
Build a standalone, local-first hallway monitoring system that detects Indy (a cat), records each visit, identifies activity around the doormat, and sends email alerts with photographic evidence. Provide a lightweight web dashboard for live viewing, historical events, video playback, configuration and manual classification. Distinguish suspected urination from confirmed human-reviewed events; visual inference alone cannot establish that urination occurred.

## 2. Constraints and architectural decisions
- Target: ARM64 single-board computer, 8 GB RAM, reportedly eight CPU cores. Verify actual board with `cat /proc/device-tree/model`, `lscpu`, `free -h`, and `uname -m`. Raspberry Pi 4/5 have four CPU cores; do not assume Pi 5 benchmark performance or hardware encoding availability.
- USB UVC webcam, one camera initially. Linux 64-bit, Docker Compose, persistent local storage (USB SSD preferred).
- Python 3.12 where compatible with ARM64 runtime packages; use 3.11 if required. Pin tested dependency versions and model checksums.
- No mandatory cloud, Kubernetes, GPU, Redis, RabbitMQ or PostgreSQL dependencies.
- Primary detector: pretrained COCO YOLO26n, exported to NCNN; YOLO11n fallback. Verify ARM64 packaging, model licensing and accuracy before committing. Export on a development machine if needed. No custom detector training initially.
- Optional behaviour analysis on Kottos (T1000 8 GB), e.g. quantized Qwen2.5-VL 3B via a compatible serving runtime; validate multi-image support and memory. Briareix (RTX 4090) is for development, evaluation and training. Neither is required for basic operation.
- All settings below are starting defaults, not measured performance guarantees.

## 3. System architecture

```mermaid
flowchart TD
  C[USB webcam] --> M[Monitor: capture and rolling buffer]
  M --> I[Local detector API: NCNN]
  I --> M
  M --> T[Tracking, zones, event state machine]
  T --> F[Media filesystem]
  T --> B[Backend: FastAPI]
  B --> D[(SQLite WAL)]
  B --> U[HTMX dashboard]
  M --> U
  D --> W[Persistent background worker]
  W --> V[Optional remote vision model]
  W --> E[SMTP notifications]
  W --> D
  F --> B
  F --> W
```

### Service boundaries
| Service | Responsibility |
|---|---|
| inference | Load detector once; expose private HTTP API; bounded concurrency; model metadata and timing |
| monitor | Sole owner of camera; sampling, tracking, recording, zones and event lifecycle; local durable event spool |
| backend | Own database writes through API/repository; serve UI, media, settings, review and health |
| worker | Claim persistent jobs via backend/repository; rules, optional VLM, email, retention |

Initially backend and worker may share a container with supervised lifecycle. Keep monitor independent of UI restarts. Use internal Compose networking; publish only authenticated dashboard. Do not expose detector or database publicly.

## 4. Capture and inference pipeline
1. Open webcam by stable `/dev/v4l/by-id/` path where available; probe supported formats with `v4l2-ctl --list-formats-ext`.
2. Capture continuously; prefer 1080p at 15 FPS, fallback 720p if encoding or bandwidth is constrained. Disable audio.
3. Maintain compressed pre-roll buffer using FFmpeg segments or equivalent bounded encoded packets. Use keyframe-aligned segments and remux to playable MP4; validate timestamps and clip boundaries. Prefer native H.264 if camera supports it; otherwise benchmark available hardware encoder or software encoding. Do not assume Pi 5 has hardware H.264 encoding.
4. Sample latest frame for inference, resize with aspect-preserving letterbox, map detections back to normalized original-frame coordinates. Drop stale inference frames rather than accumulate backlog.
5. Run idle detection at 2 FPS and active detection at 5 FPS, adapting downward if CPU cannot sustain it. Motion may increase sampling but must never gate all detection.
6. Filter cat detections, track across frames, evaluate zone membership and update event state. Start with centroid/IoU tracker; use ByteTrack if occlusions or multiple cats warrant it.
7. Store best snapshot and chronological evidence frames; finalize clip after departure and post-roll. Use atomic temporary-file rename; preserve metadata on recording failure.

### Detector API
`POST /v1/detect` accepts multipart JPEG (`image` field), optional request ID. Response:
```json
{"model":"yolo26n","model_version":"pinned-version","inference_ms":84,"detections":[{"class":"cat","confidence":0.96,"bbox":[0.32,0.41,0.58,0.79]}]}
```
Bounding boxes are normalized `[x_min,y_min,x_max,y_max]` in original image coordinates. Validate image size and type; return 400/413 for invalid inputs and 503 when unavailable or overloaded. Provide `GET /health`, `/ready`, `/v1/models`, `/metrics`. Use configurable request timeout, one inference worker initially, and bounded in-flight requests. Define `ObjectDetector.detect(frame)` interface with HTTP and optional in-process implementations.

## 5. Event lifecycle
`IDLE -> CANDIDATE -> ACTIVE -> POST_ROLL -> FINALIZING -> COMPLETE`.
- Candidate: confidence >= 0.50 on two consecutive sampled frames. Tune against real footage.
- Active: one hallway visit, not one event per frame. Maintain track IDs, confidence, normalized trajectories, zone entry/exit and cumulative dwell.
- Missing detection: retain event for five seconds; reacquisition resumes same event. Post-roll overlaps disappearance grace period; finalize after both conditions are satisfied. Avoid duplicate clips and alerts.
- Save five seconds before first candidate and five seconds after last confirmed detection where available.
- Cap individual clip length at 120 seconds; split long visits into linked clips under the same event. Bound buffer and spool size.
- Persist start metadata early. Finalization uses idempotent event UUID; replay durable spool after backend outage. On restart recover incomplete events as interrupted, never silently mark complete.
- Use monotonic time for durations and UTC timestamps for persistence; render local Europe/Amsterdam time in UI.

## 6. Behaviour recognition
### Stage A: spatial and temporal rules
Configure doormat as normalized polygon in UI. Use calibrated ground-contact proxy (e.g. lower bounding-box center), optionally overlap and hysteresis; validate against camera angle. Track displacement, dwell, zone transitions and detection gaps. Rule labels: `walking`, `stationary`, `investigating`, `suspicious`, `unknown`. A stationary doormat visit of at least five seconds is an initial suspicious trigger, not proof of urination. Do not exclude longer events. Do not infer sitting from lack of movement alone.

### Stage B: optional VLM enrichment
Implement `BehaviourProvider.analyse(event, frames)` with disabled, remote HTTP/Ollama-compatible and test providers. Select 6–12 timestamped frames spanning arrival, posture and departure, with full-body crop plus scene context where useful. Send only suspicious events by default. Remote analysis is asynchronous, time-limited, retried with backoff and optional; it must not block capture or basic alerts.

Prompt: Describe visible movement, posture, hind legs, tail and relation to mat in chronological order. Distinguish walking, sitting, lying, sniffing, crouching and possible urination. Do not claim urination unless directly visible; express uncertainty and alternative explanations. Return structured JSON only.
```json
{"classification":"possible_urination","observations":["Prolonged crouching on mat"],"uncertainty":"Sitting cannot be excluded","review_required":true}
```
Validate against a Pydantic schema; allowed labels include `walking`, `sitting`, `lying`, `sniffing`, `crouching`, `possible_urination`, `unknown`. Preserve model/provider version, evidence timestamps and raw response for debugging. Do not interpret model confidence as calibrated probability. Human review overrides displayed classification while preserving original prediction.

### Stage C: future custom classifier
Collect labelled events naturally through dashboard. Export dataset manifest with event IDs, frame paths, labels and timestamps. Split by visit/day, never random adjacent frames, to avoid leakage. Evaluate MobileNetV3 posture classifier and lightweight temporal model on Briareix; deploy to ARM only after outperforming rules/VLM on held-out footage. Do not train a custom cat detector unless measured recall requires it.

## 7. Data model
SQLite WAL, foreign keys enabled, busy timeout, short transactions, Alembic migrations. Media stored as files, not blobs. Prefer backend-owned writes; worker claims jobs atomically using short transactions or internal API.

| Table | Key fields |
|---|---|
| events | UUID PK, camera_id, started_at, ended_at, status, rule_label, reviewed_label, review_status, zone_dwell_ms, max_confidence, detector_version, interruption_reason |
| media | UUID PK, event_id FK, kind, relative_path, captured_at, duration_ms, bytes, checksum optional |
| analyses | UUID PK, event_id FK, provider, model_version, classification, observations JSON, uncertainty, status, created_at |
| notifications | UUID PK, event_id FK, policy_key, status, attempts, sent_at, last_error; unique event/policy key |
| jobs | UUID PK, event_id FK, kind, status, attempts, next_run_at, lease_until, last_error, dedupe_key unique |
| zones | UUID PK, camera_id, name, polygon JSON, revision, updated_at |
| settings | key PK, validated value JSON, updated_at |

Indexes: event start time, review status, job status/next_run_at, foreign keys. Job leases recover abandoned work. Retry transient errors with capped exponential backoff; expose permanent failures. SMTP is at-least-once in ambiguous delivery failures; use stable Message-ID and deduplication but do not promise exactly-once delivery.

```text
/data/
  indywatch.db
  models/
  spool/
  events/YYYY/MM/DD/<event_uuid>/
    thumbnail.jpg
    clip-001.mp4
    frame-001.jpg
  config/settings.yaml
```

## 8. Backend API and dashboard

### Dedicated live camera view (MVP requirement)

- Provide a prominent live preview on the dashboard and a dedicated fullscreen-capable camera page. Default to clean video; independently toggle bounding boxes, confidence, tracking trail and doormat polygon. Display current activity, stream age and camera health.
- Use authenticated `GET /camera/live?overlay=false` (or `overlay=true`) with multipart MJPEG. Default to 640x360 at 5 FPS; configurable up to 10 FPS subject to hardware benchmarks. Recording and inference settings remain independent.
- The monitor exclusively owns the webcam. Publish the latest preview frame and timestamp through an internal authenticated endpoint; backend proxies the stream. Encode each requested preview variant once per frame and share it across viewers. Never open another camera handle or run inference for a viewer. Use latest-frame semantics, bounded buffers, and drop stale frames for slow clients.
- Render overlays using the latest timestamped detection metadata mapped to preview coordinates; suppress stale boxes. Provide `GET /camera/status` for connectivity, frame age and activity; poll every 2 seconds. Show offline/stale state rather than silently displaying a frozen image. Reconnect with capped exponential backoff; stop streaming when the page is hidden or closed.
- Provide authenticated `POST /camera/snapshot` with CSRF protection to save a clean current frame as a manual snapshot with timestamp, separate from automatic cat events. Return a clear error if the frame is stale or unavailable.
- Limit simultaneous viewers to two initially; reject excess clients gracefully. Preview work must yield to recording and inference. Disable reverse-proxy buffering for MJPEG and configure streaming timeouts. Do not expose the monitor directly to the LAN.
- Acceptance criteria: live view works on desktop and mobile browsers; overlays toggle without restarting capture; fullscreen and manual snapshots work; camera disconnect/reconnect is reflected in UI; closing a tab releases its stream; two viewers for 15 minutes do not cause missed events or recording gaps in a controlled test. Target under two seconds preview latency on LAN, subject to hardware validation. If CPU usage is excessive, reduce preview FPS/resolution before compromising recording. WebRTC is a later option, not an MVP dependency.

FastAPI, SQLAlchemy 2, Alembic, Jinja2, HTMX and minimal JavaScript. No Node build required initially. API version `/api/v1`.

| Method and path | Contract |
|---|---|
| GET /events | Cursor pagination; date range, classification, zone and review filters |
| GET /events/{id} | Event metadata, media, analysis and notification status |
| PUT /events/{id}/review | Validated manual label and optional note; preserve prediction |
| GET /events/{id}/media/{media_id} | Authorized media streaming with HTTP Range support |
| GET /camera/live | Throttled MJPEG preview from monitor, never reopen camera |
| GET /zones | List normalized polygons and revisions |
| PUT /zones/{id} | Validate polygon, persist revision, apply without restart |
| GET/PUT /settings | Read/update validated non-secret configuration |
| GET /system/status | Camera, inference, queue, disk, temperature and last successful detection |
| POST /internal/events | Idempotent event upsert, internal auth |
| GET /health, /ready, /metrics | Service monitoring |

Dashboard: live preview with optional overlays; timeline with thumbnails, timestamp, duration, zone dwell, classification and review status; event detail with MP4 playback and evidence frames; filters; manual correction; polygon editor; notification settings; hourly activity and system status. Label suspected activity explicitly. Show stale/offline states and analysis pending. Limit preview FPS and clients; dashboard load must not disrupt recording.

## 9. Configuration defaults
```yaml
camera:
  device: /dev/video0
  width: 1920
  height: 1080
  recording_fps: 15
  audio: false
inference:
  backend: ncnn
  model: yolo26n
  input_size: 640
  idle_fps: 2
  active_fps: 5
  confidence: 0.50
  confirmation_frames: 2
  timeout_seconds: 2
recording:
  pre_roll_seconds: 5
  post_roll_seconds: 5
  disappearance_seconds: 5
  max_clip_seconds: 120
  target_bitrate_mbps: 2
  retention_days: 30
  max_storage_gb: 20
  min_free_gb: 2
behaviour:
  suspicious_dwell_seconds: 5
  provider: disabled
  evidence_frames: 8
  timeout_seconds: 120
notifications:
  suspicious: true
  all_visits: false
  doormat_visits: false
  daily_summary: false
  camera_offline: true
  offline_grace_seconds: 60
  max_attempts: 5
ui:
  timezone: Europe/Amsterdam
  preview_fps: 5
```
Validate ranges and cross-field constraints. Secrets (SMTP credentials, dashboard auth, internal tokens, optional VLM API key) via environment or mounted secret files; never return them through settings API. Persist settings and document precedence.

## 10. Notifications and retention
Send one basic suspicious-activity email per event after sufficient evidence is saved; optional VLM result enriches dashboard, not a prerequisite for alert. Include timestamp, duration, zone dwell, uncertainty, JPEG attachment and configurable authenticated dashboard URL. Optional separate enriched email disabled by default. Camera offline alert after grace period, deduplicated until recovery. Optional daily summary. Use SMTP TLS, timeouts and retry queue; test with local SMTP sink.

At 25 visits/day, 30 seconds/visit and 2 Mbps, video uses about 187.5 MB/day or 5.6 GB/30 days (decimal units), excluding overhead. Enforce retention and storage quota, delete oldest eligible events safely, allow reviewed events to be pinned with quota safeguards. Never delete active media. On low disk, stop video gracefully, preserve minimal metadata/alerts where possible and report degraded state. Backup SQLite using its backup API, plus media/config; test restore.

## 11. Deployment, security and operations
- Compose services: inference, monitor, backend, worker (or combined backend/worker). Build native ARM64 or multiarch images; verify base image and wheel support. Use health checks, restart policies, non-root users and least privilege. Only monitor receives webcam device access; no privileged containers.
- Mount persistent data and read-only model directory as appropriate. Use stable device mapping and reconnect with capped backoff. Test unplug/replug and device renumbering.
- Bind dashboard to LAN or VPN interface, require authentication; use HTTPS via existing reverse proxy if available. CSRF protection for state changes, secure cookies, media path traversal protection, upload size limits, no public exposure. Keep footage local; remote VLM opt-in and preferably LAN-only.
- Structured logs with event/request IDs; rotate logs. Metrics: capture FPS, inference latency/FPS, dropped frames, queue age, event count, camera reconnects, recording errors, SMTP failures, disk free, CPU temperature. No images or credentials in logs.
- Bound queues and memory; avoid raw 1080p frame history. Start with one inference worker, benchmark thread counts and reserve CPU for capture/encoding. Use active cooling if throttling occurs.
- Initial RAM planning estimate 1.1–2.9 GB including OS; measure actual RSS and thermal performance. No guaranteed FPS until hardware benchmark.

## 12. Repository layout
```text
indywatch/
  services/
    inference/  # app, detector interface, NCNN implementation, Dockerfile
    monitor/    # camera, buffer, motion, tracker, zones, events, recorder, spool
    backend/    # API, database, repositories, templates, static, Dockerfile
    worker/     # rules, VLM providers, notifications, retention, Dockerfile
  shared/       # schemas, configuration, logging
  migrations/
  tests/        # unit, integration, replay fixtures, end-to-end
  scripts/      # hardware probe, model export, benchmark, backup
  models/       # manifest/checksums; weights excluded from git
  docker-compose.yml
  .env.example
  settings.example.yaml
  README.md
  PLAN.md
```

## 13. Implementation milestones and acceptance criteria

### Phase 1 — Hardware and detector proof of concept
- [ ] Probe board, webcam formats, encoding and storage; record results in README.
- [ ] Benchmark NCNN model at 320/416/640 input; compare YOLO11n if needed. Measure end-to-end latency, CPU, RSS and temperature during capture.
- [ ] Collect representative hallway footage including day/night, empty scene and partial occlusion.
- [ ] Target at least 95% visit-level recall on an initial set of 30 manually identified visits; report sample size and false positives. Target sustainable >= 2 inference FPS; 5 FPS preferred. These are engineering targets, not claims.

### Phase 2 — Recording and event engine
- [ ] Implement capture, compressed buffer, tracker, zones, state machine and durable spool.
- [ ] Replay fixture clips; verify one event per visit, short occlusion handling, correct timestamps, pre/post-roll and playable MP4.
- [ ] Verify long visits split without duplicate event IDs; camera reconnect and backend outage recover automatically.

### Phase 3 — Backend and dashboard
- [ ] Implement migrations, APIs, media serving, dedicated live camera view (including overlays, fullscreen, snapshots, status and reconnection), timeline, filters, review and polygon editor.
- [ ] Validate live streaming acceptance criteria, including two concurrent viewers and uninterrupted event recording.
- [ ] Verify data survives container restart, video seeking works, unauthorized requests fail and invalid polygons are rejected.
- [ ] Confirm UI restart does not interrupt monitoring.

### Phase 4 — Rules and notifications
- [ ] Implement dwell/movement rules, durable jobs, SMTP and alert settings.
- [ ] Test retries, dedupe, offline alert and SMTP outage; capture remains uninterrupted.
- [ ] Verify suspicious alerts include real snapshot and uncertainty; ordinary visits do not email by default.

### Phase 5 — Optional behaviour model
- [ ] Implement provider interface and chronological frame selection; integrate remote model only after core is stable.
- [ ] Test timeout, invalid JSON, unavailable remote host and retry exhaustion.
- [ ] Evaluate against manually reviewed visits, report per-class precision/recall and unknown rate; do not claim reliable urination detection without positive examples.

### Phase 6 — Reliability and release
- [ ] Implement retention, quota, backup/restore, health metrics and deployment docs.
- [ ] Run 48-hour soak test; no unbounded memory/disk growth, sustained capture, no silent failures. Test power interruption, disk pressure and camera unplug.
- [ ] Document measured resource use, known limitations and recovery steps.

## 14. Camera installation and validation
Start 30–60 cm above floor, angled slightly down, with full side view of cat and mat; avoid backlighting and blind spots. Ensure night illumination and test posture visibility. Use dashboard to calibrate zone. Review real footage before tuning thresholds. A wetness sensor could be a future independent corroboration signal if visual ambiguity remains; not part of MVP.

## 15. Non-goals and agent instructions
No facial/pet identity recognition, continuous archival recording, cloud dependency, custom training, mobile app, Kubernetes deployment or definitive medical/urination diagnosis in MVP. Detector recognizes cats generally, not Indy specifically. Do not implement speculative features before acceptance criteria of previous phases pass. Keep components testable with fake camera, detector, clock, SMTP and VLM. Use prerecorded fixtures for deterministic tests. Document deviations from this plan and benchmark evidence before changing model/runtime or service boundaries. Prioritize reliable event capture over sophisticated classification.
