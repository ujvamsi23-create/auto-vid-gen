"""Run the production writing checks in a temporary database, without publishing."""
import argparse
from dataclasses import replace
import logging
from pathlib import Path
import tempfile
import time

import psutil
import requests

from src.config import get_settings
from src.db import HistoryDB
from src.longform_gen import LongformScriptGenerator
from src.news_scraper import NewsDossier
from src.safety_filter import validate_package_safety
from src.script_gen import ScriptGenerator


def probe(settings, kind):
    db = HistoryDB(settings.db_path)
    logger = logging.getLogger("probe")
    writer = LongformScriptGenerator(settings, db, logger)
    started = time.monotonic()
    try:
        if kind == "short":
            short = ScriptGenerator(settings, db, logger)
            short.seed_ingestor.fetch_inspiration_seeds = lambda **kwargs: []
            package = short.generate_unique_package("test")
        else:
            # Fixed input keeps network availability and live news out of the comparison.
            dossier = NewsDossier(
                topic="Canal locks", headline="How locks connect waterways at different heights",
                category="history", source_name="Test fixture", source_url="", published_at="",
                region_hint="CANALS", summary_facts=[
                    "In a canal a gated chamber can raise a boat or let it descend.",
                    "A vessel enters when the level in the chamber matches the approach channel.",
                    "Gates seal the chamber while water moves in or out through valves.",
                    "The boat floats as the surface rises or falls. Gravity can move the water.",
                    "The far gate opens after the chamber reaches the level of the next section.",
                    "A flight of locks permits navigation across a larger change in elevation.",
                    "Lock operation consumes time and requires a supply of water.",
                ],
            )
            outline = writer._retry_segment("outline", lambda n: writer._generate_outline(
                dossier, settings.longform_chapters, n))
            validate_package_safety({**outline, "topic": dossier.topic})
            logger.info("Validated %d chapter outline", len(outline["chapters"]))
            package = writer._retry_segment("chapter", lambda n: writer._chapter(dossier, outline, [], n))
            words = len(package["narration"].split())
            if not 115 <= words <= 150:
                raise ValueError(f"Chapter of {words} words outside the 115-150 word target")
        logger.info("PASS %s %s in %.1fs, %d words", settings.ollama_model, kind,
                    time.monotonic() - started, len(package["narration"].split()))
    finally:
        writer._release_ollama()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["short", "longform"])
    parser.add_argument("--model", default="qwen2.5:7b")
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    base = f"http://127.0.0.1:{args.port}"
    tags = requests.get(base + "/api/tags", timeout=10)
    tags.raise_for_status()
    model = next((m for m in tags.json()["models"] if m["name"] == args.model), None)
    if model is None:
        raise SystemExit(f"{args.model} unavailable on {base}")
    if psutil.virtual_memory().available < model["size"] + 1024**3:
        raise SystemExit("Not enough available RAM for the isolated model test")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cfg = replace(get_settings(), base_dir=root, data_dir=root, output_dir=root,
                      logs_dir=root, tmp_dir=root, db_path=root / "probe.db",
                      enable_youtube_upload=False, enable_instagram_upload=False,
                      ollama_base_url=base, ollama_model=args.model)
        probe(cfg, args.kind)
