"""Autonomous 7B self-scoring, self-critique distillation, LoRA training, and promotion loop."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests

from src.config import Settings, get_settings
from src.public_copy import spoken_issue
from src.db import HistoryDB
from src.render_guardrails import has_subscribe_cta
from src.studio_gl import CAMERA_MOTIONS, SCENE_ARCHETYPES


CLICHE_OPENERS = (
    "welcome back",
    "in today's video",
    "in this video",
    "today we are going to",
    "have you ever wondered",
    "let's dive in",
)

STATE_KEY = "self_trainer_state_v1"
SEEN_KEY = "self_trainer_seen_v1"


def _first_two_sentences(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return ""
    parts = re.split(r"(?<=[.!?])\s+", clean)
    chosen: list[str] = []
    for part in parts:
        cand = " ".join(chosen + [part]).strip()
        if chosen and len(cand) > 240:
            break
        chosen.append(part)
        if len(chosen) >= 2:
            break
    out = " ".join(chosen).strip()
    if len(out) > 250:
        out = out[:247].rsplit(" ", 1)[0].rstrip(" ,;:") + "."
    return out


def score_episode(pkg: dict[str, Any]) -> dict[str, Any]:
    """Autonomously score an episode across hook hold, spoken cadence, and visual framing."""
    title = str(pkg.get("title") or "").strip()
    topic = str(pkg.get("topic") or title).strip()
    narration = " ".join(str(pkg.get("narration") or "").split())
    genre = str(pkg.get("genre") or "explainer").strip().lower()
    hashtags = pkg.get("hashtags") or []
    is_long = str(pkg.get("format") or "") == "16:9"

    opening = _first_two_sentences(narration)
    first_sent = re.split(r"(?<=[.!?])\s+", narration)[0] if narration else ""
    first_words = len(first_sent.split())
    total_words = len(narration.split())

    score = 50.0
    notes: list[str] = []

    # 1. Hook hold & opener anti-cliche
    lower_open = opening.lower()
    if any(c in lower_open for c in CLICHE_OPENERS):
        score -= 20.0
        notes.append("Replace generic intro with immediate action or curiosity gap.")
    elif 5 <= first_words <= 22:
        score += 18.0
    elif first_words > 0:
        score += 8.0
        notes.append("Tighten opening sentence to 8-18 crisp spoken words.")

    # 2. Spoken cadence & length fit
    if is_long:
        if 450 <= total_words <= 1400:
            score += 14.0
        elif total_words >= 200:
            score += 7.0
    else:
        if 70 <= total_words <= 145:
            score += 14.0
        elif 45 <= total_words <= 170:
            score += 7.0
        else:
            notes.append("Keep short-form narration between 75 and 130 spoken words.")

    sentences = [s for s in re.split(r"[.!?]+", narration) if s.strip()]
    if len(sentences) >= 4:
        lengths = [len(s.split()) for s in sentences]
        spread = max(lengths) - min(lengths)
        if spread >= 4:
            score += 8.0

    # 3. Title & visual direction
    if 12 <= len(title) <= 62:
        score += 6.0
    elif title:
        score += 2.0
    if isinstance(hashtags, list) and len(hashtags) >= 2:
        score += 2.0
    if str(pkg.get("visual_scene") or "") in SCENE_ARCHETYPES:
        score += 2.0
    if str(pkg.get("camera_motion") or "") in CAMERA_MOTIONS:
        score += 2.0
    if has_subscribe_cta(narration):
        score += 4.0
    if any(cue in narration.lower() for cue in ("but ", "yet ", "however", "turns out", "until ", "instead")):
        score += 4.0

    fact = " ".join(topic.split())
    if len(fact) > 135:
        fact = fact[:132].rsplit(" ", 1)[0].rstrip(" ,;:") + "."

    return {
        "score": round(max(0.0, min(100.0, score)), 2),
        "genre": genre,
        "fact": fact,
        "opening": opening,
        "feedback": " ".join(notes) if notes else "Strong pacing and hook.",
    }


def _critique_and_refine(
    fact: str,
    opening: str,
    feedback: str,
    settings: Settings,
    logger: logging.Logger,
) -> str | None:
    """Use the local 7B model to self-critique and rewrite a weak opening into studio cadence."""
    prompt = (
        f"Topic: {fact}\n"
        f"Draft opening: {opening}\n"
        f"Self-critique: {feedback}\n\n"
        "Rewrite this into a vivid, naturally paced two-sentence spoken opening with strong visual imagery "
        "and zero preamble or generic phrasing. Keep total length under 220 characters. Output ONLY the two sentences."
    )
    try:
        resp = requests.post(
            f"{settings.ollama_base_url}/api/generate",
            json={
                "model": settings.ollama_model,
                "prompt": prompt,
                "stream": False,
                "keep_alive": "2m",
                "options": {"temperature": 0.5, "num_predict": 110},
            },
            timeout=90,
        )
        resp.raise_for_status()
        refined = _first_two_sentences(resp.json().get("response", "").strip().strip('"'))
        if len(refined) >= 45 and not any(c in refined.lower() for c in CLICHE_OPENERS):
            return refined
    except Exception as exc:
        logger.debug("Self-critique refinement skipped: %s", exc)
    return None


def _load_state(db: HistoryDB, key: str, default: Any) -> Any:
    with db._connect() as conn:
        row = conn.execute("SELECT value FROM pipeline_state WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except Exception:
        return default


def _save_state(db: HistoryDB, key: str, value: Any) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with db._connect() as conn:
        conn.execute(
            "INSERT INTO pipeline_state(key, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, json.dumps(value), now),
        )


def distill_curriculum(
    settings: Settings,
    db: HistoryDB,
    logger: logging.Logger,
    max_items: int = 8,
    allow_ollama_refine: bool = True,
) -> int:
    """Evaluate recent episodes and append high-scoring pairs into auto_curriculum.jsonl."""
    training_dir = settings.base_dir / "training"
    base_curriculum = training_dir / "studio_curriculum.jsonl"
    auto_curriculum = training_dir / "auto_curriculum.jsonl"
    merged_curriculum = training_dir / "merged_curriculum.jsonl"

    seen_hashes: list[str] = _load_state(db, SEEN_KEY, [])
    seen_set = set(seen_hashes)

    existing_auto: list[dict[str, Any]] = []
    if auto_curriculum.is_file():
        for line in auto_curriculum.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    existing_auto.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    known_facts = {str(r.get("fact", "")).strip().lower() for r in existing_auto}

    with db._connect() as conn:
        rows = conn.execute(
            "SELECT topic_hash, topic, title, script_json FROM episodes ORDER BY id DESC LIMIT 30"
        ).fetchall()

    added = 0
    for topic_hash, _topic, _title, script_raw in rows:
        if added >= max_items:
            break
        if topic_hash in seen_set:
            continue
        seen_set.add(topic_hash)
        seen_hashes.append(topic_hash)
        try:
            pkg = json.loads(script_raw)
        except Exception:
            continue
        if spoken_issue(pkg):
            continue
        graded = score_episode(pkg)
        fact = graded["fact"]
        opening = graded["opening"]
        if graded["score"] < 78.0 and allow_ollama_refine and fact and opening:
            better = _critique_and_refine(fact, opening, graded["feedback"], settings, logger)
            if better:
                cand_pkg = {**pkg, "narration": better + " " + " ".join(str(pkg.get("narration", "")).split()[20:])}
                regraded = score_episode(cand_pkg)
                if regraded["score"] >= 74.0:
                    opening = better
                    graded["score"] = regraded["score"]

        if graded["score"] >= 74.0 and 12 <= len(fact) <= 140 and 45 <= len(opening) <= 255:
            if fact.lower() not in known_facts:
                idx = len(existing_auto)
                split = "dev" if idx % 7 == 5 else ("test" if idx % 7 == 6 else "train")
                entry = {"split": split, "fact": fact, "opening": opening, "score": graded["score"]}
                existing_auto.append(entry)
                known_facts.add(fact.lower())
                added += 1

    _save_state(db, SEEN_KEY, seen_hashes[-200:])

    if added > 0 or not merged_curriculum.is_file():
        auto_curriculum.parent.mkdir(parents=True, exist_ok=True)
        auto_curriculum.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in existing_auto),
            encoding="utf-8",
        )
        merged_rows: list[dict[str, Any]] = []
        if base_curriculum.is_file():
            for line in base_curriculum.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    merged_rows.append(json.loads(line))
        ranked_auto = sorted(existing_auto, key=lambda r: float(r.get("score", 0.0)), reverse=True)[:18]
        merged_rows.extend({"split": r["split"], "fact": r["fact"], "opening": r["opening"]} for r in ranked_auto)
        merged_curriculum.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged_rows),
            encoding="utf-8",
        )
        logger.info("Self-curriculum updated: +%d new examples (%d total)", added, len(merged_rows))
    return added


def _ollama_binary() -> str:
    found = shutil.which("ollama")
    if found:
        return found
    win_exe = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return str(win_exe) if win_exe.is_file() else "ollama"


def _refresh_modelfile_and_model(
    settings: Settings,
    top_examples: list[dict[str, Any]],
    logger: logging.Logger,
) -> bool:
    """Update Modelfile.parallax7b with distilled exemplars and rebuild parallax-7b in Ollama."""
    modelfile = settings.base_dir / "training" / "Modelfile.parallax7b"
    exemplar_lines = " | ".join(
        f"{r['opening'][:130]}" for r in top_examples[-3:] if r.get("opening")
    )
    sys_prompt = (
        "You are the autonomous AI showrunner for Parallax Pulse. Write natural, punchy conversational "
        "spoken scripts with crisp punctuation pauses for neural TTS voiceovers, zero textbook stiffness, "
        "tight visual scene choices, and unforgettable opening hooks."
    )
    if exemplar_lines:
        sys_prompt += f" Emulate this studio opening cadence: {exemplar_lines}"
    content = (
        "FROM qwen2.5:7b\n\n"
        "PARAMETER temperature 0.56\n"
        "PARAMETER num_ctx 3072\n"
        "PARAMETER repeat_penalty 1.12\n\n"
        f'SYSTEM """{sys_prompt.replace(chr(34), chr(39))}"""\n'
    )
    modelfile.write_text(content, encoding="utf-8")
    try:
        res = subprocess.run(
            [_ollama_binary(), "create", "parallax-7b", "-f", str(modelfile)],
            cwd=settings.base_dir,
            capture_output=True,
            text=True,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            logger.info("Updated Ollama model parallax-7b from self-distilled Modelfile")
            return True
        logger.warning("ollama create parallax-7b exited %d: %s", res.returncode, res.stderr.strip()[:200])
    except Exception as exc:
        logger.warning("Failed to refresh parallax-7b: %s", exc)
    return False


def run_self_training(
    settings: Settings,
    db: HistoryDB,
    logger: logging.Logger,
    force: bool = False,
) -> dict[str, Any]:
    """Run autonomous distillation and conditionally execute 7B LoRA retraining + NLL promotion gate."""
    state = _load_state(db, STATE_KEY, {"last_trained_at": 0.0, "untrained_examples": 0, "generation": 0})
    added = distill_curriculum(settings, db, logger, max_items=8, allow_ollama_refine=True)
    untrained = int(state.get("untrained_examples", 0)) + added
    elapsed = time.time() - float(state.get("last_trained_at", 0.0))

    should_train = force or untrained >= 6 or (untrained >= 1 and elapsed >= 12 * 3600)
    state["untrained_examples"] = untrained
    if not should_train:
        _save_state(db, STATE_KEY, state)
        return {"trained": False, "added": added, "untrained_examples": untrained, "generation": state.get("generation", 0)}

    out_dir = settings.data_dir / "lora-7b"
    out_dir.mkdir(parents=True, exist_ok=True)
    merged = settings.base_dir / "training" / "merged_curriculum.jsonl"
    data_arg = merged if merged.is_file() else (settings.base_dir / "training" / "studio_curriculum.jsonl")
    logger.info("Starting autonomous 7B LoRA training cycle (data=%s)...", data_arg.name)
    proc = subprocess.run(
        [sys.executable, "-m", "training.train_lora", "--data", str(data_arg), "--out", str(out_dir)],
        cwd=settings.base_dir,
        capture_output=True,
        text=True,
        timeout=1500,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
    )
    if proc.returncode != 0:
        logger.warning("Self-training cycle failed (%d): %s", proc.returncode, proc.stderr[-300:])
        _save_state(db, STATE_KEY, state)
        return {"trained": False, "added": added, "error": proc.stderr[-200:]}

    report_path = out_dir / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    base_nll = float(report.get("base_test_nll", 0.0))
    adapter_nll = float(report.get("adapter_test_nll", 0.0))
    promoted = adapter_nll > 0 and base_nll > 0 and adapter_nll < base_nll

    gen = int(state.get("generation", 0)) + (1 if promoted else 0)
    auto_file = settings.base_dir / "training" / "auto_curriculum.jsonl"
    top_examples: list[dict[str, Any]] = []
    if auto_file.is_file():
        top_examples = [json.loads(line) for line in auto_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        top_examples.sort(key=lambda r: float(r.get("score", 0.0)), reverse=True)

    if promoted:
        _refresh_modelfile_and_model(settings, top_examples[:3], logger)

    record = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "generation": gen,
        "examples": int(report.get("examples", 0)),
        "base_test_nll": round(base_nll, 4),
        "adapter_test_nll": round(adapter_nll, 4),
        "delta_nll": round(base_nll - adapter_nll, 4),
        "promoted": promoted,
    }
    history_path = out_dir / "history.jsonl"
    with history_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")

    state.update({"last_trained_at": time.time(), "untrained_examples": 0, "generation": gen, "last_record": record})
    _save_state(db, STATE_KEY, state)
    logger.info(
        "7B self-training gen=%d complete: base_nll=%.4f adapter_nll=%.4f promoted=%s",
        gen,
        base_nll,
        adapter_nll,
        promoted,
    )
    return {"trained": True, "added": added, **record}


def maybe_run_self_training(settings: Settings, db: HistoryDB, logger: logging.Logger) -> None:
    """Safely check and run self-training from background workers without blocking normal cycles."""
    try:
        state = _load_state(db, STATE_KEY, {"last_checked_at": 0.0})
        if time.time() - float(state.get("last_checked_at", 0.0)) < 1800:
            return
        state["last_checked_at"] = time.time()
        _save_state(db, STATE_KEY, state)
        run_self_training(settings, db, logger, force=False)
    except Exception as exc:
        logger.warning("Autonomous self-training check skipped: %s", exc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Run distillation & conditional training once")
    parser.add_argument("--force", action="store_true", help="Force LoRA training and Modelfile refresh immediately")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    logger = logging.getLogger("self_trainer")
    settings = get_settings()
    db = HistoryDB(settings.db_path)
    result = run_self_training(settings, db, logger, force=args.force or not args.once)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
