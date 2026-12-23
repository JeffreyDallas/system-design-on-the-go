"""Provider-neutral performance cues for conversational audio delivery."""
from __future__ import annotations

import json
import re

from .util import sha256

PERFORMANCE_FORMAT = "performance-v1"
MIN_PAUSE_MS = 0
MAX_PAUSE_MS = 1_200


def _pause_after(text: str) -> int:
    stripped = text.rstrip()
    if stripped.endswith(("...", "…")):
        return 650
    if stripped.endswith(("?", "!")):
        return 360
    if stripped.endswith((".", ":", ";")):
        return 240
    return 160


def _delivery_style(text: str) -> str:
    if re.search(r"\b(I think|I'm not sure|let me think|my concern)\b", text, re.I):
        return "reflective"
    if re.search(r"\b(agreed|exactly|right)\b", text, re.I):
        return "affirming"
    return "conversational"


def build_performance_plan(episode: dict) -> dict:
    """Create sparse cues without putting markup into the public transcript."""
    cues = []
    previous_speaker = None
    for turn in episode["turns"]:
        speaker = turn["speaker"]
        speaker_change = previous_speaker is not None and speaker != previous_speaker
        cues.append({
            "speaker": speaker,
            "pause_before_ms": 280 if speaker_change else (0 if previous_speaker is None else 100),
            "pause_after_ms": _pause_after(turn["text"]),
            "delivery": _delivery_style(turn["text"]),
        })
        previous_speaker = speaker
    return {"format": PERFORMANCE_FORMAT, "turns": cues}


def validate_performance(plan: dict, episode: dict) -> dict:
    if plan.get("format") != PERFORMANCE_FORMAT:
        raise ValueError(f"Performance plan must use {PERFORMANCE_FORMAT}")
    cues = plan.get("turns")
    turns = episode.get("turns")
    if not isinstance(cues, list) or len(cues) != len(turns or []):
        raise ValueError("Performance plan must contain one cue per dialogue turn")
    for index, (cue, turn) in enumerate(zip(cues, turns)):
        if cue.get("speaker") != turn.get("speaker"):
            raise ValueError(f"Performance cue {index} does not match its dialogue speaker")
        for key in ("pause_before_ms", "pause_after_ms"):
            value = cue.get(key)
            if not isinstance(value, int) or not MIN_PAUSE_MS <= value <= MAX_PAUSE_MS:
                raise ValueError(f"Performance cue {index} has an invalid {key}")
        if cue.get("delivery") not in {"conversational", "reflective", "affirming"}:
            raise ValueError(f"Performance cue {index} has an invalid delivery style")
    return plan


def performance_hash(plan: dict) -> str:
    return sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode())
