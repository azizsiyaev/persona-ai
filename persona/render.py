"""Template reel: owner's photos and videos, 9:16, with the shop name, offer, price and call to action.

Pure ffmpeg, no network. Text goes through textfile= so no escaping problems with quotes or Cyrillic.
"""
import random
import shutil
import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path

W, H, FPS = 1080, 1920, 30
PHOTO_SECONDS = 3.0
VIDEO_SECONDS = 4.0
MAX_ITEMS = 6


class RenderError(Exception):
    pass


@dataclass
class ReelText:
    title: str  # shop name, top of the screen the whole time
    hook: str  # offer or description, bottom, first half
    price: str  # e.g. "Стрижка 80 000 сум", bottom, second half
    cta: str  # e.g. "Запись в Telegram: @persona_bot", bottom, second half


@dataclass
class MediaItem:
    path: Path
    kind: str  # photo | video


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RenderError(proc.stderr[-1500:])


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg"))


def _cover() -> str:
    return f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1"


def _segment(item: MediaItem, out: Path, index: int) -> float:
    if item.kind == "video":
        dur = VIDEO_SECONDS
        vf = f"{_cover()},fps={FPS},format=yuv420p"
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(item.path), "-t", str(dur), "-an", "-vf", vf]
    else:
        dur = PHOTO_SECONDS
        frames = int(dur * FPS)
        # Slow push-in, alternating direction, so photos feel alive.
        zoom = "min(zoom+0.0012,1.12)" if index % 2 == 0 else "if(eq(on,0),1.12,max(zoom-0.0012,1))"
        vf = (
            f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},"
            f"zoompan=z='{zoom}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS},"
            "setsar=1,format=yuv420p"
        )
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(item.path), "-t", str(dur), "-vf", vf]
    _run(cmd + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS), str(out)])
    return dur


def _blank(out: Path, seconds: float = 8.0) -> float:
    """No media from the owner yet: a dark animated gradient as background."""
    src = f"gradients=s={W}x{H}:c0=0x1d1b4f:c1=0xb83280:speed=0.02:d={seconds}:r={FPS}"
    _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-vf", "format=yuv420p",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(out)])
    return seconds


def _textfile(work: Path, name: str, text: str, width: int) -> Path:
    path = work / f"{name}.txt"
    wrapped = "\n".join(textwrap.fill(line, width) for line in text.strip().splitlines() if line.strip())
    path.write_text(wrapped, encoding="utf-8")
    return path


def _draw(path: Path, font: str, size: int, y: str, start: float, end: float) -> str:
    p = str(path).replace("\\", "/").replace(":", "\\:")
    f = font.replace(":", "\\:")
    return (
        f"drawtext=fontfile='{f}':textfile='{p}':fontsize={size}:fontcolor=white:line_spacing=12:expansion=none:"
        f"box=1:boxcolor=black@0.55:boxborderw=28:x=(w-text_w)/2:y={y}:"
        f"enable='between(t,{start:.2f},{end:.2f})'"
    )


def render_reel(
    items: list[MediaItem], text: ReelText, out: Path, font: str, music_dir: str = "", seed: int | None = None
) -> Path:
    """Render the reel to `out` (mp4, H.264 + AAC, 1080x1920). Returns `out`."""
    if not has_ffmpeg():
        raise RenderError("ffmpeg is not installed")
    rnd = random.Random(seed)
    work = out.parent / f"{out.stem}_work"
    work.mkdir(parents=True, exist_ok=True)
    try:
        segments, total = [], 0.0
        for i, item in enumerate(items[:MAX_ITEMS]):
            seg = work / f"seg{i}.mp4"
            try:
                total += _segment(item, seg, i)
                segments.append(seg)
            except RenderError:
                continue  # skip a broken file, keep the rest
        if not segments:
            seg = work / "blank.mp4"
            total = _blank(seg)
            segments = [seg]
        concat = work / "list.txt"
        concat.write_text("".join(f"file '{s.name}'\n" for s in segments))
        joined = work / "joined.mp4"
        _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(joined)])

        half = total / 2
        filters = [
            _draw(_textfile(work, "title", text.title, 18), font, 76, "h*0.10", 0, total),
            _draw(_textfile(work, "hook", text.hook, 24), font, 58, "h*0.68", 0.3, half),
            _draw(_textfile(work, "price", text.price, 24), font, 62, "h*0.64", half, total),
            _draw(_textfile(work, "cta", text.cta, 26), font, 50, "h*0.80", half, total),
        ]
        music = []
        tracks = sorted(Path(music_dir).glob("*.mp3")) if music_dir else []
        if tracks:
            music = ["-stream_loop", "-1", "-i", str(rnd.choice(tracks))]
        else:
            music = ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        fade = f"afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5"
        _run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(joined), *music,
             "-filter_complex", f"[0:v]{','.join(filters)}[v];[1:a]{fade}[a]",
             "-map", "[v]", "-map", "[a]", "-t", f"{total:.2f}",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS),
             "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart", str(out)]
        )
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)
