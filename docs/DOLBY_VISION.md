# Dolby Vision 元数据保留

对单层 HEVC 来源做 HEVC NVENC / x265 转码或缩放时，Film 保留 Dolby Vision 逐帧元数据（RPU）。
开发期间用公开短样本验证过 Profile 5 和 Profile 8.1。验证的是元数据和时间戳，不是 Dolby 认证，也不代表显示效果。

## 安装

Windows x64：

```powershell
python tools/install_dovi_tool.py
```

脚本下载官方 dovi_tool 2.3.3，核对 SHA-256 后安装到 `%LOCALAPPDATA%/Film/tools/`；目标位置已有不同文件时拒绝替换。
也可以设置 `FILM_DOVI_TOOL_PATH`，或把官方程序放进 PATH。

MKVToolNix 需包含 `mkvmerge` 和 `mkvextract`。验证时使用 MKVToolNix 96.0 和 FFmpeg `2024-11-06-git-4047b887fc-full_build`。
x265 路径要求 FFmpeg 支持 `-dolbyvision` 选项：Film 会关闭编码器自带的 RPU 生成，改为注入核对过的源元数据。

## 导出流程与检查

1. 识别 Dolby Vision 配置，要求只有一条 HEVC 视频轨。
2. 用 dovi_tool 提取 RPU，核对数量与视频包时间戳一致。
3. 编码时不重复帧，要求输出为 10-bit，色彩信号与来源一致。
4. 缩放时同步换算 L5 有效画面区域的偏移，保留镜头范围。
5. 注入元数据，恢复视频时间戳，再把其他轨道、章节和附件复制进最终 MKV。
6. 从输出重新提取 RPU，与预期 RPU（含裁切、缩放改动）比较完整 SHA-256；Profile、帧数和相对时间戳也必须一致，才发布结果。

预览片段的视频裁切和 RPU 编辑使用同一组显示帧序号。为保证准确，这条路径从头解码到所选帧，长文件上比普通快速定位慢。

临时文件放在输出位置旁的专用目录，操作结束即删除。提取 RPU 使用管道，不完整复制原 HEVC 流；组装阶段需要额外空间存放编码后视频和临时封装。源文件不会被修改。

## 限制

- 未实现双层 Profile 7/FEL，以及 Dolby Vision 转 AV1。
- 对 DV 来源的降噪和硬字幕烧录会被拒绝，这需要单独的色彩管理流程；无损封装仍可使用。
- 可变帧率 DV、变化的非零黑边偏移、长片、其他 Profile 8 兼容模式，以及实机 DV/Atmos 播放没有完整验证。缩放换算有单元测试，但公开样本的偏移为零，不能证明动态黑边场景。
- RPU 缺失或不一致、帧数或时间变化、丢失 10-bit、缺少依赖、组装失败都会报错，不会悄悄降为 SDR。保留元数据不等于有损编码在视觉上无损。

## 参考

- [dovi_tool](https://github.com/quietvoid/dovi_tool)
- [RPU 编辑格式](https://github.com/quietvoid/dovi_tool/blob/main/docs/editor.md)
- [FFmpeg trim 滤镜](https://ffmpeg.org/ffmpeg-filters.html#trim)
- [Chromium 媒体测试样本来源](https://chromium.googlesource.com/chromium/src/+/main/media/test/data/README.md)

验收脚本固定使用 Chromium 样本版本 `bb103a307b5c91b9745d3e74ad5401e50c1132b9`，下载的媒体不提交到仓库。
