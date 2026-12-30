"""Prepare a new original comedy Short for the existing clip worker and release queue."""
from __future__ import annotations

import json
import logging
import re
import time

import requests

from src import comedy_sources as sources
from src.public_copy import has_production_text, spoken_issue
from src.safety_filter import validate_package_safety

# A licensed item is used once. Daily limiting and the pipeline lock prevent bulk downloads.
DAY = 86400
SCENES = {
    "interview": ("office", "mirror|employee|interview|meeting|office|businessman|coworkers|conference"),
    "birthday": ("birthday", "birthday|cake|gift|party|celebrating|surprise"),
    "shopping": ("shopping", "shopping|discount|market|sales|cashier|delivery|package|store"),
    "family": ("home", "cleaning|cooking|kitchen|mopping|family|dinner|housework|sofa"),
    "friends": ("friends", "friends|friendship|games|movie|game|selfie|laughing|roommate"),
}
EXCLUDE = re.compile(r"\b(baby|babies|child\w*|kid\w*|school\w*|girl\w*|boy\w*|teen\w*|"
                     r"alcohol|beer|drunk|nightclub|wine|bedroom|bikini|kiss\w*|sexy|swim\w*|"
                     r"shirtless|underwear|naked|weapon\w*|gun\w*|fight\w*|firearm\w*|smoking|"
                     r"brand|logo|concert|band|tv|screen|app|website|sign|poster)\b", re.I)

# Each starter is tied to a particular visible action. Subsequent stories use the local writer.
STARTERS = {
    ("interview", "man-dancing-in-the-mirror-101308"): (
        "Three Words Only", "The bathroom job interview",
        "I rehearsed my job interview in the mirror with a toothbrush. I negotiated a raise, got Fridays off, "
        "and somehow became head of marketing. Then the real interviewer asked me to describe myself in three words. "
        "I'd practised for a week. I looked straight into the camera and gave him exactly three. Am I audible?"),
    ("family", "cleaning"): (
        "Guests in Ten Minutes", "The cupboard emergency",
        "Mum said we had ten minutes before the guests arrived. I cleared the entire living room in six. "
        "Shoes, laundry, old newspapers, everything went into one cupboard. For the first time in my life, "
        "she called me organised. Then my favourite aunt walked in with a present and asked where she could hang her coat."),
    ("shopping", "shopping"): (
        "Free Delivery", "The expensive free delivery",
        "I needed a phone charger. Delivery was forty rupees, which felt ridiculous, so I added a frying pan "
        "to qualify for free delivery. The pan arrived this morning in a box big enough to rent out. "
        "I'm cooking breakfast in it right now. The charger was out of stock. They refunded that part straight away."),
}


def _used(db, token):
    with db._connect() as conn:
        return bool(conn.execute("SELECT 1 FROM episodes WHERE instr(script_json, ?) > 0 LIMIT 1",
                                 (token,)).fetchone())


def _options(report, db):
    """Favor new subjects. Do not attach a creator's audience to an unrelated clip."""
    options = {}
    for trend in report["trends"]:
        if trend["theme"] in SCENES and not _used(db, trend["video_id"]):
            options.setdefault(trend["theme"], trend)
    with db._connect() as cx:
        recent = cx.execute("SELECT script_json FROM episodes WHERE instr(script_json, 'auto_comedy') > 0 "
                            "ORDER BY rowid DESC LIMIT 4").fetchall()
    last = [json.loads(row[0]).get("creator_cut", {}).get("theme") for row in recent]
    for theme in SCENES:
        options.setdefault(theme, None)
    return sorted(options.items(), key=lambda pair: (pair[0] in last, pair[1] is None,
                  -last.index(pair[0]) if pair[0] in last else 0))


def _match(path, options):
    match = sources.SLUG.fullmatch(path)
    if not match or EXCLUDE.search(match[1]):
        return None
    for i, (theme, trend) in enumerate(options):
        word = re.search(r"\b(" + SCENES[theme][1] + r")\b", match[1])
        if word:
            return (i, -int(match[2]), theme, trend, word[1])
    return None


def _pages(report, options, offset):
    # If a popular post cites an original stock master, try that first. The upload
    # and its audio are never download targets, even when tagged public domain.
    credited = report["trends"] + (report.get("cc0") or {}).get("leads", [])
    yield [p for hit in credited for p in hit.get("credits", []) if sources.SLUG.fullmatch(p)]
    tags = ["comedy"] + [SCENES[theme][0] for theme, _ in options] + ["funny", "laughing", "work"]
    for i in range(3):
        yield sources.listing(tags[(offset+i) % len(tags)])


def _choose(root, db, report, logger):
    ledger = root / "selection.json"
    state = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else {}
    now = time.time()
    # If the model or machine stopped, resume with the exact same master.
    if state.get("ready") and now - state.get("requested", 0) < DAY:
        path = root / state["ready"]
        item = json.loads(path.read_text(encoding="utf-8"))
        if not _used(db, item["sha256"]) and (root / item["file"]).is_file():
            return item, state
    if now - state.get("requested", 0) < DAY or now - state.get("search", 0) < 3600:
        return None
    options = _options(report, db)
    rejected = {key: until for key, until in state.get("skip", {}).items() if until > now}
    offset = state.get("offset", 0)
    state = {"search": now, "skip": rejected, "offset": offset + 1}
    sources.save(ledger, state)
    examined = 0
    # Fetch only a few candidate detail pages. Search other topics on later passes.
    for pages in _pages(report, options, offset):
        matches = [(m, path) for path in pages if (m := _match(path, options))]
        for (_, _, theme, trend, cue), path in sorted(matches, key=lambda pair: pair[0][:2]):
            if path in rejected or _used(db, sources.BASE + path):
                continue
            if examined >= 6:
                return None
            examined += 1
            try:
                info = sources.metadata(path)
                if not info or EXCLUDE.search(info["record"]["name"]):
                    rejected[path] = now + 14 * DAY
                    continue
                state.update(theme=theme, trend=trend, cue=cue, requested=now)
                sources.save(ledger, state)
                item = sources.download(info, root)
                if _used(db, item["sha256"]):
                    rejected[path] = now + 90 * DAY
                    return None
                state["ready"] = "mixkit-" + info["item"] + ".json"
                return item, state
            except (ValueError, KeyError, requests.RequestException) as exc:
                rejected[path] = now + DAY
                logger.warning("Skipped stock candidate %s (%s)", path, type(exc).__name__)
                if "requested" in state:
                    return None
            finally:
                sources.save(ledger, state)
    return None


def _write(settings, db, state, logger):
    theme, cue = state["theme"], state["cue"]
    first = STARTERS.get((theme, state.get("scene"))) or STARTERS.get((theme, cue))
    if first and not db.is_duplicate_topic(first[1]):
        return first
    from src.ollama_client import generate
    details = " ".join(w for w in state["scene"].split("-") if w in {
        "laughing", "laugh", "delivery", "buying", "working", "running", "playing", "winning",
        "games", "dance", "dancing", "cleaning", "cooking", "singing", "celebrating", "talking",
        "kitchen", "office", "living", "room", "store", "friends", "family", "sofa", "party",
        "coffee", "sitting", "computer", "phone", "meeting", "overtime", "interview", "cake",
        "mirror", "gift", "smiling", "shopping", "walking", "mopping", "car", "coworkers"})
    schema = {"type": "object", "required": ["title", "topic", "narration"],
              "properties": {key: {"type": "string"} for key in ("title", "topic", "narration")}}
    for _ in range(2):
        payload = {
            "model": settings.ollama_model, "stream": False, "format": schema, "keep_alive": 0,
            "options": {"temperature": .83, "num_predict": 260},
            "system": "Write original relatable Indian everyday comedy in conversational English. "
                      "One first-person comic telling a fictional story. No dialogue, stage directions, "
                      "brands, celebrities, facts, hashtags, credits, links, moral or call to action.",
            "prompt": f"Write one funny Short about {theme}. The visible cue is {cue}. Scene details: {details}. "
                      "Make the first sentence surprising. Build one concrete situation and end on a "
                      "short punchline that changes the meaning of the opening. Use 55 to 60 words "
                      "of narration, 4 to 6 sentences, a specific topic and a title under 25 characters."}
        response = json.loads(generate(settings, payload, logger, "Writing a new comedy Short")["response"])
        title, topic, narration = (" ".join(response[k].split()) for k in schema["required"])
        if (0 < len(title) <= 26 and topic and 55 <= len(narration.split()) <= 62
                and narration.endswith((".", "!", "?")) and not db.is_duplicate_topic(topic)
                and not _used(db, narration.split(". ")[-1][-50:]) and not _used(db, narration[:65])
                and not spoken_issue({**response, "format": "9:16", "mode": "auto_comedy", "is_clip_farm": True})
                and not any(has_production_text(v) for v in (title, topic, narration))):
            validate_package_safety(response)
            return title, topic, narration
    raise ValueError("No complete original comedy script")


def timeline(duration, seconds):
    """Pick distinct chronological shots, leaving out the head and tail."""
    available = duration - .45
    length = min(available, seconds)
    start = .12
    gap = min(.50, (duration - length - .24) / 3)
    return [[round(start + i*(length/4 + gap), 4), round(start + i*(length/4 + gap) + length/4, 4)]
            for i in range(4)]


def picture_duration(beats, text, seconds, used):
    """End the picture on a phrase boundary if the narration needs a typographic finish."""
    if seconds <= used * 1.30:
        return seconds
    from src.documentary import caption_lines
    starts = [frame / 30 for frame, _ in caption_lines(beats, text, 0, 30)
              if seconds * .64 <= frame / 30 <= min(used * 1.29, seconds - 1.0)]
    if not starts:
        raise ValueError("Too little picture for the spoken story")
    return max(starts)


def punchline_card(rows, seconds, timestamp):
    """Draw animated type from the same spoken words. No outro or additional copy."""
    start = rows[0][0] / 30

    def layer(z, a, b, style, text):
        return (f"Dialogue: {z},{timestamp(a)},{timestamp(b)},Base,,0,0,0,,"
                f"{{{style}}}{text}\n")

    def block(x, y, w, h, color, travel=0):
        pos = rf"\move({x-travel},{y},{x},{y},0,290)" if travel else rf"\pos({x},{y})"
        return layer(1, start, seconds, rf"\an7{pos}\p1\1c&H{color}&\bord0",
                     f"m 0 0 l {w} 0 {w} {h} 0 {h} 0 0")

    card = block(-8, -8, 1100, 1950, "241B13")
    card += block(106, 642, 112, 14, "77D5FF", 250)
    card += block(740, 1240, 170, 14, "C8E875", -370)
    for i, (frame, line) in enumerate(rows):
        a = frame / 30
        b = rows[i+1][0]/30 if i+1 < len(rows) else seconds
        clean = " ".join(line.translate(str.maketrans({c: " " for c in "{}\\"})).split())
        words = clean.split()
        lines = [clean]
        if len(clean) > 13 and len(words) > 1:
            j = min(range(1, len(words)), key=lambda k: abs(len(" ".join(words[:k])) - len(clean)/2))
            lines = [" ".join(words[:j]), " ".join(words[j:])]
        size = min(146, int(820 / (.58 * max(1, *map(len, lines)))))
        for n, phrase in enumerate(lines):
            color = ("77D5FF" if i == len(rows)-1 else "C8E875") if n == len(lines)-1 else "F6FAFF"
            y = int(945 + (n-(len(lines)-1)/2)*size*1.13)
            style = (rf"\an5\move(510,{y+42},510,{y},0,140)\fnSegoe UI Bold\fs{size}"
                     rf"\1c&H{color}&\bord0\fad(50,0)")
            card += layer(2, a, b, style, phrase)
    return card


def validate_license(spec, root):
    from src.creator_clips import _local
    path = spec["evidence"].removeprefix(sources.BASE)
    match = sources.SLUG.fullmatch(path)
    if not match or spec["evidence"] != sources.BASE + path or spec["format"] != "9:16":
        raise ValueError("Invalid stock source")
    master = "mixkit-" + match[2]
    record = json.loads(_local(root, master + ".json").read_text(encoding="utf-8"))
    if (not sources.free_video(record["record"], spec["evidence"])
            or record["page"] != spec["evidence"] or record["sha256"] != spec["sha256"]
            or spec["file"] != master + ".mp4" or record["duration"] != spec["duration"]
            or spec["cuts"][-1][1] > record["duration"] or spec["rights"] != "mixkit-free"):
        raise ValueError("Stock license or master mismatch")


def next_automatic(settings, db, logger=None):
    from src.creator_clips import _validate_spec, source_file
    root = settings.data_dir / "creator_clips"
    if not (root / "automatic.enabled").is_file():
        return None
    logger = logger or logging.getLogger(__name__)
    try:
        report = sources.discover(root, logger)
        choice = _choose(root, db, report, logger)
        if not choice:
            return None
        item, state = choice
        state["scene"] = item["page"].rstrip("/").split("/")[-1]
        title, topic, narration = _write(settings, db, state, logger)
        spec = dict(title=title, topic=topic, format="9:16", narration=narration,
                    description=re.split(r"(?<=[.!?])\s+", narration)[0],
                    label="EVERYDAY COMEDY", creator="Mixkit", source_title=item["record"]["name"],
                    theme=state["theme"], trend=state["trend"], duration=item["duration"],
                    evidence=item["page"], file=item["file"], sha256=item["sha256"],
                    rights="mixkit-free", commercial_edits_without_links=True,
                    cuts=timeline(item["duration"], 23))
        _validate_spec(spec, root, automatic=True)
        source_file(root, spec)
        pkg = {**{k: spec[k] for k in ("title", "topic", "description", "format", "narration")},
               "mode": "auto_comedy", "is_clip_farm": True, "genre": "comedy", "creator_cut": spec,
               "media_sources": [item["page"]], "hashtags": ["#Comedy", "#Relatable", "#Shorts"]}
        validate_package_safety(pkg)
        logger.info("New licensed comedy Short %s with %s source", title, item["size"])
        return pkg
    except Exception:
        logger.exception("Comedy discovery unavailable. Continuing normal clip rotation.")
        return None
