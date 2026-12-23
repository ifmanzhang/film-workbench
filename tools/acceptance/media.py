from __future__ import annotations

def seed(a):
    root = a.root / "fixtures"
    root.mkdir()
    srt = root / "Film.S01E01.eng.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,800\nFILM ACCEPTANCE 01\n", encoding="utf-8")
    ass = root / "Film.S01E01.[\u4e2d\u6587] space.ass"
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 384\nPlayResY: 216\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, "
        "Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Microsoft YaHei,22,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,1,0,2,10,10,12,1\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:02.80,Default,,0,0,0,,\u5b57\u5e55\u9a8c\u6536 FILM 01\n",
        encoding="utf-8",
    )
    chapters = root / "chapters.txt"
    chapters.write_text(
        ";FFMETADATA1\ntitle=Film acceptance\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1500\ntitle=Opening\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1500\nEND=3000\ntitle=Ending\n",
        encoding="utf-8",
    )
    attachment = root / "attachment.txt"
    attachment.write_text("Film attachment preservation acceptance\n", encoding="utf-8")
    base = root / "Film.S01E01.mkv"
    a.command([
        a.ffmpeg, "-v", "error", "-n", "-f", "lavfi", "-i",
        "testsrc2=size=384x216:rate=12:duration=3,noise=alls=12:allf=t:all_seed=7",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=3",
        "-i", srt, "-i", ass, "-i", chapters,
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-map", "4:s",
        "-map_metadata", "5", "-map_chapters", "5", "-c:v", "libx264", "-preset", "ultrafast",
        "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "copy",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=chi",
        "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=chi",
        "-disposition:a:0", "default", "-disposition:a:1", "0",
        "-disposition:s:0", "default", "-disposition:s:1", "0",
        "-attach", attachment, "-metadata:s:t:0", "mimetype=text/plain",
        "-metadata:s:t:0", "filename=attachment.txt", base,
    ])
    a.fixtures.update(base=base, srt=srt, ass=ass)
    for ext, opts in {
        "mp4": ["-c", "copy"], "mov": ["-c", "copy"], "m4v": ["-c", "copy"],
        "ts": ["-c", "copy"], "m2ts": ["-c", "copy", "-mpegts_m2ts_mode", "1"],
        "avi": ["-c:v", "mpeg4", "-c:a", "mp3"],
        "wmv": ["-c:v", "wmv2", "-c:a", "wmav2"],
    }.items():
        path = root / f"format.{ext}"
        a.command([a.ffmpeg, "-v", "error", "-n", "-i", base,
                   "-map", "0:v:0", "-map", "0:a:0", *opts, path])
        a.fixtures[ext] = path
    silent = root / "silent.mkv"
    a.command([a.ffmpeg, "-v", "error", "-n", "-i", base, "-map", "0:v:0", "-c", "copy", silent])
    a.fixtures["silent"] = silent
    flac = root / "audio.flac"
    a.command([a.ffmpeg, "-v", "error", "-n", "-i", base, "-map", "0:a:0", "-c:a", "flac", flac])
    a.fixtures["flac"] = flac
    hdr = root / "hdr10.mkv"
    a.command([a.ffmpeg, "-v", "error", "-n", "-i", base, "-map", "0:v:0",
               "-vf", "format=yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast",
               "-x265-params", "log-level=error:pools=4:hdr10=1:repeat-headers=1:"
               "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
               "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):"
               "max-cll=1000,400", "-color_primaries", "bt2020", "-color_trc", "smpte2084",
               "-colorspace", "bt2020nc", hdr])
    video = next(s for s in a.probe(hdr)["streams"] if s["codec_type"] == "video")
    assert video["pix_fmt"] == "yuv420p10le", "HDR fixture is not 10-bit"
    assert video.get("color_transfer") == "smpte2084", "HDR fixture has no PQ tag"
    assert video.get("color_primaries") == "bt2020", "HDR fixture has no BT.2020 tag"
    a.fixtures["hdr"] = hdr
    return {name: str(path.relative_to(a.root)) for name, path in a.fixtures.items()}
