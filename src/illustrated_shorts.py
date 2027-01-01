"""Original Full HD motion illustrations for narrated vertical stories without stock coverage."""

from __future__ import annotations

import itertools
import math
import os
import re
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import cv2 as cv
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.process_utils import hidden_subprocess_kwargs
from src.render_guardrails import audit_rendered_video, validate_pre_render_package

W, H, FPS = 1080, 1920, 30
MISSING = "No matching Full HD footage or photographic sequence"
_THEMES = {
    "beacon": r"lighthouse|beacon",
    "sea": r"maritime|sea|coast|ocean|sailors?|boats?|navigation",
    "freight": r"tariffs?|imports?|exports?|containers?|ports?|cargo|freight|customs|supply chain",
    "shift": r"work shifts?|zero[- ]hours?|clocks?|schedules?|employment|working time|time zones?",
    "food": r"food|famine|grains?|harvests?|wheat|lentils?|crops?|flour",
    "contacts": r"ebola|contact tracing|outbreak|epidemic|infection",
    "space": r"planets?|galax\w+|space|lunar|cosmos|orbit\w*|stars?|astronom\w*",
}


def theme_for(story):
    if story.get("mode") or story.get("is_clip_farm") or story.get("format") != "9:16":
        return None
    if story.get("visual_review") not in (None, "", MISSING):
        return None
    heading = " ".join(str(story.get(k, "")) for k in ("subject", "title", "topic"))
    # An analogy in the narration is a poor signal for the actual subject.
    for name, terms in _THEMES.items():
        if re.search(r"\b(?:" + terms + r")\b", heading, re.IGNORECASE):
            return name
    return "type" if story.get("scenes") else None


def color(hex_color):
    return tuple(bytes.fromhex(hex_color)[::-1])


INK, BONE, SUN, RED = (color(v) for v in ("0b1827", "fff3d8", "ffbc51", "ee613f"))
MINT, DEEP, SKY = (color(v) for v in ("8de4cd", "153452", "4e8ba5"))


def poly(im, shape, fill):
    cv.fillPoly(im, [np.int32(shape)], fill, cv.LINE_AA)


def line(im, a, b, pen, w=3):
    cv.line(im, a, b, pen, w, cv.LINE_AA)


def circle(im, point, r, fill, w=-1):
    cv.circle(im, point, r, fill, w, cv.LINE_AA)


def rect(im, x, y, w, h, fill):
    cv.rectangle(im, (x, y), (x + w, y + h), fill, -1)


def backdrop(theme):
    horizon = {
        "sea": "f18c60",
        "beacon": "407991",
        "freight": "edae68",
        "shift": "45668e",
        "contacts": "1e827c",
        "food": "be6e43",
        "space": "473f88",
        "type": "1b4857",
    }[theme]
    stops = [INK, color("0e2036"), color(horizon), DEEP, INK]
    ramp = np.uint8([np.interp(np.arange(H), [0, 510, 1190, 1510, H], col) for col in zip(*stops)]).T
    image = np.repeat(ramp[:, None, :], W, axis=1)
    rng = np.random.default_rng(37)
    if theme in ("beacon", "sea", "space"):
        for x, y, r in rng.integers([0, 80, 1], [W, 1110, 4], (240 if theme == "space" else 80, 3)):
            circle(image, (int(x), int(y)), int(r), SKY if r < 3 else BONE)
    else:
        for y in range(600, 1450, 40):
            for x in range(20, W, 40):
                circle(image, (x, y), 1, SKY)
    return image


def ocean(im, t, scene, beacon):
    side = [1, -1, 1, -1, 1, -1][scene % 6]
    dx = int(30 * math.sin(t * 0.23))
    x = 525 + side * 205 + dx
    moon = (1060 - x, 800 if beacon else 1010)
    circle(im, moon, 92 if beacon else 178, BONE if beacon else SUN)
    if beacon:
        circle(im, (moon[0] - 32, moon[1] - 20), 84, color("284c65"))
    for j in range(3):
        base = 1120 + 66 * j
        ridge = [
            (i, int(base - 80 * math.sin(i * 0.008 + j * 1.7) - 45 * math.sin(0.019 * i + 0.3 * j)))
            for i in range(-50, 1150, 25)
        ]
        poly(im, ridge + [(1150, 1500), (-50, 1500)], (SKY, DEEP, INK)[j])
    if beacon:
        y = (763, 845, 682, 808, 743, 702)[scene % 6]
        poly(im, [(x - 153, 1220), (x - 90, 1130), (x + 85, 1140), (x + 165, 1250)], INK)
        poly(im, [(x - 46, y + 50), (x + 46, y + 50), (x + 81, 1160), (x - 81, 1160)], BONE)
        for i in (1, 3):
            a = int(y + 50 + i * (1110 - y) / 5)
            b = int(a + (1110 - y) / 5)
            w = 46 + 7 * i
            poly(im, [(x - w, a), (x + w, a), (x + w + 7, b), (x - w - 7, b)], RED)
        poly(im, [(x + 10, y + 50), (x + 47, y + 50), (x + 83, 1160), (x + 22, 1160)], DEEP)
        for h in (y + 114, y + 215, 1125):
            rect(im, x - 21, h, 17, 30, INK)
        rect(im, x - 78, y + 40, 156, 22, INK)
        rect(im, x - 52, y - 47, 104, 88, INK)
        rect(im, x - 42, y - 36, 84, 68, SUN)
        poly(im, [(x - 75, y - 47), (x, y - 100), (x + 75, y - 47)], INK)
        line(im, (x, y - 119), (x, y - 80), INK, 5)
        angle = math.sin(0.84 * t + 0.24)
        light = im[500:1150].copy()
        poly(
            light,
            [(x, y - 512), (x + int(1200 * angle), y - 740), (x + int(1200 * angle), y - 260), (x, y - 488)],
            BONE,
        )
        cv.addWeighted(light, 0.32, im[500:1150], 0.68, 0, dst=im[500:1150])
        circle(im, (x, y - 3), 21, BONE)
    else:
        x = int(495 + 174 * math.sin(0.29 * t))
        y = int(1190 + 16 * math.sin(t * 1.9))
        poly(im, [(x - 187, y), (x + 193, y - 29), (x + 140, y + 62), (x - 130, y + 62)], RED)
        line(im, (x - 188, y), (x + 192, y - 27), BONE, 9)
        rect(im, x - 80, y - 101, 137, 88, BONE)
        rect(im, x - 62, y - 87, 100, 41, DEEP)
        line(im, (x - 5, y - 91), (x - 5, y - 42), BONE, 6)
        line(im, (x - 32, y - 102), (x - 32, y - 183), INK, 7)
        circle(im, (x - 32, y - 183), 9, SUN)
    for j in range(7):
        y = 1226 + 68 * j
        ridge = [
            (
                i,
                int(
                    y
                    + 25 * math.sin(0.014 * i + 2 * j + t * (0.82 + j * 0.09))
                    + 10 * math.sin(0.031 * i - t)
                ),
            )
            for i in range(-20, 1110, 9)
        ]
        poly(
            im,
            ridge + [(1110, H), (-20, H)],
            (SKY, DEEP, color("1b4d67"), DEEP, color("12283c"), INK, INK)[j],
        )
        cv.polylines(im, [np.int32(ridge)], False, (BONE, MINT, SKY, SKY, DEEP, DEEP, INK)[j], 3, cv.LINE_AA)


def freight(im, t, scene):
    # Port gantries, ribbed containers, and a moving tractor trailer.
    circle(im, (780, 810), 146, SUN)
    for x in (-75, 380, 815):
        y = 790 + (x % 7) * 20
        for foot in (x - 100, x + 100):
            line(im, (foot, 1230), (x, y - 102), DEEP, 15)
        line(im, (x - 110, y + 10), (x + 350, y - 92), DEEP, 20)
        line(im, (x, y - 106), (x + 320, y - 89), DEEP, 5)
        line(im, (x, y - 106), (x - 110, y + 10), DEEP, 5)
        for hook in (x + 146, x + 181):
            line(im, (hook, y - 51), (hook, y + 118), INK, 2)
        rect(im, x + 86, y + 118, 161, 70, DEEP)
    for i in range(-1, 7):
        for j in range(1 + i % 2):
            rect(im, i * 192, 1170 - j * 86, 185, 80, SKY if (i + j) % 3 else RED)
    rect(im, 0, 1240, W, H - 1240, INK)
    dx = int((t * 350) % 215)
    for x in range(0, 1300, 215):
        rect(im, x - dx, 1460, 108, 6, SKY)
    x = int(122 + 69 * math.sin(t * 0.53))
    rect(im, x, 1020, 567, 244, INK)
    rect(im, x + 8, 1028, 551, 228, RED if scene % 2 == 0 else DEEP)
    for col in range(x + 22, x + 555, 25):
        rect(im, col, 1040, 6, 200, color("b64031") if scene % 2 == 0 else SKY)
    rect(im, x + 13, 1265, 773, 43, DEEP)
    poly(im, [(x + 578, 1083), (x + 724, 1083), (x + 780, 1198), (x + 795, 1305), (x + 578, 1305)], BONE)
    poly(im, [(x + 663, 1097), (x + 715, 1097), (x + 761, 1198), (x + 663, 1198)], DEEP)
    rect(im, x + 775, 1256, 36, 20, SUN)
    for i in (75, 195, 523, 704):
        cx = x + i
        circle(im, (cx, 1310), 55, INK)
        circle(im, (cx, 1310), 37, BONE)
        circle(im, (cx, 1310), 28, DEEP)
        for a in range(6):
            phase = a * math.pi / 3 + 7 * t
            circle(im, (cx + int(18 * math.cos(phase)), 1310 + int(18 * math.sin(phase))), 4, SKY)


def dial(im, t, scene):
    center = (512, 1012)
    circle(im, center, 388, INK)
    circle(im, center, 375, BONE, 4)

    def hand(a, r):
        return 512 + round(r * math.sin(a)), 1012 - round(r * math.cos(a))

    for i in range(60):
        a = math.pi * i / 30
        line(im, hand(a, 329 if i % 5 else 286), hand(a, 351), SKY if i % 5 else BONE, 4 if i % 5 else 11)
    cv.ellipse(im, center, (360, 360), -90, 0, 90 + scene % 5 * 44, SUN, 14, cv.LINE_AA)
    line(im, center, hand(t * 0.069 + 1, 183), MINT, 25)
    line(im, center, hand(t * 0.828, 265), BONE, 14)
    line(im, hand(t * 2.5, -64), hand(t * 2.5, 310), RED, 5)
    circle(im, center, 24, RED)
    circle(im, center, 12, INK)


def grain(im, t, scene):
    circle(im, (710, 894), 210, SUN)
    for j in range(5):
        ridge = [
            (i, int(1120 + j * 74 + 76 * math.sin(0.006 * i + 2 * j + t * 0.06)))
            for i in range(-10, 1100, 12)
        ]
        poly(
            im,
            ridge + [(1100, H), (-10, H)],
            (color("af5637"), color("87362e"), color("60252c"), DEEP, INK)[j],
        )
    for i in range(13):
        x = i * 94 - 32
        length = 320 + int(310 * math.sin(i * 0.73) ** 2)
        y = 1440 - length
        bend = 0.11 * math.cos(t * 1.6 + i * 0.39)
        tip = x + int(bend * length)
        fill = (SUN, BONE, color("d78e42"))[i % 3]
        line(im, (x, 1470), (tip, y), fill, 5)
        for j in range(6):
            for direction in (-1, 1):
                cx = tip + int(direction * 18 - bend * 32 * j)
                cy = y + j * 32
                cv.ellipse(im, (cx, cy), (12, 34), direction * 35 + 7 * bend, 0, 360, fill, -1, cv.LINE_AA)
                line(im, (cx, cy), (cx + direction * 31, cy - 75), fill, 2)
        cv.ellipse(im, (tip, y - 45), (13, 34), bend * 70, 0, 360, fill, -1, cv.LINE_AA)
    for j in range(3):
        y = 1392 + j * 32
        poly(im, [(0, y), (380, y + 66), (1080, y - 8), (1080, H), (0, H)], (DEEP, color("132d43"), INK)[j])


def connections(im, t, scene):
    nodes = [(510, 1020)]
    for i in range(8):
        a = i * math.pi / 4 + t * 0.071
        nodes.append((510 + int(340 * math.cos(a)), 1020 + int(330 * math.sin(a))))
    for j, p in enumerate(nodes[1:]):
        line(im, p, nodes[(j + 1) % 8 + 1], SKY, 2)
        line(im, p, nodes[0], MINT, 3)
        phase = (t * 0.5 + j * 0.18) % 1
        circle(im, (int(510 + phase * (p[0] - 510)), int(1020 + phase * (p[1] - 1020))), 7, BONE)
    for j, (x, y) in enumerate(nodes):
        r = 98 if j == 0 else 58
        pen = SUN if j == 0 else MINT
        circle(im, (x, y), r + int((t * 0.5 + j / 8) % 1 * 22), pen, 2)
        circle(im, (x, y), r, INK)
        circle(im, (x, y - int(0.27 * r)), int(0.29 * r), pen)
        cv.ellipse(
            im, (x, y + int(0.46 * r)), (int(0.57 * r), int(0.36 * r)), 0, 180, 360, pen, -1, cv.LINE_AA
        )


def diagram(im, t, scene, theme):
    if theme == "freight":
        freight(im, t, scene)
    elif theme == "shift":
        dial(im, t, scene)
    elif theme == "food":
        grain(im, t, scene)
    elif theme == "contacts":
        connections(im, t, scene)
    elif theme == "space":
        c = (490, 1040)
        for j in range(4):
            r = 165 + j * 112
            cv.ellipse(im, c, (r, int(r * 0.69)), -24, 0, 360, SKY, 2, cv.LINE_AA)
            a = t * (0.64 - 0.124 * j) + j * 2.2
            x, y = r * math.cos(a), r * 0.69 * math.sin(a)
            p = int(490 + x * 0.914 + y * 0.407), int(1040 - x * 0.407 + y * 0.914)
            circle(im, p, 20 + j * 9, (BONE, RED, MINT, SKY)[j])
        circle(im, c, 112, SUN)
        circle(im, c, 124 + int(5 * math.sin(t * 2)), SUN, 2)
    else:
        raise ValueError("Unsupported illustration")


@lru_cache(maxsize=100)
def face(size, serif=False):
    root = Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts"
    for name in (
        [root / "georgiab.ttf", "DejaVuSerif-Bold.ttf"]
        if serif
        else [root / "segoeuib.ttf", "DejaVuSans-Bold.ttf"]
    ):
        try:
            return ImageFont.truetype(str(name), size)
        except OSError:
            pass
    raise RuntimeError("No suitable font for motion graphics")


def headline(background, theme, section, label):
    paper = Image.fromarray(cv.cvtColor(background[:600], cv.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(paper)
    draw.rectangle((78, 187, 119, 197), fill=SUN[::-1])
    tag = section.upper()
    while face(34).getlength(tag) > 775:
        tag = tag.rpartition(" ")[0] or tag[:-1]
    draw.text((141, 166), tag, font=face(34), fill=SUN[::-1])
    serif = theme in ("beacon", "food", "sea")
    words = " ".join(label.split()).split()
    for size in range(106, 35, -3):
        font = face(size, serif)
        lines = [""]
        for word in words:
            if font.getlength((lines[-1] + " " + word).strip()) < 860:
                lines[-1] = (lines[-1] + " " + word).strip()
            else:
                lines.append(word)
        if len(lines) <= 2 and max(font.getlength(l) for l in lines) < 865:
            break
    else:
        raise ValueError("Headline does not fit")
    for j, part in enumerate(lines):
        draw.text((72, 258 + j * int(size * 1.2)), part, font=font, fill=BONE[::-1])
    return cv.cvtColor(np.asarray(paper), cv.COLOR_RGB2BGR)


def type_panel(background, beat, active):
    """For topics without a literal illustration, animate the actual spoken words."""
    paper = Image.fromarray(cv.cvtColor(background[610:1510], cv.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(paper)
    words = [item[0] for item in beat.word_timings]
    if not 1 <= len(words) <= 5 or any(not w.strip() for w in words):
        raise ValueError("Missing timed words for typography")
    step = min(200, 820 // len(words))
    y = (900 - step * len(words)) // 2
    for j, word in enumerate(words):
        size = min(148, step - 24)
        while size > 36 and face(size).getlength(word) > 806:
            size -= 4
        if face(size).getlength(word) > 806:
            raise ValueError("Word too wide for safe area")
        if j == active:
            draw.rectangle((76, y + 16, 86, y + step - 16), fill=SUN[::-1])
        draw.text(
            (111, y + step // 2),
            word,
            font=face(size),
            anchor="lm",
            fill=(SUN if j == active else BONE)[::-1],
        )
        y += step
    return cv.cvtColor(np.asarray(paper), cv.COLOR_RGB2BGR)


def render_illustration(
    story,
    beats,
    seconds,
    voice,
    output,
    ffmpeg,
    *,
    labels=None,
    starts=None,
    section=None,
    music=None,
    theme=None,
):
    default = theme_for(story)
    if not default or not beats or seconds < 3:
        return False
    theme = theme or default
    validate_pre_render_package(story, W, H)
    if labels is None:
        if not all(b.word_timings for b in beats):
            return False
        if theme == "type":
            labels = [b.text for b in beats]
            starts = [b.start_sec for b in beats]
        else:
            from src.documentary import caption_lines

            phrases = caption_lines(beats, story.get("narration", ""), 0, FPS)
            labels = [text for _, text in phrases]
            starts = [frame / FPS for frame, _ in phrases]
    section = section or str(story.get("subject") or story.get("genre") or "Explained").replace("_", " ")
    if (
        not labels
        or not starts
        or len(starts) != len(labels)
        or not math.isfinite(seconds)
        or any(not math.isfinite(t) or t < 0 for t in starts)
        or (theme == "type" and len(labels) != len(beats))
        or any(not a.strip() for a in labels)
        or any(a >= b for a, b in itertools.pairwise(starts))
        or starts[-1] >= seconds
    ):
        raise ValueError("Invalid illustration timeline")
    output = Path(output)
    background = backdrop(theme)
    cv.setNumThreads(2)
    with tempfile.TemporaryDirectory(dir=output.parent) as td:
        target = Path(td) / "master.mp4"
        cmd = [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            "1080x1920",
            "-framerate",
            str(FPS),
            "-i",
            "pipe:0",
            "-i",
            str(voice),
        ]
        if music:
            from src.music_gen import build_voice_bgm_filter

            cmd += [
                "-i",
                str(music),
                "-filter_complex",
                build_voice_bgm_filter(1, 2, 0.15),
                "-map",
                "0:v",
                "-map",
                "[aout]",
            ]
        else:
            cmd += ["-map", "0:v", "-map", "1:a", "-af", "loudnorm=I=-16:TP=-1.5:LRA=9"]
        cmd += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "16",
            "-threads",
            "3",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "60",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            "-t",
            str(seconds),
            str(target),
        ]
        i = -1
        current_word = None
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, **hidden_subprocess_kwargs()) as proc:
            try:
                for j in range(math.ceil(FPS * seconds)):
                    t = j / FPS
                    if i < 0 or (i + 1 < len(labels) and t >= starts[i + 1]):
                        i += 1
                        label = story["title"] if theme == "type" else labels[i]
                        top = headline(background, theme, section, label)
                    frame = background.copy()
                    frame[:600] = top
                    scene = i if len(labels) <= 8 else int(t / 5)
                    if theme == "type":
                        timings = beats[i].word_timings
                        active = max(0, sum(t >= start for _, start, _ in timings) - 1)
                        if current_word != (i, active):
                            panel = type_panel(background, beats[i], active)
                            current_word = i, active
                        frame[610:1510] = panel
                    elif theme in ("sea", "beacon"):
                        ocean(frame, t, scene, theme == "beacon")
                    else:
                        diagram(frame, t, scene, theme)
                    line(frame, (78, 1570), (915, 1570), DEEP, 5)
                    line(frame, (78, 1570), (78 + int(837 * t / seconds), 1570), SUN, 6)
                    proc.stdin.write(memoryview(frame))
            finally:
                proc.stdin.close()
            if proc.wait():
                raise RuntimeError("Illustration encoding failed")
        audit_rendered_video(target, W, H, ffmpeg, min_duration_sec=seconds - 0.15)
        target.replace(output)
    if story.get("visual_review") == MISSING:
        del story["visual_review"]
    story["illustration"] = {"theme": theme, "width": W, "height": H, "panels": len(labels)}
    return True
