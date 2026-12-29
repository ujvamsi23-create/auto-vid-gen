"""Narration-led, full HD documentary sequences with optional chapter shot lists."""
import math
import re
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from src.film import GOLD, Shot, camera, title
from src.photography import commons_photos, nasa_photos


def caption_lines(beats, text, start, fps):
    """Preserve punctuation when the spoken tokens match the author's script."""
    timings = [word for beat in beats for word in beat.word_timings]
    words = text.split()
    def normalize(token):
        return re.sub(r"[^a-z0-9]", "", token.lower())
    if not timings or [normalize(w[0]) for w in timings] != [normalize(w) for w in words]:
        return [(start + round(b.start_sec * fps), b.text) for b in beats]
    lines, phrase = [], []
    for i, word in enumerate(words):
        if not phrase:
            frame = start + round(timings[i][1]*fps) if lines else start
        phrase.append(word)
        if len(phrase) >= 6 or word.endswith((".", "!", "?")) or (len(phrase) >= 3 and word.endswith(",")):
            lines.append((frame, " ".join(phrase)))
            phrase = []
    if phrase:
        lines.append((frame, " ".join(phrase)))
    return lines


def chapter_fade(elapsed, fps):
    return max(0., min(1., (elapsed+1)/6, (fps*3.7-elapsed)/10))


def chapter_photos(package, root):
    """Collect a distinct, relevant set for each chapter before committing to the edit."""
    result = []
    for i, chapter in enumerate(package["chapters"]):
        subject = chapter.get("subject") or package.get("clip_query") or chapter.get("chapter_title")
        if not subject:
            return []
        dest = root / f"photos-{i}"
        dest.mkdir(exist_ok=True)
        pictures = []
        if package.get("genre") == "cosmos":
            pictures = nasa_photos(subject, dest, 7)
        if len(pictures) < 6:
            pictures.extend(commons_photos([subject], dest, 7 - len(pictures)))
        clean = []
        for path, name, credit in pictures:
            with Image.open(path) as im:
                if im.width >= 1920 and im.height >= 1080:
                    clean.append((path, False, credit))
        if len(clean) < max(3, math.ceil(len(chapter["narration"].split()) / 32)):
            return []
        result.append(clean)
    return result


def with_captions(frames, package, beats, starts, fps):
    """Use the documentary caption treatment on photo and rendered geography shots."""
    lines = []
    for i, chapter in enumerate(package["chapters"]):
        words = [b for j, _, b, _, _ in beats if j == i]
        lines.extend(caption_lines(words, chapter["narration"], starts[i], fps))
    cursor = 0
    for frame, pixels in enumerate(frames):
        while cursor+1 < len(lines) and frame >= lines[cursor+1][0]:
            cursor += 1
        image = np.frombuffer(pixels, dtype=np.uint8).reshape(1080, 1920, 3).copy()
        # The chapter title occupies the lower left for the first 2.65 seconds.
        if not any(0 <= frame-first < 2.65*fps for first in starts.values()):
            title(image[:, :, ::-1], lines[cursor][1], 911, 62, x=960, max_width=1540)
        yield image.tobytes()


def photo_frames(package, sequence, starts, total, beats, fps):
    """Position each cut near a phrase. Keep one caption at a time in the central safe area."""
    cv2.setNumThreads(2)
    cursor = 0
    credits = []
    for index, chapter in enumerate(package["chapters"]):
        start, stop = starts[index], starts.get(index+1, total)
        photos = sequence[index]
        count = min(len(photos)*2, max(1, round((stop-start)/(fps*5.1))))
        lines = caption_lines([b for i, _, b, _, _ in beats if i == index],
                              chapter["narration"], start, fps)
        cuts = [start]
        for k in range(1, count):
            desired = start + (stop-start)*k/count
            cut = min(lines, key=lambda line: abs(line[0]-desired))[0]
            if min(cut-cuts[-1], stop-cut) >= 2*fps:
                cuts.append(cut)
        cuts.append(stop)
        cursor = 0
        for j, (first, last) in enumerate(zip(cuts, cuts[1:])):
            path, plate, credit = photos[j % len(photos)]
            if credit and credit not in credits:
                credits.append(credit)
            with Image.open(path) as image:
                wide = 1.85 if plate else min(1., image.height/image.width*16/9)
                close = max(1920/image.width, wide * (.71 if plate else .83))
            if plate and j % 3 == 1:
                wide, close = 1.16, .78
            zoom = (wide, close) if (index+j) % 2 == 0 else (close, wide)
            shot = Shot(0., Path(path), zoom, (.47, .52), (.06,-.045), plate)
            for k, frame in enumerate(camera(shot, last-first, size=(1920, 1080))):
                f = first+k
                while cursor+1 < len(lines) and lines[cursor+1][0] <= f:
                    cursor += 1
                if f-start < fps*3.7:
                    fade = chapter_fade(f-start, fps)
                    title(frame, f"{index+1:02d}    /    {chapter['chapter_title'].upper()}", 102,
                          43, GOLD, x=960, kind="label", max_width=1500, opacity=fade)
                title(frame, lines[cursor][1], 911, 62, x=960, max_width=1540)
                yield cv2.cvtColor(frame, cv2.COLOR_BGR2RGB).tobytes()
    marker = "\n\nPhotography and visualizations (cropped and animated)\n"
    package["description"] = package["description"].split(marker)[0] + marker + "\n".join(credits)
