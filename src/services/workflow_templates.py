"""Conservative starting points, not device playback certifications."""
import copy

TEMPLATES = {
    "archive": ("无损归档", "remux", {"config_version": 2, "keep_subtitles": True, "keep_attachments": True,
                                      "keep_chapters": True, "feature_tags": ["归档"]}),
    "desktop": ("桌面高质量", "transcode", {"config_version": 2, "codec": "libx265", "cq": 20,
                                            "hdr_mode": "preserve", "audio_mode": "copy", "feature_tags": ["桌面"]}),
    "mobile": ("手机兼容副本", "downsample", {"config_version": 2, "codec": "libx265", "cq": 25,
                                             "resolution": "1920:-2", "only_downscale": True,
                                             "hdr_mode": "sdr", "audio_mode": "aac_stereo", "feature_tags": ["手机副本"]}),
}


def workflow_template(key):
    name, operation, params = TEMPLATES[key]
    return name, operation, copy.deepcopy(params)
