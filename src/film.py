"""Full-resolution vertical photography, type and narration for Shorts."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from src.music_gen import build_voice_bgm_filter, prepare_background_music
from src.photography import commons_photos, nasa_photos
from src.process_utils import hidden_subprocess_kwargs
from src.render_guardrails import full_hd, audit_rendered_video

W, H, FPS = 1080, 1920, 30
ROOT = Path(__file__).resolve().parents[1]
GOLD, PAPER = "#ffd582", "#fffdf6"


def encoder():
    return os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"


@dataclass(frozen=True)
class Shot:
    start: float
    source: Path
    # Camera width as a fraction of the source's width, start and end.
    width: tuple[float, float]
    focus: tuple[float, float] = (.5, .5)
    travel: tuple[float, float] = (0., 0.)
    black_space: bool = False
    mask_footer: bool = False


def camera(shot, n, *, size=(W, H)):
    """Use a subpixel camera on a native-resolution source, never scale up."""
    W, H = size
    frame = cv2.imdecode(np.fromfile(shot.source, np.uint8), cv2.IMREAD_COLOR)
    if frame is None or not full_hd(frame.shape[1], frame.shape[0]):
        raise ValueError(f"Missing or sub-HD photograph: {shot.source.name}")
    h, w = frame.shape[:2]
    if not shot.black_space and (h < H or w < W):
        raise ValueError("Source cannot fill the frame at native resolution")
    # Prefilter very large originals once before moving the camera.
    shrink = min(1., 1.45 * W / (w * min(shot.width)))
    if shrink < 1 and (shot.black_space or h * shrink >= H):
        frame = cv2.resize(frame, None, fx=shrink, fy=shrink, interpolation=cv2.INTER_AREA)
        h, w = frame.shape[:2]
    if shot.black_space:
        # Feather the black field of astronomical plates outside the subject.
        edge = max(12, h//16)
        fade = np.linspace(0,1,edge,dtype=np.float32)[:,None,None]
        frame[:edge] = frame[:edge]*fade
        frame[-edge:] = frame[-edge:]*fade[::-1]
        if W > H:
            outer = max(12, w//20)
            alpha = np.linspace(0,1,outer,dtype=np.float32)[None,:,None]
            frame[:,:outer] = frame[:,:outer] * alpha
            frame[:,-outer:] = frame[:,-outer:] * alpha[:,::-1]
        if shot.mask_footer:
            frame[-max(1, h//41):] = 0
            frame[-edge:-max(1, h//41)] = frame[-edge:-max(1,h//41)] * np.linspace(
                1,0,edge-max(1,h//41),dtype=np.float32)[:,None,None]
    for i in range(n):
        u = i / max(n - 1, 1)
        ease = u * .55 + .45 * u * u * (3 - 2*u)
        frac = shot.width[0] * (1-ease) + shot.width[1] * ease
        s = min(1., W / (w * frac))
        x, y = ((a + b * ease) * size for a, b, size in zip(shot.focus, shot.travel, (w, h)))
        dx, dy = W / 2 - x * s, H / 2 - y * s
        if not shot.black_space:
            s = max(s, W / w, H / h)
            dx = min(0, max(W - w*s, W / 2 - x*s))
            dy = min(0, max(H - h*s, H / 2 - y*s))
        yield cv2.warpAffine(frame, np.float32([[s, 0, dx], [0, s, dy]]), (W,H),
                             flags=cv2.INTER_LINEAR, borderValue=(0,0,0))


@lru_cache(maxsize=80)
def _font(size, kind):
    name = {"bold": "segoeuib.ttf", "label": "seguisb.ttf", "serif": "georgia.ttf"}[kind]
    try:
        return ImageFont.truetype(str(Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts" / name), size)
    except OSError:
        return ImageFont.truetype("DejaVuSans-Bold.ttf" if kind == "bold" else "DejaVuSans.ttf", size)


@lru_cache(maxsize=90)
def lettering(line, size, kind, color, max_width):
    while size > 15 and _font(size, kind).getlength(line) > max_width:
        size -= 2
    f = _font(size, kind)
    l, t, r, b = f.getbbox(line)
    canvas = Image.new("RGBA", (r-l+44, b-t+44))
    d = ImageDraw.Draw(canvas)
    d.text((22-l, 26-t), line, font=f, fill=(0,0,0,255), stroke_width=5, stroke_fill="black")
    canvas = canvas.filter(ImageFilter.GaussianBlur(7))
    ImageDraw.Draw(canvas).text((22-l,22-t),line,font=f,fill=color,stroke_width=1,stroke_fill="#181719")
    rgba = np.array(canvas)
    a = rgba[:,:,3:4].astype(np.float32) / 255
    return rgba[:,:,2::-1] * a, 1 - a


def title(frame, line, y, size, color=PAPER, *, kind="bold", x=502, max_width=836, opacity=1.):
    opacity = max(0., min(1., opacity))
    fg, inv = lettering(line, size, kind, color, max_width)
    h,w = fg.shape[:2]
    left, top = x-w//2, int(y)-h//2
    area = frame[top:top+h,left:left+w]
    area[:] = fg*opacity + area*(1-opacity+opacity*inv)


def captions(frame, row, t, end):
    start, words = row
    lines = words.split("|")
    a = min(1., max(0., (t-start)*9), max(0., (end-t)*18))
    for j, line in enumerate(lines):
        title(frame, line.strip("~"), 1380 + (j-(len(lines)-1)/2)*83 + 11*(1-a),
              73, GOLD if line.startswith("~") else PAPER, opacity=a)


def photo_timeline(paths, beats, seconds):
    """Cut near spoken boundaries, alternate push and pull, and balance two-line captions."""
    if len(paths) < 4 or not beats:
        raise ValueError("Need four different photographs and timed narration")
    shots, lines = [], []
    for beat in beats:
        text = beat.text.replace("|", " ").strip()
        words = text.split()
        if len(words) > 1 and _font(73, "bold").getlength(text) > 825:
            split = min(range(1, len(words)), key=lambda n: abs(len(" ".join(words[:n])) - len(text)/2))
            text = " ".join(words[:split]) + "|~" + " ".join(words[split:])
        lines.append((beat.start_sec, text))
    count = min(len(paths)*2, max(1, round(seconds/4.7)))
    for i in range(count):
        start = min(lines, key=lambda row: abs(row[0] - i*seconds/count))[0] if i else 0.
        if i and (start - shots[-1].start < 2.5 or seconds - start < 2):
            continue
        path = paths[i % len(paths)]
        with Image.open(path) as im:
            wide = min(1., (W/H)*im.height/im.width)
            close = min(wide, max(W/im.width, wide*.78))
        zoom = (wide, close) if i % 2 == 0 else (close, wide)
        direction = 1 if i < len(paths) else -1
        shots.append(Shot(start, path, zoom, (.5-.05*direction, .5), (.1*direction, -.035)))
    return shots, lines


def try_photo_story(story, root, beats, voice, music, seconds, output):
    """Use a full-screen photographic edit only when enough suitable originals exist."""
    subject = str(story.get("subject") or story.get("clip_query") or story.get("topic") or "").strip()
    if not subject:
        return False
    limit = max(4, min(10, round(seconds/4.7)))
    photos = []
    if story.get("genre") in {"cosmos", "sci-fi"} or story.get("is_clip_farm"):
        photos = nasa_photos(subject, root, limit, vertical=True)
    if len(photos) < limit:
        photos.extend(commons_photos([subject], root, limit - len(photos), vertical=True))
    if len(photos) < max(4, math.ceil(seconds/10)):
        return False
    shots, lines = photo_timeline([p[0] for p in photos], beats, seconds)
    render_film(shots, lines, voice, seconds, output, music=music)
    used = {shot.source for shot in shots}
    credits = "\n".join(credit for path, _, credit in photos if path in used)
    story["description"] = story.get("description", "").strip() + "\n\nPhotography (cropped and animated)\n" + credits
    return True


def render_film(shots, lines, voice, seconds, output, *, effects=None, music=None):
    ff = encoder()
    output = Path(output).resolve()
    output.parent.mkdir(parents=True,exist_ok=True)
    cv2.setNumThreads(2)
    with tempfile.TemporaryDirectory(dir=output.parent) as td:
        tmp = Path(td)
        bed = music or prepare_background_music(seconds, "documentary", tmp, ff, ROOT)
        mix = build_voice_bgm_filter(1, 2, .18)
        target = tmp / "master.mp4"
        cmd = [ff, "-v","error","-nostdin","-f","rawvideo","-pix_fmt","bgr24",
               "-s","1080x1920","-framerate",str(FPS),"-i","pipe:0","-i",str(voice),"-i",str(bed),
               "-filter_complex",mix,"-map","0:v","-map","[aout]","-c:v","libx264",
               "-threads","4","-preset","veryfast","-crf","16","-profile:v","high",
               "-g","60","-pix_fmt","yuv420p","-vf","scale=out_color_matrix=bt709,setsar=1",
               "-colorspace","bt709","-color_primaries","bt709","-color_trc","bt709",
               "-c:a","aac","-b:a","256k","-ar","48000","-ac","2","-movflags","+faststart",
               "-t",f"{seconds:.4f}",str(target)]
        cuts = [round(s.start*FPS) for s in shots] + [math.ceil(seconds*FPS)]
        if not shots or cuts[0] != 0 or any(a>=b for a,b in zip(cuts,cuts[1:])):
            raise ValueError("Invalid camera timeline")
        next_line = 0
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, **hidden_subprocess_kwargs()) as proc:
            try:
                for j, shot in enumerate(shots):
                    n = cuts[j+1] - cuts[j]
                    for i, frame in enumerate(camera(shot,n)):
                        t = (cuts[j]+i)/FPS
                        if effects:
                            effects(frame,t,i/max(1,n-1),shot)
                        while next_line+1 < len(lines) and lines[next_line+1][0] <= t:
                            next_line += 1
                        if lines and lines[next_line][0] <= t:
                            end = lines[next_line+1][0] if next_line+1 < len(lines) else seconds
                            captions(frame,lines[next_line],t,end)
                        proc.stdin.write(memoryview(frame))
            finally:
                proc.stdin.close()
            if proc.wait():
                raise RuntimeError("Master encoding failed")
        audit_rendered_video(target, W, H, ff, min_duration_sec=seconds - .1)
        target.replace(output)
    return output
