"""Build a feature documentary with the worker's own neural voice and caption timings."""
import argparse
import json
import requests
from src.media_utils import TimedBeat, synthesize_continuous_speech
from scripts.eclipse import TIF
from pathlib import Path

from src.config import get_settings
from src.longform_renderer import render_longform
from src.safety_filter import validate_package_safety

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output" / "where-the-moon-hides-daylight.mp4"
CHAPTERS = [
    ("A second light", "crescent moon",
     "The next time you see a thin crescent Moon, take a closer look at the dark part. "
     "Sometimes, you can make out the rest of the circle. There's a faint grey glow, just enough to trace the edge. "
     "Here's a puzzle. If the bright crescent is the part in sunlight, where's that other light coming from? "
     "To find out, we're going to stand on the Moon for a moment, and look back at home. "
     "But first, we need to untangle two things that are surprisingly easy to mix up. The dark side of the Moon, and the far side."),
    ("One turn, one orbit", "lunar far side",
     "Pick out one of those dark patches on the full Moon. They're enormous plains of ancient lava. "
     "Come back a month later, and you'll recognise the pattern. We keep seeing roughly the same face. "
     "So you might think the Moon doesn't spin. Try this. Put a chair in the middle of a room and walk around it, always facing the chair. "
     "Notice what happens to the wall behind you. Halfway round, you're facing the opposite direction. "
     "By the time you're back where you started, you've turned all the way round. "
     "That's what the Moon does. One turn on its axis, in the time it takes to make one trip around Earth. "
     "It's called synchronous rotation."),
    ("Sunrise on the far side", "moon phases",
     "Now picture a lamp on the other side of the room. That's the Sun. "
     "As you circle the chair, the light falls on your face, then your shoulder, then your back. "
     "You can keep looking at the chair the whole time. Which way you face, and where the light lands, are two different questions. "
     "At full Moon, the side facing us is in daylight. About two weeks later, at new Moon, the far side has its turn in the Sun. "
     "In between, the line between day and night sweeps across the landscape. "
     "Look along that line and you'll see craters that barely stood out at full Moon. "
     "Low sunlight throws long shadows from their rims. It's the same landscape. The lighting has changed."),
    ("A glimpse around the edge", "Moon craters",
     "There's a little wrinkle in our walk around the chair. The Moon's orbit isn't a perfect circle. "
     "It speeds up when it's closer to Earth, and slows down when it's farther away. "
     "Its spin stays much steadier. For a while, the turning falls a little behind. Then it gets a little ahead. "
     "From Earth, it looks as if the Moon is gently shaking its head. "
     "Astronomers call that motion libration. It lets us peek just around the edge, into a little of the far side."),
    ("The light that comes home", "earthshine",
     "So let's go back to that thin crescent. Imagine standing on the dim part of the Moon that faces us. It's night where you are. "
     "Look up. In your sky, there's an almost full Earth. "
     "Sunlight bounces off our clouds, our oceans and our continents. Some of it crosses space and lights up the ground around your feet. "
     "A little of that light bounces off the lunar dust, and makes the journey back. "
     "We call it earthshine. "
     "So when you see the faint outline of the whole Moon beside a bright crescent, you're seeing something rather lovely. "
     "The light on the dark part has already been here, once before."),
]


def package():
    chapters = [dict(chapter_number=i+1, chapter_title=title, subject=subject, narration=text,
                     region_label="Moon", on_screen_bullets=[title]) for i, (title, subject, text) in enumerate(CHAPTERS)]
    return dict(title="What Lights Up the Dark Side of the Moon?", format="16:9", genre="cosmos",
                topic="Earthshine, lunar libration and sunlight on the far side of the Moon",
                subject="Moon phases", series="orbital-stories", chapters=chapters,
                narration=" ".join(ch["narration"] for ch in chapters),
                description="Follow the light along a lunar crescent and back to Earth. A chair and a lamp can explain why the far side gets a sunrise too.\n\n"
                            "Further reading\nhttps://science.nasa.gov/moon/facts/\nhttps://science.nasa.gov/moon/lunar-craters/",
                source_name="NASA Science", source_url="https://science.nasa.gov/moon/moon-phases/",
                hashtags=["#Moon", "#Earthshine", "#Astronomy"])


def timeline():
    root = ROOT / "data" / "moon"
    root.mkdir(parents=True, exist_ok=True)
    library = {}
    for key, suffix in [("waxing_crescent",2028), ("first_quarter",2091), ("waxing_gibbous",2158),
                        ("full",1571), ("waning_gibbous",2403), ("third_quarter",1755), ("waning_crescent",1810)]:
        name = f"phase_{key}-{suffix}"
        path = ROOT/"data"/"eclipse"/f"phase_{key}"
        if not path.exists():
            path = root/name
        if not path.exists():
            response = requests.get(TIF+name+".tif", timeout=50)
            response.raise_for_status()
            path.write_bytes(response.content)
        library[key] = (path, True, "Lunar phases by NASA Scientific Visualization Studio https://svs.gsfc.nasa.gov/5048/")
    for key, asset, cache in [
        ("earth", "as17-148-22727", "../eclipse/blue"),
        ("horizon", "as17-152-23272", "earthrise/nasa_3.jpg"),
        ("far", "art002e012216", "far side moon/nasa_0.jpg"),
        ("near", "art002e009057", "far side moon/nasa_1.jpg"),
        ("peek", "art002e021283", "far side moon/nasa_2.jpg"),
        ("rise", "art002e009280b", "earthrise/nasa_0.jpg"),
        ("crater", "as08-13-2327", "../eclipse/auto/nasa_0.jpg"),
        ("rim", "art002e012723", "../eclipse/auto/nasa_4.jpg"),
        ("orbit", "art002e012702", "../eclipse/auto/nasa_2.jpg")]:
        path = (root/cache).resolve()
        if not path.exists():
            from src.photography import save_hd_photo
            path = root/(key+".jpg")
            if not path.exists() and not save_hd_photo(f"https://images-assets.nasa.gov/image/{asset}/{asset}~orig.jpg", path):
                raise RuntimeError(f"Missing NASA source {asset}")
        library[key] = (path, key=="earth", f"NASA https://images.nasa.gov/details/{asset}")
    plans = [
        "waxing_crescent first_quarter waning_crescent horizon earth far",
        "full near waxing_gibbous orbit far third_quarter peek full",
        "first_quarter waxing_gibbous full far waning_gibbous third_quarter rim crater first_quarter",
        "orbit far near waxing_gibbous peek rim",
        "waning_crescent horizon rise earth peek orbit waxing_crescent waning_crescent",
    ]
    return [[library[k] for k in plan.split()] for plan in plans]


def chapter_speech(**kwargs):
    # Reuse this feature's completed neural takes when re-encoding the picture.
    root = ROOT / "data" / "moon"
    i = next(i for i, ch in enumerate(CHAPTERS) if ch[2] == kwargs["full_text"])
    meta = root / f"voice{i}.json"
    wav = root / f"voice{i}.wav"
    if kwargs["voice"] == "en-US-AvaMultilingualNeural" and meta.is_file() and wav.is_file():
        text, beats, seconds = json.loads(meta.read_text(encoding="utf8"))
        if text == kwargs["full_text"]:
            return wav, [TimedBeat(**b) for b in beats], seconds
    return synthesize_continuous_speech(**kwargs)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--proof", action="store_true")
    args = parser.parse_args()
    story = package()
    validate_package_safety(story)
    if args.proof:
        print(story["title"], len(story["narration"].split()), "words")
        return
    render_longform(story, OUTPUT, get_settings(), sequence=timeline(), speech=chapter_speech)
    OUTPUT.with_suffix(".json").write_text(json.dumps(story, indent=2, ensure_ascii=False), encoding="utf8")
    print(OUTPUT)


if __name__ == "__main__":
    main()
