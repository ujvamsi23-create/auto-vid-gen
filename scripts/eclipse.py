"""Rebuild the narrated eclipse Short locally. This entry point never publishes."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import argparse
import json
import math

import cv2
import numpy as np
import requests

from src.film import GOLD, PAPER, ROOT, Shot, camera, captions, render_film, title
from src.safety_filter import validate_package_safety

CACHE = ROOT / "data" / "eclipse"
OUTPUT = ROOT / "output" / "the-last-total-eclipse.mp4"
VOICE = ROOT / "assets" / "eclipse" / "narration.flac"
DURATION = 51.3
FACTS = "https://science.nasa.gov/moon/eclipses/"
TIF = "https://assets.science.nasa.gov/content/dam/science/cds/svs/a000000/a005000/a005048/"
SOURCES = {
    "sun": "https://sdo.gsfc.nasa.gov/assets/img/latest/latest_4096_0171.jpg",
    "phase_full": TIF+"phase_full-1571.tif",
    "phase_first_quarter": TIF+"phase_first_quarter-2091.tif",
    "phase_waxing_gibbous": TIF+"phase_waxing_gibbous-2158.tif",
    "blue": "as17-148-22727", "sky": "NHQ202106100007", "shadow": "iss070e003785",
    "101": "NHQ202404080101", "102": "NHQ202404080102", "flash": "NHQ202404080310",
}

# Time-aligned to the recorded narration. A leading tilde accents a spoken phrase.
LINES = [
    (0, "One day, Earth will have"),
    (1.82, "its last total|~solar eclipse."),
    (4.5, "The Moon is slipping|~away from us."),
    (7.67, "~Very slowly."),
    (9.4, "The Sun is about"),
    (10.95, "~400 times wider|than the Moon."),
    (14.4, "But it’s also about"),
    (15.9, "~400 times|farther away."),
    (18.7, "So from here,"),
    (20.03, "they look almost|~exactly the same size."),
    (23.43, "~Almost."),
    (24.9, "When the Moon’s|a little farther out"),
    (27.25, "in its orbit,"),
    (28.75, "a thin ring of sunlight"),
    (30.55, "peeks round the edge."),
    (32.88, "And every year,"),
    (34.35, "the Moon drifts about"),
    (35.88, "~3.8 centimetres|farther away."),
    (39.16, "Hundreds of millions|of years from now,"),
    (42.42, "even at its closest,"),
    (44.05, "it’ll look too small."),
    (46.85, "That perfect fit?"),
    (48.77, "~We get to see it."),
    (50.78, ""),
]


def package():
    return {
        "title": "Why Earth Will Have a Last Total Solar Eclipse",
        "topic": "Lunar recession and the last total solar eclipse on Earth",
        "format": "9:16", "genre": "cosmos", "series": "orbital-stories",
        "narration": " ".join(text.replace("|"," ").replace("~","") for _,text in LINES).strip(),
        "description": (
            "The Moon looks almost exactly as wide as the Sun from Earth. That coincidence has an expiration date.\n\n"
            "Science and further reading\n"+FACTS+"\nhttps://science.nasa.gov/eclipses/geometry/\n\n"
            "Images courtesy of NASA. Eclipse photography by Keegan Barber, Bill Ingalls and "
            "Joel Kowsky, orbital shadow by the International Space Station crew, Earth by the Apollo 17 crew. "
            "Moon imagery by NASA’s Scientific Visualization Studio, Sun by NASA/SDO and the AIA science team. "
            "The moving eclipse comparison is an illustration using false-colour solar data. "
            "Original score and narration created with AI."
        ),
        "hashtags": ["#SolarEclipse", "#Moon", "#Astronomy", "#Shorts"],
    }


def shots():
    CACHE.mkdir(parents=True, exist_ok=True)
    paths = {}
    for key, src in SOURCES.items():
        path = CACHE / (src if key in ("sky","shadow","flash") else key)
        if not path.is_file():
            url = src if src.startswith("https:") else f"https://images-assets.nasa.gov/image/{src}/{src}~orig.jpg"
            response = requests.get(url, timeout=45)
            response.raise_for_status()
            path.write_bytes(response.content)
        paths[key] = path
    return [
        Shot(0,paths["101"],(.495,.385),(.5,.514),black_space=True),
        Shot(4.46,paths["phase_first_quarter"],(.42,.82),(.642,.536),(-.111,.016),True),
        Shot(9.36,paths["sun"],(.36,.66),(.596,.52),(-.115,.025),True,mask_footer=True),
        Shot(14.27,paths["blue"],(.56,.95),(.48,.435),(.03,.09),True),
        Shot(18.65,paths["sun"],(1.15,1.15),(.5,.635),black_space=True,mask_footer=True),
        Shot(24.96,paths["phase_waxing_gibbous"],(.82,.43),(.465,.53),(.183,.073),True),
        Shot(28.73,paths["sun"],(1.17,1.05),(.5,.625),black_space=True,mask_footer=True),
        Shot(32.89,paths["phase_full"],(.35,1.24),(.40,.402),(.10,.175),True),
        Shot(39.18,paths["shadow"],(.37,.31),(.49,.47),(.08,.045)),
        Shot(42.42,paths["sky"],(.55,.46),(.505,.465),(.005,-.029)),
        Shot(46.8,paths["102"],(.62,.53),(.5,.513),black_space=True),
        Shot(48.73,paths["flash"],(.56,.74),(.5,.513),black_space=True),
    ]


@lru_cache(maxsize=1)
def lunar_disc():
    moon = cv2.imdecode(np.fromfile(CACHE/"phase_full",np.uint8),cv2.IMREAD_COLOR)
    return cv2.resize(moon,(904,904),interpolation=cv2.INTER_AREA)


def effects(frame, t, u, shot):
    # Both projected discs share a sight line. Relative motion and radius
    # distinguish the central occultation from the annular illustration.
    if shot.start in (18.65,28.73):
        eased = .55*u + .45*u*u*(3-2*u)
        rad = 1080 * .400 / (shot.width[0]*(1-eased)+shot.width[1]*eased)
        center_y = round(960 - (shot.focus[1]-.5)*1080/(shot.width[0]*(1-u)+shot.width[1]*u))
        if shot.start == 18.65:
            p = max(0.,min(1.,(u-.05)/.64))
            offset = int(865*(1-p*p*(3-2*p)))
            m = lunar_disc()
            sz = round(rad*2.16)
            x, y = 540 - sz//2 + offset, center_y-sz//2
            if x < 1080:
                patch = cv2.resize(m,(sz,sz),interpolation=cv2.INTER_AREA)[:,:1080-x]
                roi = frame[y:y+sz,x:x+patch.shape[1]]
                mask = np.zeros((sz,sz),np.uint8)
                cv2.circle(mask,(sz//2,sz//2),int(rad*1.013),255,-1,cv2.LINE_AA)
                cv2.copyTo(cv2.convertScaleAbs(patch,alpha=.63-.54*p),mask[:,:patch.shape[1]],roi)
        else:
            offset=round((u-.5)*rad*.112)
            cv2.circle(frame,(540+offset,center_y),round(rad*.948),(5,4,5),-1,cv2.LINE_AA)
        title(frame, "ECLIPSE   /   ILLUSTRATION", 330, 29, GOLD, kind="label", x=540)
    if shot.start == 9.36:
        frame[1120:1720] = frame[1120:1720] * np.linspace(1,0,600,dtype=np.float32)[:,None,None]
        frame[1720:] = 0
    if t < 4.46:
        title(frame, "THE LAST", 262, 46, GOLD, kind="label",x=540)
        title(frame, "Total Eclipse", 388, 142, kind="serif",x=540,max_width=910)
    elif 4.46 <= t < 9.36:
        title(frame,"L U N A R    R E C E S S I O N",287,32,GOLD,kind="label",x=540)
    elif 9.36 <= t < 18.65:
        title(frame, "400×", 302, 155,kind="serif",x=540)
        title(frame,"W I D E R" if t<14.27 else "F A R T H E R   A W A Y",434,35,GOLD,kind="label",x=540)
    elif 32.89 <= t < 39.18:
        if t>35.46:
            title(frame,"3.8 cm",301,125,GOLD,kind="serif",x=540,opacity=min(1.,(t-35.46)*3))
            title(frame,"P E R   Y E A R",414,32,kind="label",x=540)
    elif 39.18 <= t < 42.42:
        title(frame,"THE MOON’S SHADOW",288,39,kind="label",x=540)
    elif t>=46.8:
        title(frame, "TOTALITY    /    08 APR 2024", 296, 32, GOLD, kind="label", x=540)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--proof",action="store_true")
    args=parser.parse_args()
    validate_package_safety(package())
    timeline=shots()
    if args.proof:
        frames=[]
        for s in timeline:
            frame=next(camera(s,2))
            effects(frame,s.start,0.,s)
            line=max((x for x in LINES if x[0]<=s.start+.4),key=lambda v:v[0])
            captions(frame,line,s.start+.4,s.start+1)
            frames.append(cv2.resize(frame,(216,384),interpolation=cv2.INTER_AREA))
        cv2.imwrite(str(CACHE/"shots.jpg"),np.vstack([np.hstack(frames[:6]),np.hstack(frames[6:])]))
    else:
        render_film(timeline, LINES, VOICE, DURATION, OUTPUT, effects=effects)
        OUTPUT.with_suffix(".json").write_text(json.dumps(package(),indent=2,ensure_ascii=False),encoding="utf-8")
        print(OUTPUT)


if __name__ == "__main__":
    main()
