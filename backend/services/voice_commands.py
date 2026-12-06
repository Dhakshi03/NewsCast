import re


def parse_local_voice_command(transcript: str) -> dict:
    """
    Fast deterministic parser for local playback commands without LLM calls.
    Returns {"type": "playback"|"deep_dive"|"question", "action": ..., ...}
    """
    text = re.sub(r"\s+", " ", (transcript or "").strip().lower())
    if not text:
        return {"type": "unknown", "action": "none", "raw": transcript}

    # Speed commands e.g. "play at 1.5x" or "speed 1.25"
    speed_match = re.search(r"(?:play\s+at|set\s+speed(?:\s+to)?|speed)\s+(\d+(?:\.\d+)?)\s*x?", text)
    if speed_match:
        try:
            speed = float(speed_match.group(1))
            allowed = [0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0]
            closest = min(allowed, key=lambda x: abs(x - speed))
            return {"type": "playback", "action": "set_speed", "value": closest, "raw": transcript}
        except ValueError:
            pass

    if any(p in text for p in ["pause", "stop playback", "hold on", "stop playing"]):
        return {"type": "playback", "action": "pause", "raw": transcript}

    if any(p in text for p in ["resume", "continue playing", "play podcast", "unpause", "keep playing"]) or text == "play":
        return {"type": "playback", "action": "resume", "raw": transcript}

    if any(p in text for p in ["skip this story", "next story", "skip story", "next segment", "skip ahead"]):
        return {"type": "playback", "action": "next_story", "raw": transcript}

    if any(p in text for p in ["previous story", "last story", "go back a story"]):
        return {"type": "playback", "action": "prev_story", "raw": transcript}

    if any(p in text for p in ["repeat that", "say that again", "repeat story", "start this story over"]):
        return {"type": "playback", "action": "repeat_story", "raw": transcript}

    if any(p in text for p in ["go back 15", "rewind 15", "back 15 seconds", "rewind"]):
        return {"type": "playback", "action": "rewind_15", "raw": transcript}

    if any(p in text for p in ["forward 15", "skip 15", "ahead 15 seconds", "fast forward"]):
        return {"type": "playback", "action": "forward_15", "raw": transcript}

    if any(p in text for p in ["deep dive", "open deep dive", "explore this story"]):
        return {"type": "deep_dive", "action": "open_deep_dive", "query": transcript, "raw": transcript}

    return {"type": "question", "action": "ask_assistant", "query": transcript, "raw": transcript}

