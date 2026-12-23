"""把 FFmpeg / VapourSynth 的 stderr 翻译为更友好的中文错误信息。"""
from __future__ import annotations


VS_PLUGIN_NAMES = {
    "bm3d":    ("bm3d",     "vs-bm3d"),
    "vbm3d":   ("bm3dcuda", "vs-bm3dcuda (需要 NVIDIA GPU)"),
    "knlm_cl": ("knlm",     "vs-knlm (KNLMeansCL)"),
    "mvtools":  ("mv",      "vs-mvtools"),
}


def friendly_ffmpeg_error(vf: str, stderr: str) -> str:
    """把 FFmpeg 的报错翻译为更易理解的中文消息。

    重要：只判定那些与当前滤镜 (``vf``) 真有关系的错误类别。FFmpeg stderr
    的版本横幅会自带 "opencl" 字样，单凭关键字判断会把无关错误误诊。
    """
    s = stderr.lower()
    vfl = (vf or "").lower()
    filter_name = vf.split("=")[0].split(",")[-1] if vf else ""

    if ("nothing was encoded" in s
            or "output file is empty" in s
            or "does not contain any stream" in s):
        return ("时间点超出视频时长，请将预览时间点设置在视频范围内。\n\n"
                f"FFmpeg 输出:\n{stderr[-400:]}")

    if "no such filter" in s or "unknown filter" in s or "filter not found" in s:
        return (f"当前 FFmpeg 不包含滤镜 '{filter_name}'。\n"
                "请升级到 gyan.dev 最新 full 版本，或换用其他降噪模式。\n\n"
                f"FFmpeg 输出:\n{stderr[-400:]}")

    if "opencl" in vfl and (
            "failed to" in s
            or "cannot load" in s
            or "no such device" in s
            or "device type not found" in s
            or "could not initialize" in s):
        return ("OpenCL 设备初始化失败。\n"
                "nlmeans_opencl 需要支持 OpenCL 的显卡驱动，请换用其他降噪模式。\n\n"
                f"FFmpeg 输出:\n{stderr[-400:]}")

    if ("subtitles=" in vfl or vfl.startswith("ass=")) and (
            "unable to" in s or "invalid" in s or "error applying option" in s
            or "could not load" in s):
        return ("字幕滤镜应用失败（路径或字幕文件本身有问题）。\n\n"
                f"FFmpeg 输出:\n{stderr[-600:]}")

    if "invalid option" in s or ("option" in s and "not found" in s):
        return f"FFmpeg 参数错误。\n\n{stderr[-600:]}"

    if not stderr:
        return "FFmpeg 未生成输出文件，且无错误信息（可能为格式不支持）。"

    return stderr[-800:]


def friendly_vs_error(method: str, log: str) -> str:
    """根据 vspipe 失败日志推断常见原因。"""
    plugin_ns, install_name = VS_PLUGIN_NAMES.get(method, ("", ""))
    if plugin_ns and (
        f"No attribute with the name {plugin_ns}" in log
        or "no attribute" in log.lower() and plugin_ns in log.lower()
    ):
        return (
            f"VapourSynth 插件未安装：{plugin_ns}\n\n"
            f"请安装 {install_name}，或在下拉菜单中选择其他降噪算法。\n\n"
            f"安装方法（VS 插件管理器）：\n"
            f"  vsrepo install {plugin_ns}"
        )
    if "No module named" in log or "import" in log.lower():
        return "VapourSynth 模块导入失败，请确认 VapourSynth 安装正确。\n\n" + log[-400:]
    return f"vspipe/ffmpeg 失败\n{log[-600:]}"
