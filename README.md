**中文** | [English](README.en.md)

# Film · 影视文件处理工作台

[![测试](https://github.com/ifmanzhang/film-workbench/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ifmanzhang/film-workbench/actions/workflows/tests.yml)

**用一个桌面应用批量完成视频的封装、转码、降噪和字幕处理，并在输出前逐项检查结果。**

作者：张一蕃 · [作品集](https://yifanzhang.dev)

![操作演示：选择文件、预览降噪前后画面、提交前检查、批量处理](docs/images/demo.webp)

> 演示为真实处理过程，素材是程序生成的 8 秒视频，等待渲染和排队的过程已快进。

**为什么做它**：FFmpeg 等命令行工具返回“成功”，不代表结果正确。音轨语言丢失、10-bit 变 8-bit、HDR 信号消失，往往到播放时才发现。Film 按来源和所选设置逐项检查输出，出现意外差异就报错，不生成正式文件。

<details>
<summary>更多界面：媒体库、处理设置、任务队列（演示数据）</summary>

![媒体库：目录、文件列表和轨道详情](docs/images/01-媒体库.png)

![处理设置：预设、参数和画面预览](docs/images/02-处理设置.png)

![任务队列：进度、状态、重试和取消](docs/images/03-任务队列.png)

</details>

## 主要功能

| 功能 | 说明 |
|---|---|
| 封装 | 把普通视频、未加密的蓝光目录和 ISO 无损封装为 MKV，保留章节 |
| 转码与缩放 | H.265、AV1（AV1 需 RTX 40 系或更新的显卡）；默认保留 HDR10 / HLG，也可转为 SDR |
| Dolby Vision | 单层 HEVC（Profile 5、8.1）转码和缩放时保留逐帧元数据，见[说明与限制](docs/DOLBY_VISION.md) |
| 降噪 | hqdn3d、NLMeans、BM3D 等算法，安装 VapourSynth 后可用 MVTools；可对比处理前后的画面 |
| 字幕 | 软封装或烧录；按集自动匹配，可校准时间 |
| 批处理 | 参数预设、可暂停的任务队列、剧集名匹配 |

## 工作方式

Film 用 Python 和 PyQt6 编写，调用 FFmpeg、MKVToolNix 等工具处理视频，用 SQLite 保存媒体库和任务。

```text
选择文件 → 设置参数 / 预览 → 提交前检查 → 排队处理 → 与来源比对 → 生成正式文件
                               │                          │
                          不支持则拦截              不一致则报错并清理
```

- **宁可报错，也不输出可疑结果。** [输出校验](src/services/output_contract.py)比较时长、轨道、编码、位深、HDR 信号和语言标记。代价是每个任务多一次检测，少数能正常播放的文件也会被拒绝。
- **不悄悄丢弃元数据。** 遇到不支持的 HDR 或 Dolby Vision 组合，提交前就会拦截，不自动降级。
- **预览、检查和导出共用一套规则。** 三者都来自同一份[处理方案](src/services/processing_plan.py)，减少“预览正常、导出不同”的情况。
- **默认不改源文件。** 唯一例外是“默认轨道”功能，它按设计直接修改 MKV 标记。

## 测试

2026-12-23 在一台 Windows 11 电脑（RTX 4070 Ti SUPER）上的结果：

| 测试 | 结果 |
|---|---|
| 单元测试 | 363 项通过，每次推送到主分支后由 GitHub Actions 自动运行 |
| 处理流程检查：用数秒长的合成样本调用真实外部工具，含环境和数据安全检查 | 200 项通过，1 项未执行（TMDB 在线匹配需要 API key） |

**这一轮没有运行**：Dolby Vision、蓝光样本、完整界面流程、长片和压力测试。Dolby Vision 只在开发期间用公开短样本验证过元数据。

## 运行

需要 Windows、Python 3.11+、[FFmpeg](https://www.gyan.dev/ffmpeg/builds/) 6.0+ 和 [MKVToolNix](https://mkvtoolnix.download/) 80+。

```powershell
python -m pip install -r requirements.txt
python main.py
```

各项功能、设置和测试命令见[使用说明](docs/使用说明.md)。

## 已知限制

- 只支持 Windows。NVENC 编码需要 NVIDIA 显卡，VapourSynth 和 dovi_tool 需另行安装。
- 只处理未加密的蓝光，不包含解密功能。
- 不支持双层 Dolby Vision（Profile 7）、Dolby Vision 转 AV1，也不支持对 HDR / Dolby Vision 来源降噪或烧录字幕。
- 重新编码无法保留 HDR10+ 动态元数据，因此这类任务会被拦截；可改用无损封装。
- 只检查文件和元数据，没有验证播放器和电视上的实际显示效果。

## 版权

代码供作品展示，保留所有权利。剧集信息来自 TMDB；本项目使用 TMDB API，但未获 TMDB 认可或认证。
