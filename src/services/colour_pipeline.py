"""Explicit HDR-to-SDR conversion; never substitute output tags for tone mapping."""

# Linear-light float processing is required by FFmpeg's CPU tonemap filter.
# https://ffmpeg.org/ffmpeg-filters.html#tonemap
SDR_FILTER = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=2,zscale=t=bt709:m=bt709:r=tv,format=yuv420p,"
    "sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA,"
    "sidedata=mode=delete:type=CONTENT_LIGHT_LEVEL"
)


def apply_sdr_filter(cmd: list[str]) -> list[str]:
    result = list(cmd)
    for option in ("-hwaccel", "-hwaccel_output_format"):
        if option in result:
            index = result.index(option)
            del result[index:index + 2]
    if "-filter_complex" in result:
        raise ValueError("HDR conversion with a complex denoiser is not supported")
    if "-vf" in result:
        index = result.index("-vf") + 1
        result[index] = SDR_FILTER + "," + result[index].replace("scale_cuda=", "scale=")
    else:
        result[-1:-1] = ["-vf", SDR_FILTER]
    return result
