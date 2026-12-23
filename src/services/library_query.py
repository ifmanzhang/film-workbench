"""One aggregated library query, with literal directory matching."""


def library_rows(conn, *, directory=None, media_id=None):
    where, args = "", []
    if media_id is not None:
        where, args = " WHERE m.id=?", [media_id]
    elif directory is not None:
        base = str(directory).rstrip("/\\")
        literal = base.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        where = " WHERE (m.path LIKE ? ESCAPE '!' OR m.path LIKE ? ESCAPE '!' OR m.path=?)"
        args = [literal + "\\%", literal + "/%", base]
    return conn.execute("""
        SELECT m.*, count(s.id) AS stream_count,
            sum(CASE WHEN s.stream_type='video' THEN 1 ELSE 0 END) AS video_count,
            sum(CASE WHEN s.stream_type='subtitle' THEN 1 ELSE 0 END) AS subtitle_count,
            max(CASE WHEN s.stream_type='video' THEN s.width END) AS width,
            max(CASE WHEN s.stream_type='video' THEN s.height END) AS height,
            group_concat(CASE WHEN s.stream_type='video' THEN s.hdr_format END) AS hdr
        FROM media_files m LEFT JOIN media_streams s ON s.media_id=m.id
    """ + where + " GROUP BY m.id ORDER BY m.id", args).fetchall()


def hdr_class(row):
    hdr = (row.get("hdr") or "").lower()
    if "dolby" in hdr or hdr == "dv":
        return "DV"
    if "hlg" in hdr:
        return "HLG"
    if any(marker in hdr for marker in ("hdr", "pq", "2084", "2086")):
        return "HDR10"
    return "SDR" if row.get("video_count") else "unknown"


def resolution_class(row):
    width, height = row.get("width") or 0, row.get("height") or 0
    if not width or not height:
        return "unknown"
    if width >= 3840 or height >= 2160:
        return "2160"
    if width >= 1920 or height >= 1080:
        return "1080"
    return "below1080"
