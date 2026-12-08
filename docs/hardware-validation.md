# IndyWatch hardware validation

**Date:** 2026-12-07  
**Target:** Raspberry Pi 4 Model B Rev 1.4, 8 GB  
**Status:** Preliminary Phase 1 gate passed for capture/recording and detector throughput. Accuracy, 24-hour soak, disconnect recovery, viewer concurrency and full application load remain unvalidated.

## Platform

| Measure | Result |
|---|---|
| OS | Debian GNU/Linux 13 (Trixie), Raspberry Pi OS Lite |
| Kernel / machine | Linux 6.18.65+rpt-rpi-v8, `aarch64` |
| Userspace | 64-bit, `arm64` |
| CPU | Four Cortex-A72 cores |
| Memory | 7.6 GiB RAM; 2 GiB zram swap |
| Python | 3.13.5, 64-bit ELF |
| Docker / Compose | Docker 26.1.5, Compose 2.26.1; ARM64 `hello-world` container succeeded |
| Storage | 116.4 GB microSD; 104 GB free at inspection; no separate drive |
| Camera path | `/dev/v4l/by-id/usb-2K_Webcam_2K_Webcam-video-index0` |
| Camera permissions | `lucian` belongs to `video` group |
| Idle-ish temperature | 58.4 °C shortly after boot, display attached |

The native OS install cleared the previous passwordless SSH key. SSH password access works. Do not place that password in project configuration.

## Camera and media

The webcam exposes MJPEG up to 1920×1080 at 30 FPS and YUYV up to 1920×1080 at 5 FPS. MJPEG packet passthrough to Matroska was tested at 720p and 1080p. A 180-second 1080p request yielded 2,690 frames over 179.976 seconds (14.95 frames/s actual), 376 MB. The format advertises 30 FPS, but the measured frame count shows that this run delivered about 15 FPS. Treat timestamps and measured frame counts as authoritative, not the format's nominal rate.

The Pi's V4L2 H.264 encoder is confirmed: FFmpeg selected `/dev/video11`, driver `bcm2835-codec`, card `bcm2835-codec-encode`, with YU12 input and H.264 output. This distinguishes the successful encoder from the earlier ambiguous V4L2 result on the old OS.

| Conversion of recorded source | Encoder speed | CPU time / wall time | Peak RSS |
|---|---:|---:|---:|
| 1080p source → 1080p15, `libx264` ultrafast | 2.37× real time | 10.19 s / 3.38 s | 158 MB |
| 1080p source → 1080p15, `h264_v4l2m2m` | 3.14× real time | 6.91 s / 2.53 s | 92 MB |
| 720p source → 720p15, `libx264` ultrafast | 4.9× real time | Not captured | Not captured |
| 720p source → 720p15, `h264_v4l2m2m` | 6.84× real time | Not captured | Not captured |

All converted files were valid H.264 MP4, `yuv420p`, with 15 FPS and 8–10 second duration. Conversion was faster than real time, but still must run in a low-priority worker and yield to capture/inference.

### Storage estimate

The native 1080p MJPEG sample was 375,851,878 bytes / 179.976 seconds = 2.09 MB/s. If kept as event media, 25 visits/day × 30 seconds/visit would use roughly 1.57 GB/day or 47 GB per 30 days, before filesystem overhead. The worker now converts events to 2 Mbps H.264 and removes the raw segments after successful conversion; that target rate projects to about 188 MB/day or 5.6 GB per 30 days, before thumbnails and filesystem overhead. The persistent event quota defaults to 45 GB, with a five GB minimum free-space target. The rolling buffer itself is held in a 128 MB tmpfs.

## NCNN target benchmark

Installed temporary benchmark environment: NCNN 1.0.20261020 (CPython 3.13 manylinux aarch64 wheel), NumPy 2.5.5. Both imported successfully. A NanoDet-M NCNN model loaded and all output blobs extracted on target. It ran concurrently with the 180-second native 1080p camera recording. Each cell below uses 5 warmup iterations and 50 measured forwards; the same synthetic constant input tensor is reused. Timings include NCNN forward and output extraction, but not image decode/resize/normalization or detection postprocessing.

| Input | Threads | p50 latency | p95 latency | Mean throughput | Process peak RSS |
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

The 320 and 416 settings have headroom for the revised 2–3 FPS active target. At 640, one thread barely reaches 2 FPS, so it is not the recommended operating point on this model. Temperature reached 66.2 °C after the concurrent capture and inference run, below the Pi's thermal throttle point; check actual throttle flags and cooling during a longer soak before release.

**Model provenance limitation:** the timing artifact came from `nihui/ncnn-assets` commit `45681cf121a3b12caab69c94f8b0ca336024e054`; it is a legacy NanoDet-M timing probe only. The repository tree did not provide an explicit license file, so it must not be selected or redistributed until weight license and provenance are resolved. SHA-256: `nanodet_m.param` `8543dccd5604ded10d06bdb2b2f702f8f2f1dac09652c81750f21bf0a6e3f1a8`; `nanodet_m.bin` `8d7f846cfc340a3ef66389f174a66819709f7182b9d35788ee1506679caac65e`. Temporary model and environment files were stored under `/tmp` on the Pi.

## Initial application smoke check

The Compose stack was built natively on the Pi as ARM64 and started on 2026-12-07. The SQLite migration ran; backend and monitor health checks passed. The dashboard returned 401 without Basic credentials and 200 with credentials. The authenticated camera page returned an MJPEG stream containing JPEG frames; `/camera/status` reported a fresh frame. The monitor uses FFmpeg's second output to copy the webcam's already-compressed JPEG packets into the live preview pipe, avoiding a separate FFmpeg decode process per frame.

At 1080p capture with the detector unavailable, the monitor container used about 14% CPU in a point-in-time Docker sample, and the 128 MB tmpfs held about 25 MB of rolling segments. Temperature fell from 78 °C immediately after the image build to 71 °C after a short cooldown; `vcgencmd get_throttled` returned `0x0` at both checks. This is a short capture-only smoke check, not a thermal soak under inference. The inference API starts but `/ready` returns 503 because `models/active/` is empty; it is expected to remain unhealthy until a vetted artifact is installed.

## Feasibility and open validation

**Feasible to proceed with a native MJPEG pipeline and asynchronous MP4 conversion.** The measured detector timing also clears the 2 FPS compute target on a compact NCNN model at 320/416 input during camera recording. Keep latest-frame semantics, bounded buffers and low-priority conversion; reserve CPU for capture.

Still needed before a reliable release:

- Pick a candidate with verified code and weight licensing, pin its source/version/checksum, and implement/test preprocessing, class mapping and postprocessing against the reference runtime.
- Run the candidate on representative hallway footage, including empty scene, day/night, partial occlusion and fast crossings. There is currently no labeled event corpus, so no visit-level recall or false-positive claim is possible.
- Measure CPU utilization and V4L2 frame sequence/drop counts under full inference and conversion load.
- Test camera unplug/replug, MJPEG container recovery, queue pressure, and browser playback.
- Run two-viewer preview and the 24-hour soak test; watch CPU temperature/throttle state, memory, queue depth and microSD growth.
