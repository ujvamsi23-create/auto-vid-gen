"""Windows vertical video renderer with natural neural TTS, ambient audio bed, and genre visuals."""
import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

LINES = [
    "Can you find thirteen in four guesses?",
    "The numbers are sorted. Start in the middle.",
    "Eight is too low. Drop everything up to eight.",
    "Twelve is still too low. Keep the last three.",
    "Fourteen is too high. Only one number survives.",
    "Thirteen. Four guesses, instead of counting through thirteen numbers.",
    "That's binary search. Every miss cuts the search space at least in half.",
]
SAMPLE = {"title": "Find 13 in\nfour guesses", "narration": " ".join(LINES), "genre": "future-tech"}
FPS = 24
WHITE, MINT, DIM, BG = "#f6f3eb", "#5bffcb", "#9aafbf", "#081622"

THEMES = {
    "sci-fi": ("#070c1a", "#38bdf8", "#f59e0b", "#8ea4c8", "SCI-FI"),
    "mystery": ("#0d0814", "#fb7185", "#a78bfa", "#a092b8", "MYSTERY"),
    "history": ("#14100d", "#fbbf24", "#d97706", "#b8a898", "HISTORY"),
    "cosmos": ("#050b16", "#34d399", "#818cf8", "#8fa8bd", "COSMOS"),
    "future-tech": ("#081622", "#5bffcb", "#38bdf8", "#9aafbf", "FUTURE TECH"),
    "psychology": ("#140b18", "#f472b6", "#fb923c", "#b59eb8", "PSYCHOLOGY"),
    "explainer": ("#081622", "#5bffcb", "#38bdf8", "#9aafbf", "EXPLAINED"),
}

VOICE_BY_GENRE = {
    "sci-fi": ("en-US-AndrewMultilingualNeural", "+4%"),
    "mystery": ("en-US-BrianNeural", "+2%"),
    "history": ("en-GB-RyanNeural", "+3%"),
    "cosmos": ("en-US-AvaMultilingualNeural", "+3%"),
    "future-tech": ("en-US-EmmaMultilingualNeural", "+5%"),
    "psychology": ("en-US-ChristopherNeural", "+3%"),
    "explainer": ("en-US-AndrewMultilingualNeural", "+4%"),
}

AMBIENT_FREQS = {
    "sci-fi": (110.0, 164.81, 220.0),
    "mystery": (98.0, 116.54, 146.83),
    "history": (130.81, 196.0, 261.63),
    "cosmos": (146.83, 220.0, 293.66),
    "future-tech": (123.47, 185.0, 246.94),
    "psychology": (138.59, 207.65, 277.18),
    "explainer": (110.0, 164.81, 220.0),
}

SPEECH = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$v = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v.Rate = 1
$i = 0
foreach ($line in (Get-Content -Raw -Encoding UTF8 lines.json | ConvertFrom-Json)) {
    $v.SetOutputToWaveFile((Join-Path $pwd "$i.wav"))
    $v.Speak([string]$line)
    $v.SetOutputToNull()
    $i++
}
$v.Dispose()
"""


def _theme_for_story(story: dict) -> tuple[str, str, str, str, str]:
    genre = str(story.get("genre", "explainer")).strip().lower()
    return THEMES.get(genre, THEMES["explainer"])


def _voice_for_genre(genre: str) -> tuple[str, str]:
    override = os.getenv("EDGE_VOICE", "auto").strip()
    if override and override.lower() != "auto":
        return override, "+3%"
    return VOICE_BY_GENRE.get(genre.strip().lower(), VOICE_BY_GENRE["explainer"])


@lru_cache(None)
def font(size, bold=True):
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    return ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / name), size)


def wrap(text, size, width=860):
    lines = []
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}".strip()
            if line and font(size).getlength(candidate) > width:
                lines.append(line)
                line = word
            else:
                line = candidate
        lines.append(line)
    return lines


def card(title, caption, idx, total, example, story=None):
    bg, accent, _secondary, dim, genre_label = _theme_for_story(story or {})
    brand = os.getenv("CHANNEL_NAME", "Parallax Pulse").strip().upper()
    badge = f"{brand}   /   COMPUTING" if example else f"{brand}   /   {genre_label}"
    image = Image.new("RGB", (1080, 1920), bg)
    d = ImageDraw.Draw(image)
    d.text((90, 168), badge, font=font(32), fill=accent)
    d.text((960, 168), f"{idx+1:02} / {total:02}", font=font(32), fill=dim, anchor="ra")
    rows = [title]
    for size in range(118, 35, -4):
        rows = wrap(title, size, 890)
        if len(rows) * size * 1.2 <= 385 and all(font(size).getlength(r) <= 900 for r in rows):
            break
    for i, row in enumerate(rows):
        d.text((85, 295 + i * size * 1.16), row, font=font(size), fill=WHITE, anchor="lt")
    if example:
        for y in range(730, 1200, 36):
            for x in range(90, 975, 36):
                d.ellipse((x, y, x + 3, y + 3), fill="#234050")
    size = 64
    while size > 26 and (
        len(wrap(caption, size)) > 4
        or any(font(size).getlength(row) > 860 for row in wrap(caption, size))
    ):
        size -= 2
    for i, row in enumerate(wrap(caption, size)):
        d.text((90, 1310 + i * size * 1.25), row, font=font(size), fill=WHITE, anchor="lt")
    d.line((90, 1630, 960, 1630), fill="#304558", width=8)
    return image


def animate(d, idx, t, example, story=None, global_progress=0.0):
    if not example:
        genre = str((story or {}).get("genre", "explainer")).strip().lower()
        bg, accent, secondary, dim, _ = _theme_for_story(story or {})
        cx, cy = 540, 945

        if genre == "sci-fi":
            # Starfield + rotating orbital telemetry rings
            for k in range(28):
                sx = 110 + ((k * 137) % 860)
                sy = 710 + ((k * 97) % 470)
                r = 2 + ((k + idx) % 3)
                d.ellipse((sx - r, sy - r, sx + r, sy + r), fill=dim if k % 2 else accent)
            for ring_idx, radius in enumerate((195, 135, 72)):
                d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#26405c", width=3)
                ang = (global_progress * 6.28 * (1 + ring_idx * 0.5)) + ring_idx
                px = cx + radius * math.cos(ang)
                py = cy + radius * math.sin(ang)
                col = accent if ring_idx % 2 == 0 else secondary
                d.ellipse((px - 10, py - 10, px + 10, py + 10), fill=col)
            d.ellipse((cx - 18, cy - 18, cx + 18, cy + 18), fill=accent)
            return

        if genre == "mystery":
            # Sweeping radar rings & anomaly beacon
            for radius in (210, 150, 90):
                d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#2f2247", width=3)
            sweep = global_progress * 6.28 * 3.0
            d.line((cx, cy, cx + 210 * math.cos(sweep), cy + 210 * math.sin(sweep)), fill=accent, width=5)
            pulse = 18 + int(22 * abs(math.sin(t * math.pi * 2)))
            d.ellipse((cx - pulse, cy - pulse, cx + pulse, cy + pulse), outline=secondary, width=4)
            for k in range(6):
                a = k * math.pi / 3 + 0.4
                bx = cx + 150 * math.cos(a)
                by = cy + 150 * math.sin(a)
                d.ellipse((bx - 7, by - 7, bx + 7, by + 7), fill=accent if k == idx % 6 else dim)
            return

        if genre == "history":
            # Astrolabe / timeline rings
            for r_idx, radius in enumerate((205, 145, 85)):
                d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#3f3122", width=4)
                a = global_progress * math.pi * (2 if r_idx % 2 == 0 else -2)
                d.line(
                    (cx - radius * math.cos(a), cy - radius * math.sin(a), cx + radius * math.cos(a), cy + radius * math.sin(a)),
                    fill=secondary if r_idx else accent,
                    width=3,
                )
            for tick in range(12):
                a = tick * math.pi / 6
                d.ellipse(
                    (cx + 205 * math.cos(a) - 6, cy + 205 * math.sin(a) - 6, cx + 205 * math.cos(a) + 6, cy + 205 * math.sin(a) + 6),
                    fill=accent if tick <= (idx % 12) else "#3f3122",
                )
            return

        if genre == "cosmos":
            # Gravitational wave curves + orbiting bodies
            for wave_idx in range(3):
                pts = []
                for x in range(100, 981, 20):
                    y = cy + (wave_idx - 1) * 55 + 48 * math.sin((x * 0.015) + global_progress * 10 + wave_idx)
                    pts.append((x, y))
                d.line(pts, fill=accent if wave_idx == 1 else secondary, width=4)
            orb_x = cx + 240 * math.cos(global_progress * 6.28 * 2)
            orb_y = cy + 95 * math.sin(global_progress * 6.28 * 2)
            d.ellipse((orb_x - 16, orb_y - 16, orb_x + 16, orb_y + 16), fill=WHITE)
            return

        if genre == "psychology":
            # Dual harmonic focus waves
            for phase, col in ((0.0, accent), (1.57, secondary)):
                pts = []
                for x in range(110, 971, 18):
                    amp = 135 * math.sin((x - 110) / 860 * math.pi)
                    y = cy + amp * math.sin((x * 0.022) + global_progress * 9 + phase)
                    pts.append((x, y))
                d.line(pts, fill=col, width=5)
            return

        # Default / future-tech: animated neural mesh
        nodes = [
            (cx + int(220 * math.cos(k * math.pi / 4 + global_progress * 2)), cy + int(170 * math.sin(k * math.pi / 4 + global_progress * 2)))
            for k in range(8)
        ]
        for i, p1 in enumerate(nodes):
            for p2 in nodes[i + 1 :]:
                d.line((p1, p2), fill="#1b3a4f", width=2)
        active = idx % len(nodes)
        for i, (nx, ny) in enumerate(nodes):
            col = accent if i == active else (secondary if i == (active + 3) % len(nodes) else "#305569")
            r = 16 if i == active else 10
            d.ellipse((nx - r, ny - r, nx + r, ny + r), fill=col)
        d.ellipse((cx - 22, cy - 22, cx + 22, cy + 22), fill=accent)
        return

    lo, hi, guess, label = [
        (1, 15, 0, "TARGET   /   13"), (1, 15, 8, "01     CHECK THE MIDDLE"),
        (1, 15, 8, "01     8 < 13"), (9, 15, 12, "02     12 < 13"),
        (13, 15, 14, "03     14 > 13"), (13, 13, 13, "04     MATCH"),
        (13, 13, 13, "BINARY SEARCH"),
    ][idx]
    d.text((90, 693), label, fill=MINT, font=font(44))
    for n in range(1, 16):
        alive = lo <= n <= hi
        selected = n == guess
        if idx in (2, 3, 4) and t > .43 + .025 * abs(n - guess):
            alive &= n > guess if guess < 13 else n < guess
        col = MINT if selected else "#305569"
        if not alive:
            col = "#132636"
        x = 90 + 174 * ((n - 1) % 5)
        y = 815 + 131 * ((n - 1) // 5)
        lift = int(12 * math.sin(t * math.pi)) if selected and alive else 0
        d.rounded_rectangle((x, y - lift, x + 158, y + 114 - lift), 22, fill=col)
        d.text(
            (x + 79, y + 52 - lift),
            str(n),
            anchor="mm",
            font=font(55),
            fill=("#446071" if not alive else BG if selected else WHITE),
        )


def draw_example(d, text, progress):
    digits = re.findall(r"\d+", text)
    if not digits:
        return False
    n = int(
        digits[1]
        if text.startswith("A stack")
        else digits[-1]
        if text.startswith("An uncompressed")
        else digits[0]
    )
    if not 8 <= n <= 15:
        return False
    k = min(n, int(progress * n) + 1)
    if text.startswith("An unsigned"):
        label = f"{k} bits   /   {2**k:,} values"
        for i in range(n):
            x, y = 90 + i % 8 * 109, 840 + i // 8 * 135
            d.rounded_rectangle((x, y, x + 93, y + 108), 12, fill=MINT if i < k else "#284352")
            if i < k:
                d.text((x + 46, y + 50), str(int(progress * 64) >> (k - i - 1) & 1), anchor="mm", font=font(54), fill=BG)
    elif text.startswith("A complete"):
        label = f"{k} devices   /   {k*(k-1)//2} links"
        points = [(530 + 310 * math.sin(i * 2 * math.pi / n), 975 + 195 * math.cos(i * 2 * math.pi / n)) for i in range(n)]
        for i, point in enumerate(points[:k]):
            for other in points[:i]:
                d.line([point, other], fill="#417383", width=3)
        for x, y in points[:k]:
            d.ellipse((x - 14, y - 14, x + 14, y + 14), fill=MINT)
    elif text.startswith(("A raw", "A square", "With equal")):
        cache = text.startswith("With equal")
        rows, cols = (4, 5) if cache else (n, n)
        size = 410 // rows
        label = (
            f"{n} / 20 hits   =   {n*5}%"
            if cache
            else (f"{n} x {n} x 3   =   {n*n*3} bytes" if text.startswith("A raw") else f"3 x 3 filter   /   {n-2} x {n-2} output")
        )
        pos = int(progress * (n - 2) ** 2) % (n - 2) ** 2
        for i in range(rows):
            for j in range(cols):
                x, y = 530 - cols * size // 2 + j * size, 780 + i * size
                active = i * cols + j < n if cache else i < k
                if text.startswith("A square"):
                    active = 0 <= i - pos // (n - 2) < 3 and 0 <= j - pos % (n - 2) < 3
                d.rectangle((x, y, x + size - 4, y + size - 4), fill=MINT if active else "#284352")
    elif text.startswith(("A file", "An uncompressed", "A binary")):
        if text.startswith("A binary"):
            label = f"{k} levels   /   {2**k-1:,} nodes"
        elif text.startswith("A file"):
            label = f"{k} seconds   /   {k} MB sent"
        else:
            label = f"{k} seconds   /   {32000*k:,} bytes"
        width = 840 // n
        for i in range(n):
            x = 105 + i * width
            ratio = 2 ** (i + 1 - n) if text.startswith("A binary") else (i + 1) / n
            d.rectangle((x, 1160 - max(5, ratio * 355), x + width - 7, 1160), fill=MINT if i < k else "#284352")
    elif text.startswith("A circular"):
        k = int(progress * (n + 1)) % n
        label = f"Slot {k}   /   next {(k+1)%n}"
        for i in range(n):
            x, y = 530 + 350 * math.sin(i * 2 * math.pi / n), 990 - 185 * math.cos(i * 2 * math.pi / n)
            d.ellipse((x - 37, y - 37, x + 37, y + 37), fill=MINT if i == k else "#284352")
            d.text((x, y), str(i), fill=BG if i == k else WHITE, font=font(32), anchor="mm")
    elif text.startswith("A stack"):
        k = min(n, int(progress * (n + 2)) + 1) - int(progress >= n / (n + 2)) - int(progress >= (n + 1) / (n + 2))
        label = f"Stack top   /   {k}"
        for i in range(k):
            y = 1190 - i * 400 // n
            d.rectangle((300, y - 400 // n + 4, 760, y), fill=MINT if i == k - 1 else "#284352")
    else:
        return False
    d.text((530, 710), label, fill=WHITE, font=font(46), anchor="mm")
    return True


async def _edge_synth_batch(lines: list[str], root: Path, voice: str, rate: str) -> None:
    import edge_tts

    sem = asyncio.Semaphore(4)

    async def _one(idx: int, text: str) -> None:
        async with sem:
            out_mp3 = root / f"{idx}.mp3"
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            await comm.save(str(out_mp3))

    await asyncio.gather(*(_one(i, line) for i, line in enumerate(lines)))


def _synthesize_lines(lines: list[str], root: Path, ffmpeg: str, genre: str) -> None:
    tts_engine = os.getenv("TTS_ENGINE", "edge").strip().lower()
    if tts_engine != "windows":
        try:
            voice, rate = _voice_for_genre(genre)
            asyncio.run(_edge_synth_batch(lines, root, voice, rate))
            for i in range(len(lines)):
                subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-loglevel",
                        "error",
                        "-i",
                        str(root / f"{i}.mp3"),
                        "-ar",
                        "48000",
                        "-ac",
                        "1",
                        "-c:a",
                        "pcm_s16le",
                        str(root / f"{i}.wav"),
                    ],
                    check=True,
                )
            return
        except Exception as exc:
            print(f"Neural edge-tts unavailable ({exc}); falling back to Windows speech.")

    (root / "lines.json").write_text(json.dumps(lines), encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SPEECH], cwd=root, check=True)


def render(story, output):
    """Render a narrated MP4 with natural neural voice, ambient synth bed, and genre-themed visuals."""
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    example = story == SAMPLE
    genre = str(story.get("genre", "explainer")).strip().lower()
    _, accent, _, _, _ = _theme_for_story(story)
    lines = LINES if example else []
    if not example:
        for sentence in re.split(r"(?<=[.!?])\s+", story["narration"].strip()):
            words = sentence.split()
            lines.extend(" ".join(words[i : i + 5]) for i in range(0, len(words), 5))
    if not lines:
        raise ValueError("Missing narration")
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        _synthesize_lines(lines, root, ffmpeg, genre)

        counts = []
        with wave.open(str(root / "voice.wav"), "wb") as dest:
            for i in range(len(lines)):
                with wave.open(str(root / f"{i}.wav"), "rb") as src:
                    rate = src.getframerate()
                    if not i:
                        dest.setparams(src.getparams())
                    count = math.ceil(src.getnframes() * FPS / rate)
                    counts.append(count)
                    padding = round(count * rate / FPS) - src.getnframes()
                    raw = src.readframes(src.getnframes())
                    if padding > 0:
                        raw += bytes(padding * src.getsampwidth() * src.getnchannels())
                    elif padding < 0:
                        trim_bytes = abs(padding) * src.getsampwidth() * src.getnchannels()
                        raw = raw[:-trim_bytes] if trim_bytes < len(raw) else raw
                    dest.writeframes(raw)

        total_frames = max(1, sum(counts))
        f1, f2, f3 = AMBIENT_FREQS.get(genre, AMBIENT_FREQS["explainer"])
        # Procedural warm low-volume synth bed mixed under neural voiceover
        audio_filter = (
            f"aevalsrc='0.35*sin(2*PI*{f1}*t)+0.25*sin(2*PI*{f2}*t)+0.15*sin(2*PI*{f3}*t)':s=48000:c=mono,"
            "lowpass=f=360,volume=0.045[bgm];"
            "[1:a]aresample=48000[voice];"
            "[voice][bgm]amix=inputs=2:duration=first:normalize=0,"
            "loudnorm=I=-15:TP=-1.5:LRA=11[aout]"
        )

        import io

        cmd = [
            ffmpeg,
            "-loglevel",
            "error",
            "-f",
            "image2pipe",
            "-framerate",
            str(FPS),
            "-vcodec",
            "png",
            "-i",
            "-",
            "-i",
            "voice.wav",
            "-filter_complex",
            audio_filter,
            "-map",
            "0:v",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            "preview.mp4",
        ]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=root) as proc:
            frame = 0
            for i, (line, count) in enumerate(zip(lines, counts)):
                base = card(story["title"], line, i, len(lines), example, story=story)
                for j in range(count):
                    image = base.copy()
                    d = ImageDraw.Draw(image)
                    global_progress = frame / total_frames
                    if not draw_example(d, story.get("worked_example", ""), (i + j / count) / len(lines)):
                        animate(d, i, j / count, example, story=story, global_progress=global_progress)
                    frame += 1
                    d.line((90, 1630, 90 + 870 * frame / total_frames, 1630), fill=accent, width=8)
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG", compress_level=1)
                    proc.stdin.write(buffer.getbuffer())
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("FFmpeg failed")
        (root / "preview.mp4").replace(output)
    return output


if __name__ == "__main__":
    story = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if len(sys.argv) > 1 else SAMPLE
    print(render(story, "output/preview.mp4"))
