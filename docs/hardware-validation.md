# Hardware validation report

This report records an initial feasibility check on one Raspberry Pi 4 Model B (Rev 1.4, 8 GB) installation. Results are specific to the tested hardware, software versions, camera and prototype model. They are not performance guarantees or a complete release qualification.

**Test date:** 2026-12-07

**Validation status:** Initial capture, conversion and inference-throughput checks passed. Detection quality, long-duration operation, disconnect recovery, multi-viewer load and full-stack reliability remain unvalidated.

## Test platform

| Component | Observed configuration |
|---|---|
| Board | Raspberry Pi 4 Model B Rev 1.4, 8 GB RAM |
| OS | Raspberry Pi OS Lite, Debian 13 Trixie, 64-bit ARM64 |
| CPU | Four Cortex-A72 cores |
| Python | 3.13.5, 64-bit |
| Docker / Compose | Docker 26.1.5 / Compose 2.26.1 |
| Storage | 116 GB microSD; approximately 104 GB free at inspection; no separate data drive |
| Camera | USB UVC webcam, exposed through `/dev/video0` |
| Camera modes | MJPEG up to 1920×1080 at 30 advertised FPS; YUYV up to 1920×1080 at 5 FPS |

The system reported 58 °C shortly after boot. Temperature reached 66.2 °C during a concurrent camera recording and detector-forward benchmark. These are point-in-time observations, not thermal-soak results.

## Capture and encoding

MJPEG packet passthrough to Matroska was tested at 720p and 1080p. A 180-second 1080p recording contained 2,690 frames over 179.976 seconds (about 14.95 FPS), despite the camera mode advertising 30 FPS. Use measured timestamps and frame counts when tuning a deployment.

The tested system exposed a V4L2 H.264 encoder. Conversion measurements were:

| Conversion | Speed relative to real time | CPU time / wall time | Peak RSS |
|---|---:|---:|---:|
| 1080p source to 1080p15, `libx264` ultrafast | 2.37× | 10.19 s / 3.38 s | 158 MB |
| 1080p source to 1080p15, `h264_v4l2m2m` | 3.14× | 6.91 s / 2.53 s | 92 MB |
| 720p source to 720p15, `libx264` ultrafast | 4.9× | Not recorded | Not recorded |
| 720p source to 720p15, `h264_v4l2m2m` | 6.84× | Not recorded | Not recorded |

The converted files were valid H.264 MP4 at 15 FPS. Conversion ran faster than real time in these short checks; the worker should still yield CPU to capture and inference under sustained load.

## Storage estimate

The 1080p MJPEG sample used 375,851,878 bytes over 179.976 seconds (about 2.09 MB/s). At 25 visits per day and 30 seconds per visit, retaining that raw stream would use approximately 47 GB per 30 days. The configured workflow converts event media to a target of 2 Mbps and removes raw segments after successful conversion. At that target bitrate, the same visit assumption projects to about 5.6 GB per 30 days, before thumbnails, filesystem overhead and manual snapshots.

The rolling buffer uses bounded temporary storage. The default event quota and minimum free-space target are configurable in `data/config/settings.yaml`; actual requirements depend on local visit volume and retention policy.

## NCNN throughput probe

The benchmark used NCNN 1.0.20261020 and NumPy 2.5.5 on ARM64. A temporary NanoDet-M NCNN model ran while the camera was recording. Each result used five warm-up iterations and 50 measured forwards on the same synthetic constant input tensor. Timings include NCNN forward execution and output extraction, but exclude image decoding, resize/normalization and detector postprocessing.

| Input size | Threads | Median latency | p95 latency | Mean throughput | Process peak RSS |
|---:|---:|---:|---:|---:|---:|
| 320 | 1 | 107.47 ms | 108.19 ms | 9.30 FPS | 33 MB |
| 320 | 2 | 81.55 ms | 82.47 ms | 12.25 FPS | 33 MB |
| 320 | 4 | 69.77 ms | 73.78 ms | 14.20 FPS | 33 MB |
| 416 | 1 | 181.08 ms | 181.45 ms | 5.52 FPS | 42 MB |
| 416 | 2 | 138.04 ms | 138.48 ms | 7.24 FPS | 42 MB |
| 416 | 4 | 120.33 ms | 124.18 ms | 8.28 FPS | 42 MB |
| 640 | 1 | 440.22 ms | 441.45 ms | 2.27 FPS | 70 MB |
| 640 | 2 | 336.83 ms | 337.73 ms | 2.97 FPS | 70 MB |
| 640 | 4 | 294.22 ms | 300.43 ms | 3.40 FPS | 70 MB |

These are compute-only results for a prototype artifact. They do not measure end-to-end monitoring throughput or detection quality. The temporary model's source repository did not provide a clear license for its weights; it must not be redistributed without resolving its provenance and license.

## Application smoke check

The Compose services were built natively for ARM64 and started on the test Pi. The database migration completed; backend and monitor health checks passed. Dashboard authentication returned an unauthorized response without credentials and loaded with valid credentials. The authenticated camera page returned an MJPEG stream, and the camera status endpoint reported a fresh frame.

The inference service did not become ready when no model files were installed. A separate prototype run detected a cat in a saved 1080p frame, but this was a smoke check only. No labeled dataset was available to measure visit-level recall, false alarms or missed visits.

## Outstanding validation

- Confirm detector source, export procedure, checksum and model-license compatibility for the selected deployment artifact.
- Evaluate on representative footage across empty scenes, lighting conditions, occlusions and fast crossings; publish sample size and error rates.
- Measure dropped frames, CPU use, memory and temperature during full capture, inference and conversion load.
- Test camera unplug/replug, service restarts, storage pressure and event recovery after interruption.
- Validate browser playback and concurrent live viewers under sustained recording.
- Complete a long-duration soak test and test backup restoration for both database and media.
