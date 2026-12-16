"""Offline Windows storyboard preview. Run python -m src.preview [story.json]."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from functools import lru_cache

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
SAMPLE = {"title": "Find 13 in\nfour guesses", "narration": " ".join(LINES)}
FPS = 24
WHITE, MINT, DIM, BG = "#f6f3eb", "#5bffcb", "#9aafbf", "#081622"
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


def card(title, caption, idx, total, example):
    image = Image.new("RGB", (1080, 1920), BG)
    d = ImageDraw.Draw(image)
    d.text((90, 168), "AI VID    /    COMPUTING" if example else "AI VID    /    EXPLAINED",
           font=font(34), fill=MINT)
    d.text((960, 168), f"{idx+1:02} / {total:02}", font=font(34), fill=DIM, anchor="ra")
    for size in range(128, 35, -4):
        rows = wrap(title, size, 890)
        if len(rows)*size*1.2 <= 385 and all(font(size).getlength(r) <= 900 for r in rows):
            break
    for i, row in enumerate(rows):
        d.text((85, 295+i*size*1.16), row, font=font(size), fill=WHITE, anchor="lt")
    if example:
        for y in range(730, 1200, 36):
            for x in range(90, 975, 36):
                d.ellipse((x, y, x+3, y+3), fill="#234050")
    size = 62
    while size > 24 and (len(wrap(caption, size)) > 4 or
                         any(font(size).getlength(row) > 860 for row in wrap(caption, size))):
        size -= 2
    for i, row in enumerate(wrap(caption, size)):
        d.text((90, 1310+i*size*1.25), row, font=font(size), fill=WHITE, anchor="lt")
    d.line((90, 1630, 960, 1630), fill="#304558", width=8)
    return image


def animate(d, idx, t, example):
    if not example:
        for i in range(51):
            x = 90+17*i
            h = 15+145*abs(math.sin(3*t+i*.24)*math.sin(.061*i))
            d.rounded_rectangle((x, 925-h, x+9, 925+h), 4, fill=MINT)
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
        if idx in (2, 3, 4) and t > .43 + .025*abs(n-guess):
            alive &= n > guess if guess < 13 else n < guess
        col = MINT if selected else "#305569"
        if not alive:
            col = "#132636"
        x = 90+174*((n-1) % 5)
        y = 815+131*((n-1)//5)
        lift = int(12*math.sin(t*math.pi)) if selected and alive else 0
        d.rounded_rectangle((x, y-lift, x+158, y+114-lift), 22, fill=col)
        d.text((x+79, y+52-lift), str(n), anchor="mm", font=font(55),
               fill=("#446071" if not alive else BG if selected else WHITE))


def draw_example(d, text, progress):
    digits = re.findall(r"\d+", text)
    if not digits:
        return False
    n = int(digits[1] if text.startswith("A stack") else
            digits[-1] if text.startswith("An uncompressed") else digits[0])
    if not 8 <= n <= 15:
        return False
    k = min(n, int(progress*n)+1)
    if text.startswith("An unsigned"):
        label = f"{k} bits   /   {2**k:,} values"
        for i in range(n):
            x, y = 90+i%8*109, 840+i//8*135
            d.rounded_rectangle((x,y,x+93,y+108), 12, fill=MINT if i<k else "#284352")
            if i<k:
                d.text((x+46,y+50), str(int(progress*64) >> (k-i-1) & 1), anchor="mm", font=font(54), fill=BG)
    elif text.startswith("A complete"):
        label = f"{k} devices   /   {k*(k-1)//2} links"
        points = [(530+310*math.sin(i*2*math.pi/n),975+195*math.cos(i*2*math.pi/n)) for i in range(n)]
        for i, point in enumerate(points[:k]):
            for other in points[:i]:
                d.line([point,other],fill="#417383",width=3)
        for x,y in points[:k]:
            d.ellipse((x-14,y-14,x+14,y+14), fill=MINT)
    elif text.startswith(("A raw","A square","With equal")):
        cache = text.startswith("With equal")
        rows, cols = (4,5) if cache else (n,n)
        size = 410//rows
        label = f"{n} / 20 hits   =   {n*5}%" if cache else (
            f"{n} x {n} x 3   =   {n*n*3} bytes" if text.startswith("A raw") else f"3 x 3 filter   /   {n-2} x {n-2} output")
        pos = int(progress*(n-2)**2) % (n-2)**2
        for i in range(rows):
            for j in range(cols):
                x,y = 530-cols*size//2+j*size, 780+i*size
                active = i*cols+j<n if cache else i<k
                if text.startswith("A square"):
                    active = 0<=i-pos//(n-2)<3 and 0<=j-pos%(n-2)<3
                d.rectangle((x,y,x+size-4,y+size-4),fill=MINT if active else "#284352")
    elif text.startswith(("A file", "An uncompressed", "A binary")):
        if text.startswith("A binary"):
            label = f"{k} levels   /   {2**k-1:,} nodes"
        elif text.startswith("A file"):
            label = f"{k} seconds   /   {k} MB sent"
        else:
            label = f"{k} seconds   /   {32000*k:,} bytes"
        width = 840//n
        for i in range(n):
            x = 105+i*width
            ratio = 2**(i+1-n) if text.startswith("A binary") else (i+1)/n
            d.rectangle((x,1160-max(5,ratio*355),x+width-7,1160), fill=MINT if i<k else "#284352")
    elif text.startswith("A circular"):
        k = int(progress*(n+1))%n
        label = f"Slot {k}   /   next {(k+1)%n}"
        for i in range(n):
            x,y = 530+350*math.sin(i*2*math.pi/n),990-185*math.cos(i*2*math.pi/n)
            d.ellipse((x-37,y-37,x+37,y+37),fill=MINT if i==k else "#284352")
            d.text((x,y),str(i),fill=BG if i==k else WHITE,font=font(32),anchor="mm")
    elif text.startswith("A stack"):
        k = min(n,int(progress*(n+2))+1)-int(progress >= n/(n+2))-int(progress >= (n+1)/(n+2))
        label = f"Stack top   /   {k}"
        for i in range(k):
            y = 1190-i*400//n
            d.rectangle((300,y-400//n+4,760,y),fill=MINT if i==k-1 else "#284352")
    else:
        return False
    d.text((530,710),label,fill=WHITE,font=font(46),anchor="mm")
    return True


def render(story, output):
    """Render a narrated MP4. Arbitrary scripts use a kinetic text layout."""
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    example = story == SAMPLE
    lines = LINES if example else []
    if not example:
        for sentence in re.split(r"(?<=[.!?])\s+", story["narration"].strip()):
            words = sentence.split()
            lines.extend(" ".join(words[i:i+6]) for i in range(0, len(words), 6))
    if not lines:
        raise ValueError("Missing narration")
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        (root / "lines.json").write_text(json.dumps(lines), encoding="utf-8")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SPEECH],
                       cwd=root, check=True)
        counts = []
        with wave.open(str(root/"voice.wav"), "wb") as dest:
            for i in range(len(lines)):
                with wave.open(str(root/f"{i}.wav"), "rb") as src:
                    rate = src.getframerate()
                    if not i:
                        dest.setparams(src.getparams())
                    count = math.ceil(src.getnframes()*FPS/rate)
                    counts.append(count)
                    padding = round(count*rate/FPS)-src.getnframes()
                    dest.writeframes(src.readframes(src.getnframes()) +
                                     bytes(padding*src.getsampwidth()*src.getnchannels()))
        # Pipe lossless PNGs to limit Windows pipe traffic.
        import io
        cmd = [ffmpeg, "-loglevel", "error", "-f", "image2pipe", "-framerate", str(FPS),
               "-vcodec", "png", "-i", "-", "-i", "voice.wav", "-c:v", "libx264",
               "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac",
               "-ar", "48000", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
               "-movflags", "+faststart", "preview.mp4"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=root) as proc:
            frame = 0
            for i, (line, count) in enumerate(zip(lines, counts)):
                base = card(story["title"], line, i, len(lines), example)
                for j in range(count):
                    image = base.copy()
                    d = ImageDraw.Draw(image)
                    if not draw_example(d, story.get("worked_example", ""), (i+j/count)/len(lines)):
                        animate(d, i, j/count, example)
                    frame += 1
                    d.line((90, 1630, 90+870*frame/sum(counts), 1630), fill=MINT, width=8)
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG", compress_level=1)
                    proc.stdin.write(buffer.getbuffer())
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("FFmpeg failed")
        (root/"preview.mp4").replace(output)
    return output


if __name__ == "__main__":
    story = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if len(sys.argv)>1 else SAMPLE
    print(render(story, "output/preview.mp4"))

