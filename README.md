# film-workbench

[![测试](https://github.com/ifmanzhang/film-workbench/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ifmanzhang/film-workbench/actions/workflows/tests.yml)

> A Windows desktop workbench (PyQt6 + FFmpeg/MKVToolNix) for remuxing, transcoding, denoising and subtitling local video files, designed to never publish an output that silently lost tracks or HDR metadata.

本地影视文件处理工具，应用界面名为 Film。它把 FFmpeg、MKVToolNix 等命令行工具组织成一个桌面应用：扫描媒体库、配置参数、预览画面、批量排队处理。

要解决的问题是：命令行工具返回成功，不代表结果正确。音轨语言丢失、默认字幕改变、10-bit 变 8-bit、HDR 信号消失，往往播放时才发现。Film 在处理前检查方案，处理后把输出与来源逐项比对，不一致就报错，不生成正式文件。

![操作演示：选择文件、预览降噪前后画面、提交前检查、批量处理](docs/images/demo.webp)

> 演示用程序生成的 8 秒视频真实处理录制，渲染和排队的等待已快进。

<details>
<summary>更多界面：媒体库、处理设置、任务队列（演示数据）</summary>

![媒体库：目录、文件列表和轨道详情](docs/images/01-媒体库.png)
![处理设置：预设、参数和画面预览](docs/images/02-处理设置.png)
![任务队列：进度、状态、重试和取消](docs/images/03-任务队列.png)

</details>

## 主要功能

- **封装转换**：普通视频、无加密的 BDMV 目录和 ISO 无损封装为 MKV，蓝光按播放列表处理，保留章节。
- **转码与缩放**：H.265（NVENC / x265）、AV1 NVENC；HDR10/HLG 默认保留，也可明确选择转为 SDR。
- **Dolby Vision**：单层 HEVC 转码、缩放时保留逐帧元数据，见 [说明与限制](docs/DOLBY_VISION.md)。
- **降噪**：FFmpeg 与 VapourSynth 两条管线，含 hqdn3d、NLMeans、BM3D、MVTools 等算法。
- **字幕**：软封装或烧录，按集自动匹配，时间偏移、帧率换算和对白锚点校准。
- **批处理**：参数预设、处理前后画面对比、可暂停的任务队列、TMDB 剧集名匹配。

## 处理流程与架构

```text
扫描入库 → 编辑参数 / 预览 → 预检 → 排队 → 写入 .partial.mkv → 与来源比对 → 发布正式文件
                              │                               │
                         不支持则拦截                    不一致则报错并清理
```

| 目录 | 职责 |
|------|------|
| `src/ui` | 界面、对话框和控制器 |
| `src/core` | SQLite 数据库、媒体扫描、任务队列 |
| `src/processors` | 各类处理器，经注册表按操作名创建 |
| `src/services` | 处理方案、预检、输出校验、字幕、外部工具探测等 |
| `src/workers` | 扫描、预览、剧集匹配等后台任务 |

## 关键工程取舍

- **宁可报错，也不发布可疑结果。** [输出校验](src/services/output_contract.py) 比较时长、轨道数量、编码、尺寸、位深、HDR 信号、语言、标题和默认/强制标记。代价是每个任务多一次探测，少数可播放的文件也会被拒绝。
- **元数据不静默丢弃。** 不支持的 HDR / Dolby Vision 组合在预检时拦截，不自动降级。Dolby Vision 输出会重新提取元数据，与预期结果比较 SHA-256。
- **取消要真正停下来。** 取消后等待子进程退出，再清理临时文件。Windows 上退出码可能先于文件句柄释放返回，因此[直接等待进程句柄](src/services/subprocess_runner.py)。
- **预览、预检和导出共用一套规则。** 三者都由 [处理方案](src/services/processing_plan.py) 推导，减少“预览正常、导出不同”的情况。
- **默认不改源文件。** 结果写入新文件，重名时自动编号。唯一例外是“默认轨道”功能，它按设计原地修改 MKV 标记。

## 测试情况

以下是 2026-12-23 在一台 Windows 11 电脑上对本仓库代码的实测结果（Python 3.12、RTX 4070 Ti SUPER、FFmpeg 2024-11-06 full build、MKVToolNix 96.0）。

| 测试 | 通过 | 失败 | 未执行 |
|------|---:|---:|---:|
| 单元测试 | 363 | 0 | 0 |
| 处理器与组合处理 | 104 | 0 | 0 |
| 组合与边界场景 | 23 | 0 | 0 |
| 预览 | 34 | 0 | 0 |
| 字幕时间 / 校准 | 13 / 16 | 0 | 0 |
| 媒体库、队列、TMDB | 10 | 0 | 1 |

每次提交后，GitHub Actions 会在 Windows 上自动运行单元测试；其他套件需要外部工具，只在本机运行。

单元测试以外的套件会真实调用外部工具处理数秒的合成样本，数字是检查项数，包含环境和数据安全检查。未执行的 1 项是 TMDB 在线匹配，需要 API Key。

本次没有运行：Dolby Vision 套件（本机未装 dovi_tool）、蓝光样本套件（没有样本）、完整界面流程套件、长片和压力测试。

## 运行

需要 Windows、Python 3.11+、[FFmpeg](https://www.gyan.dev/ffmpeg/builds/) 6.0+ 和 [MKVToolNix](https://mkvtoolnix.download/) 80+。

```powershell
python -m pip install -r requirements.txt
python main.py
```

也可以双击 `Film.vbs` 启动。运行测试：

```powershell
python -B -m unittest discover -s tests
python -B tools/run_acceptance.py --suite functional --temporary
```

各项功能、设置和测试命令见 [使用说明](docs/使用说明.md)。

## 已知限制

- 只支持 Windows；NVENC 需要 NVIDIA 显卡，VapourSynth 和 dovi_tool 需另行安装。
- 只处理无加密的蓝光目录和 ISO，不包含解密功能。
- 不支持双层 Dolby Vision（Profile 7）、Dolby Vision 转 AV1，以及对 HDR / DV 来源降噪或烧录字幕。
- 重新编码不支持保留 HDR10+ 动态元数据，会被拦截；可用无损封装。
- 只检查文件和元数据，没有验证各种播放器、电视上的 HDR / DV 实际显示效果。

---

界面小图标由 `tools/build_theme_assets.py` 从 Qt 自带的 Fusion 图标生成。剧集信息来自 TMDB；本项目使用 TMDB API，但未获 TMDB 认可或认证。

代码供作品展示，保留所有权利。
