[中文](README.md) | **English**

# Film · Video Processing Workbench

[![Tests](https://github.com/ifmanzhang/film-workbench/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ifmanzhang/film-workbench/actions/workflows/tests.yml)

**Film is a desktop app that remuxes, transcodes, denoises and subtitles video files in batches, and checks every result before saving the final file.**

By Yifan Zhang · [Portfolio](https://yifanzhang.dev/en/)

![Demo: select files, preview denoising before and after, run pre-submission checks, process in a batch](docs/images/demo.webp)

> The demo shows real processing of computer-generated 8-second clips. Rendering and queueing are sped up. The interface is in Chinese.

**Why it exists:** when a command-line tool such as FFmpeg reports success, the result is not always correct. Lost audio language tags, 10-bit video reduced to 8-bit, or missing HDR signals often go unnoticed until playback. Film checks each output against its source and the chosen settings. If anything differs unexpectedly, it reports an error and does not save a final file.

<details>
<summary>More screens: library, processing settings, job queue (demo data)</summary>

![Library: folders, file list and track details](docs/images/01-媒体库.png)

![Processing settings: presets, parameters and preview](docs/images/02-处理设置.png)

![Job queue: progress, status, retry and cancel](docs/images/03-任务队列.png)

</details>

## Features

| Feature | Description |
|---|---|
| Remuxing | Losslessly remux ordinary videos, unencrypted Blu-ray folders and ISOs to MKV, keeping chapters |
| Transcoding and scaling | H.265 and AV1 (AV1 needs an RTX 40-series card or newer); HDR10 / HLG is kept by default, or can be converted to SDR |
| Dolby Vision | Keep per-frame metadata when transcoding or scaling single-layer HEVC (Profiles 5 and 8.1); see [details and limits](docs/DOLBY_VISION.md) (in Chinese) |
| Denoising | hqdn3d, NLMeans, BM3D and others, plus MVTools if VapourSynth is installed; before-and-after comparison |
| Subtitles | Embed as a track or burn in; match automatically by episode and adjust timing |
| Batch processing | Parameter presets, a job queue that can be paused, and episode title matching |

## How it works

Film is written in Python with PyQt6. It calls tools such as FFmpeg and MKVToolNix to process video, and stores the library and jobs in SQLite.

```text
Select → Set up / preview → Pre-submission check → Process → Compare with source → Save
                                      │                               │
                            Block if unsupported    On mismatch: report error, clean up
```

- **An error is better than a suspect file.** The [output check](src/services/output_contract.py) compares duration, tracks, codec, bit depth, HDR signals and language tags. The cost is one extra probe per job, and a few playable files are also rejected.
- **Metadata is never dropped silently.** Unsupported HDR or Dolby Vision combinations are blocked before submission, not downgraded automatically.
- **Preview, checks and export share one set of rules.** All three come from the same [processing plan](src/services/processing_plan.py), so the export is less likely to differ from the preview.
- **Source files are left unchanged by default.** The one exception is the Default Tracks feature, which edits MKV flags in place by design.

## Tests

Results on one Windows 11 PC (RTX 4070 Ti SUPER), 23 December 2026:

| Test | Result |
|---|---|
| Unit tests | 363 passed; GitHub Actions runs them on every push to the main branch |
| Processing checks, including environment and data-safety checks; real external tools run on synthetic clips a few seconds long | 200 passed, 1 not run (online TMDB matching needs an API key) |

**Not run this time:** Dolby Vision, Blu-ray samples, the full interface workflow, feature-length files and stress tests. For Dolby Vision, only metadata was verified, on short public samples during development.

## Getting started

You need Windows, Python 3.11+, [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) 6.0+ and [MKVToolNix](https://mkvtoolnix.download/) 80+.

```powershell
python -m pip install -r requirements.txt
python main.py
```

For all features, settings and test commands, see the [user guide](docs/使用说明.md) (in Chinese).

## Known limitations

- Windows only. NVENC encoding needs an NVIDIA card; VapourSynth and dovi_tool must be installed separately.
- Only unencrypted Blu-ray is supported. Film does not include decryption.
- Not supported: dual-layer Dolby Vision (Profile 7), Dolby Vision to AV1, and denoising or burning subtitles into HDR / Dolby Vision sources.
- Re-encoding cannot keep HDR10+ dynamic metadata, so it is blocked. Lossless remuxing still works.
- Film checks files and metadata only. Actual display on players and TVs has not been verified.

## Copyright

The code is published as a portfolio piece. All rights reserved. Episode information comes from TMDB. This product uses the TMDB API but is not endorsed or certified by TMDB.
