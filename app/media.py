"""Kiểm tra file video bằng ffprobe/FFmpeg.

Chỉ kiểm tra kỹ thuật. Nội dung đúng hay sai (nguyên liệu, tay, tính liên tục) cần người xem.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

MANUAL_REVIEW = [
    "Đúng nguyên liệu, hành động và trình tự",
    "Tính liên tục của vật thể và bối cảnh",
    "Lỗi bàn tay, đồ vật, hình ảnh",
    "Lời thoại / âm thanh đúng yêu cầu",
]


class MediaToolError(Exception):
    pass


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise MediaToolError(f"Không tìm thấy {name} trong PATH.")
    return path


def _run(args: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def probe(path: Path) -> dict:
    result = _run([_tool("ffprobe"), "-v", "error", "-print_format", "json", "-show_format",
                   "-show_streams", str(path)], timeout=120)
    if result.returncode != 0:
        raise MediaToolError(result.stderr.strip()[:500] or "ffprobe không đọc được file")
    return json.loads(result.stdout)


def _rate(text: str) -> float | None:
    try:
        num, den = text.split("/")
        return round(int(num) / int(den), 3) if int(den) else None
    except (ValueError, AttributeError):
        return None


def _parse_aspect(text: str) -> float:
    w, h = text.split(":")
    return int(w) / int(h)


def qc_video(path: Path, *, expect_audio: bool = False, expected_duration: float | None = None,
             duration_tolerance: float = 1.0, aspect_ratio: str | None = None) -> dict:
    path = Path(path)
    errors: list[str] = []
    warnings: list[str] = []
    info: dict = {}

    def report():
        return {"file": str(path), "passed_automatic_checks": not errors, "errors": errors,
                "warnings": warnings, "info": info,
                "manual_review_required": MANUAL_REVIEW}

    if not path.is_file():
        errors.append("MISSING_FILE: file không tồn tại")
        return report()
    info["size_bytes"] = path.stat().st_size
    if info["size_bytes"] == 0:
        errors.append("EMPTY_FILE: file rỗng")
        return report()
    try:
        data = probe(path)
    except (MediaToolError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        errors.append(f"UNREADABLE: {exc}")
        return report()

    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        errors.append("NO_VIDEO_STREAM: không có luồng hình")
        return report()

    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    info.update(
        duration_seconds=round(duration, 3),
        width=video.get("width"), height=video.get("height"),
        fps=_rate(video.get("avg_frame_rate")),
        video_codec=video.get("codec_name"),
        audio_codec=audio.get("codec_name") if audio else None,
        has_audio=audio is not None,
    )
    if duration <= 0:
        errors.append("BAD_DURATION: không xác định được thời lượng")
    elif expected_duration is not None and abs(duration - expected_duration) > duration_tolerance:
        errors.append(f"DURATION_MISMATCH: {duration:.2f}s, yêu cầu {expected_duration}s")
    if aspect_ratio and info["width"] and info["height"]:
        actual = info["width"] / info["height"]
        rotation = next((d.get("rotation") for d in video.get("side_data_list", []) if "rotation" in d), 0)
        if abs(int(rotation or 0)) % 180 == 90:
            actual = 1 / actual
        if abs(actual / _parse_aspect(aspect_ratio) - 1) > 0.02:
            errors.append(f"ASPECT_MISMATCH: {info['width']}x{info['height']} không phải {aspect_ratio}")
    if expect_audio and audio is None:
        errors.append("NO_AUDIO: yêu cầu có tiếng nhưng không có luồng âm thanh")

    ffmpeg = _tool("ffmpeg")
    decode = _run([ffmpeg, "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"])
    if decode.returncode != 0 or decode.stderr.strip():
        errors.append(f"DECODE_ERROR: {decode.stderr.strip()[:300]}")

    black = _run([ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-an",
                  "-vf", "blackdetect=d=0.5:pix_th=0.10", "-f", "null", "-"])
    for start, end in re.findall(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)", black.stderr):
        warnings.append(f"Đoạn gần đen {start}s–{end}s (cần người xem, chưa chắc là lỗi)")
    if audio is not None:
        silence = _run([ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vn",
                        "-af", "silencedetect=noise=-50dB:d=1", "-f", "null", "-"])
        for start in re.findall(r"silence_start:\s*(-?[\d.]+)", silence.stderr):
            warnings.append(f"Đoạn im lặng từ {start}s (cần người nghe, chưa chắc là lỗi)")
    return report()


def write_report(report: dict, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# Ghép các clip cảnh thành một video hoàn chỉnh
# ---------------------------------------------------------------------------

def _tail(text: str, limit: int = 800) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text


def _even(value: float) -> int:
    value = int(round(value))
    return max(2, value - (value % 2))


def _clip_info(path: Path) -> dict:
    """Kích thước hiển thị (đã tính xoay), thời lượng và có tiếng hay không của một clip."""
    try:
        data = probe(path)
    except (MediaToolError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        raise MediaToolError(f"Không đọc được clip {path.name}: {exc}") from exc
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise MediaToolError(f"Clip {path.name} không có luồng hình.")
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    rotation = next((d.get("rotation") for d in video.get("side_data_list", []) if "rotation" in d), 0)
    if abs(int(rotation or 0)) % 180 == 90:
        width, height = height, width
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    if duration <= 0 or not width or not height:
        raise MediaToolError(f"Clip {path.name} không xác định được thời lượng hoặc kích thước.")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return {"width": width, "height": height, "duration": duration, "has_audio": has_audio}


def _ass_time(seconds: float) -> str:
    cs = max(0, int(round(float(seconds) * 100)))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_text(text: str) -> str:
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = text.replace("\\", "/").replace("{", "(").replace("}", ")")
    return text.replace("\n", "\\N")


def write_ass(subtitles: list[dict], target: Path, width: int, height: int, *, font: str = "Arial") -> Path:
    """Ghi phụ đề .ass (UTF-8): chữ trắng viền tối, giữa dưới, cỡ chữ theo chiều cao khung."""
    font_size = max(12, round(height * 0.055))
    outline = max(1, round(height / 300))
    margin_v = max(10, round(height * 0.07))
    margin_h = max(10, round(width * 0.06))
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font},{font_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,"
        f"1,{outline},1,2,{margin_h},{margin_h},{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for item in subtitles:
        start, end = float(item.get("start", 0)), float(item.get("end", 0))
        text = _ass_text(item.get("text", ""))
        if not text or end <= start:
            continue
        lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{text}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def _ffmpeg(args: list[str], what: str, *, cwd: Path | None = None, timeout: int = 1800) -> None:
    try:
        result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=timeout, cwd=str(cwd) if cwd else None)
    except subprocess.TimeoutExpired as exc:
        raise MediaToolError(f"{what}: FFmpeg chạy quá {timeout} giây nên đã dừng.") from exc
    if result.returncode != 0:
        raise MediaToolError(f"{what}: FFmpeg báo lỗi (mã {result.returncode}).\n{_tail(result.stderr)}")


def _card_graph(vf: str, cards: list[dict], first_input: int, width: int, height: int, fps: int,
                length: float) -> str:
    """Bộ lọc chèn ảnh minh chứng: nền clip tối nhẹ trong lúc hiện ảnh, ảnh co vừa ~84% x 60% khung, viền trắng."""
    box_w, box_h = _even(int(width * 0.84)), _even(int(height * 0.6))
    border = max(4, width // 90)
    fade = 0.25
    parts = [f"[0:v]{vf}[b0]"]
    for k, card in enumerate(cards):
        start = max(0.0, float(card["start"]))
        end = min(float(card["end"]), length)
        d = min(fade, (end - start) / 3)
        on = f"between(t,{start:.3f},{end:.3f})"
        parts.append(
            f"[{first_input + k}:v]scale={box_w}:{box_h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad=iw+{2 * border}:ih+{2 * border}:{border}:{border}:color=white,format=rgba,fps={fps},"
            f"fade=t=in:st={start:.3f}:d={d:.3f}:alpha=1,fade=t=out:st={end - d:.3f}:d={d:.3f}:alpha=1[c{k}]")
        parts.append(f"[b{k}]drawbox=x=0:y=0:w=iw:h=ih:color=black@0.45:t=fill:enable='{on}'[d{k}]")
        parts.append(f"[d{k}][c{k}]overlay=x=(W-w)/2:y=(H-h)/2:eof_action=pass:enable='{on}'[b{k + 1}]")
    parts.append(f"[b{len(cards)}]format=yuv420p[vout]")
    return ";".join(parts)


def assemble(clips: list[Path], target: Path, *, size: tuple[int, int] | None = None, fps: int = 30,
             subtitles: list[dict] | None = None, work_dir: Path | None = None,
             aspect_ratio: str | None = None, segments: list[dict] | None = None,
             duration_tolerance: float = 1.0, overlays: list[list[dict]] | None = None,
             narration: list[Path | None] | None = None, narration_lead: float = 0.0) -> dict:
    """Ghép các clip cảnh thành một MP4 H.264/AAC (yuv420p, +faststart).

    Mỗi clip được chuẩn hoá (co vừa khung + viền giữa, fps, 48 kHz stereo; clip không tiếng thì thêm tiếng im
    lặng đúng thời lượng) vào work_dir rồi nối lại. Phụ đề (giây trên dòng thời gian cuối) được ghi thành .ass và
    in lên hình. Không bao giờ sửa hay xoá clip đầu vào; file đích được ghi qua file tạm rồi thay thế.

    segments: (tuỳ chọn) mỗi clip một {"in": giây bắt đầu, "use": số giây dùng}. Không có thì dùng trọn clip.
    Đoạn dùng không vượt quá phần còn lại của clip; thời lượng mong đợi khi kiểm tra = tổng đoạn thực dùng.

    overlays: (tuỳ chọn) mỗi clip một danh sách {"image": file ảnh, "start": giây, "end": giây} tính trong đoạn dùng
    của clip đó. Ảnh được giữ nguyên tỉ lệ, viền trắng, đặt giữa khung trên nền clip làm tối nhẹ, hiện/ẩn mờ dần.
    Tiếng của clip giữ nguyên.

    narration: (tuỳ chọn) mỗi clip một file lời đọc hoặc None. Khi có tham số này, tiếng gốc của MỌI clip bị bỏ hoàn
    toàn (để không có lời nói chồng lên nhau); cảnh None thì im lặng. Lời bắt đầu sau narration_lead giây. Lời không
    vừa đoạn dùng của cảnh → báo lỗi, không cắt lời và không tăng tốc.
    """
    clips = [Path(c) for c in (clips or [])]
    if not clips:
        raise MediaToolError("Không có clip nào để ghép.")
    for clip in clips:
        if not clip.is_file():
            raise MediaToolError(f"Không tìm thấy clip để ghép: {clip}")
    target = Path(target)
    if any(clip.resolve() == target.resolve() for clip in clips):
        raise MediaToolError("File đích trùng với một clip đầu vào; hãy chọn tên file khác.")
    ffmpeg = _tool("ffmpeg")
    infos = [_clip_info(c) for c in clips]
    if size:
        width, height = _even(size[0]), _even(size[1])
    else:
        width, height = _even(infos[0]["width"]), _even(infos[0]["height"])
    fps = int(fps) if fps and int(fps) > 0 else 30

    work_dir = Path(work_dir) if work_dir else target.parent / "_assemble_work"
    work_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)

    # tpad/apad kéo dài hình/tiếng nếu một luồng ngắn hơn; -t cắt đúng thời lượng clip để hình-tiếng luôn khớp.
    vf = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
          f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={fps},format=yuv420p,"
          f"tpad=stop_mode=clone:stop=-1")
    af = "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,apad"
    encode_v = ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                "-profile:v", "high", "-r", str(fps)]
    encode_a = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]

    if segments is not None and len(segments) != len(clips):
        raise MediaToolError("Số đoạn cắt không khớp số clip.")
    if overlays is not None and len(overlays) != len(clips):
        raise MediaToolError("Danh sách ảnh chèn không khớp số clip.")
    for group in overlays or []:
        for item in group or []:
            if not Path(item["image"]).is_file():
                raise MediaToolError(f"Không tìm thấy ảnh để chèn: {item['image']}")
    lead = max(0.0, float(narration_lead or 0))
    speech_seconds: list[float | None] = [None] * len(clips)
    if narration is not None:
        if len(narration) != len(clips):
            raise MediaToolError("Số file lời đọc không khớp số clip.")
        for index, voice_file in enumerate(narration):
            if voice_file is None:
                continue
            if not Path(voice_file).is_file():
                raise MediaToolError(f"Không tìm thấy file lời đọc: {voice_file}")
            speech_seconds[index] = float(probe(Path(voice_file)).get("format", {}).get("duration") or 0)
            if speech_seconds[index] <= 0:
                raise MediaToolError(f"File lời đọc rỗng hoặc không đọc được: {voice_file}")
    used: list[float] = []
    normalized: list[Path] = []
    for index, (clip, info) in enumerate(zip(clips, infos), start=1):
        out = work_dir / f"norm_{index:03d}.mp4"
        seg = (segments or [None] * len(clips))[index - 1] or {}
        start = max(0.0, float(seg.get("in") or 0))
        if start >= info["duration"]:
            raise MediaToolError(f"Điểm vào {start}s vượt quá độ dài clip {index} ({info['duration']:.2f}s).")
        length = info["duration"] - start
        if seg.get("use") is not None:
            length = min(length, float(seg["use"]))
        if length <= 0:
            raise MediaToolError(f"Đoạn dùng của clip {index} không hợp lệ.")
        used.append(length)
        duration = f"{length:.3f}"
        args = [ffmpeg, "-y", "-hide_banner", "-nostdin", "-v", "error"]
        if start > 0:
            args += ["-ss", f"{start:.3f}"]
        args += ["-i", str(clip.resolve())]
        spoken = speech_seconds[index - 1]
        if spoken is not None and lead + spoken > length + 0.05:
            raise MediaToolError(f"Lời đọc của cảnh {index} dài {spoken:.2f}s (cộng {lead:.2f}s chờ đầu cảnh) không vừa "
                                 f"đoạn hình {length:.2f}s. Ứng dụng không cắt lời và không tăng tốc.")
        audio_filter = af
        extra_audio = True      # tiếng lấy từ đầu vào thứ hai (lời đọc hoặc im lặng), không phải từ clip
        if spoken is not None:
            args += ["-i", str(Path(narration[index - 1]).resolve())]
            if lead:
                audio_filter = af.replace(",apad", f",adelay={int(round(lead * 1000))}:all=1,apad")
        elif narration is not None or not info["has_audio"]:
            args += ["-f", "lavfi", "-t", duration, "-i", "anullsrc=r=48000:cl=stereo"]
        else:
            extra_audio = False
        audio_map = "1:a:0" if extra_audio else "0:a:0"
        cards = [o for o in ((overlays or [None] * len(clips))[index - 1] or [])
                 if float(o["end"]) > float(o["start"]) >= 0 and float(o["start"]) < length]
        if cards:
            first_input = 2 if extra_audio else 1
            for card in cards:
                args += ["-loop", "1", "-framerate", str(fps), "-t", duration, "-i", str(Path(card["image"]).resolve())]
            graph = _card_graph(vf, cards, first_input, width, height, fps, length)
            args += ["-filter_complex", graph, "-map", "[vout]", "-map", audio_map]
        else:
            args += ["-map", "0:v:0", "-map", audio_map, "-vf", vf]
        args += ["-af", audio_filter, "-t", duration,
                 *encode_v, *encode_a, "-video_track_timescale", "90000", "-movflags", "+faststart",
                 str(out.resolve())]
        _ffmpeg(args, f"Chuẩn hoá clip {index} ({clip.name}) thất bại")
        normalized.append(out)

    list_file = work_dir / "concat_list.txt"
    list_file.write_text("".join(f"file '{p.name}'\n" for p in normalized), encoding="utf-8")

    subtitles_file: Path | None = None
    cues = [s for s in (subtitles or []) if str(s.get("text", "")).strip()]
    if cues:
        subtitles_file = write_ass(cues, work_dir / "subtitles.ass", width, height)

    temp = target.with_name(f".{target.stem}.assembling.mp4")
    if temp.exists():
        temp.unlink()
    args = [ffmpeg, "-y", "-hide_banner", "-nostdin", "-v", "error",
            "-f", "concat", "-safe", "0", "-i", list_file.name, "-map", "0:v:0", "-map", "0:a:0"]
    if subtitles_file:
        # Chạy trong work_dir và dùng tên file tương đối để tránh lỗi thoát dấu ":" của ổ đĩa Windows.
        args += ["-vf", f"ass={subtitles_file.name}", *encode_v, "-c:a", "copy"]
    else:
        args += ["-c", "copy"]
    args += ["-movflags", "+faststart", str(temp.resolve())]
    try:
        _ffmpeg(args, "Ghép video thất bại", cwd=work_dir)
        if not temp.is_file() or temp.stat().st_size == 0:
            raise MediaToolError("Ghép video thất bại: FFmpeg không tạo ra file kết quả.")
        os.replace(temp, target)
    except BaseException:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise

    expected = round(sum(used), 3)
    report = qc_video(target, expect_audio=True, expected_duration=expected, aspect_ratio=aspect_ratio,
                      duration_tolerance=duration_tolerance)
    report["segments_used_seconds"] = [round(u, 3) for u in used]
    report["inputs"] = [str(c) for c in clips]
    report["subtitles_file"] = str(subtitles_file) if subtitles_file else None
    return report
