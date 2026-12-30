"""Keep private production details out of speech, captions and publishing copy."""

import re
import unicodedata


_LINK = re.compile(
    r"(?i)\b(?:https?\s*:|www\s*\.|[a-z0-9][\w-]*(?:\.[\w-]+)*\."
    r"(?:com|org|net|gov|edu|io|co|in|be|ly|me|tv|ai|app|dev|example|invalid|com\.au|co\.uk)\b"
    r"|[\w.-]+\.(?:mp[34]|wav|webm|mov|jpe?g|png|m4a)\b"
    r"|[\w-]+\s+dot\s+(?:com|org|net|gov)\b)"
)
_PRODUCTION = re.compile(
    r"(?i)\b(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+|"
    r"(?:background\s*)?(?:music|soundtrack|bgm|video|thumbnail|image|footage|source|audio)"
    r"[\s-]*(?:url|links?|credits?|id)\b|"
    r"(?:music|audio|video|soundtrack)\s+file\s*[:=]|"
    r"(?:music|soundtrack|video|credits?|thumbnail|production notes|end screen)\s*[:=]|"
    r"end of (?:the )?(?:commentary|script|narration|transcript)\b|"
    r"links? (?:in (?:the )?(?:description|bio|comments)|below|to the (?:video|music))\b|"
    r"(?:background music|music|footage|video) (?:by|courtesy of)\b|"
    r"duration in seconds\b|(?:yourusername|your channel name)\b)"
)
_HASHTAG = re.compile(r"(?:^|\s)#[^\W\d]\w*")
_CREDITS = re.compile(
    r"(?im)^\s*(?:claim-free video sources|primary public source|further reading|"
    r"photography(?: and visualizations)? \(cropped and animated\)|visuals \(cropped and animated\))"
    r"(?=\s|:|$)"
)


def _normalized(value):
    return "".join(ch for ch in unicodedata.normalize("NFKC", str(value or ""))
                   if unicodedata.category(ch) != "Cf")


def has_production_text(value):
    text = _normalized(value)
    return bool(_LINK.search(text) or _PRODUCTION.search(text) or _HASHTAG.search(text))


def spoken_issue(package):
    """Validate the text that can be rendered, including individual voices and overlays."""
    fields = ("narration", "title", "chapter_title", "region_label", "on_screen_bullets",
              "line", "caption", "on_screen_text", "hook", "chapter_timestamps")
    groups = [package]
    for key in ("chapters", "dialogue", "scenes"):
        groups.extend(x for x in package.get(key, []) or [] if isinstance(x, dict))
    for item in groups:
        for key in fields:
            value = item.get(key)
            lines = value if isinstance(value, list) else [value]
            if any(v and has_production_text(v) for v in lines):
                return f"Link or production metadata in {key}"
    return ""


def publication_issue(package):
    # Already encoded speech cannot be fixed by editing its JSON. Never strip
    # attribution from an old render that requires links to its source/license.
    issue = spoken_issue(package)
    if issue:
        return issue
    if re.search(r"(?i)\bcc[ -]by\b|creativecommons\.org/licenses/", str(package.get("description", ""))):
        return "Review attribution requirements before publishing without links"
    return ""


def clean_description(value):
    """Legacy credits, source URLs and example CTAs stay in the local archive."""
    text = _CREDITS.split(_normalized(value), maxsplit=1)[0]
    return "\n".join(line.strip() for line in text.splitlines()
                     if not has_production_text(line)).strip()


def public_tags(tags):
    return [str(tag) for tag in tags if re.fullmatch(r"#?[\w]+", str(tag))]


def require_clean_speech(text):
    if has_production_text(text):
        raise ValueError("Refusing to speak links or production metadata")
