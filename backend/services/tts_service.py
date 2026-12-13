import asyncio
import io
import re
from pathlib import Path
from typing import Callable, Optional

import edge_tts
from gtts import gTTS
from mutagen.mp3 import MP3


def split_sentences(text: str) -> list[str]:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", cleaned)
    return [p.strip() for p in parts if p.strip()]


def clean_text_for_tts(text: str) -> str:
    """Removes markdown formatting and URLs so Edge TTS reads smoothly without artifacts."""
    t = text or ""
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[*_`#>]+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


async def _synthesize_segment_async(text: str, voice: str, timeout_sec: float = 25.0) -> tuple[bytes, list[dict]]:
    spoken_text = clean_text_for_tts(text)
    if not spoken_text:
        return b"", []

    async def _stream():
        communicate = edge_tts.Communicate(spoken_text, voice)
        audio_chunks = bytearray()
        word_boundaries = []
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                audio_chunks.extend(chunk.get("data", b""))
            elif ctype == "WordBoundary":
                offset_sec = float(chunk.get("offset", 0)) / 10_000_000.0
                dur_sec = float(chunk.get("duration", 0)) / 10_000_000.0
                word_boundaries.append(
                    {
                        "word": chunk.get("text", ""),
                        "start": offset_sec,
                        "end": offset_sec + dur_sec,
                    }
                )
        return bytes(audio_chunks), word_boundaries

    return await asyncio.wait_for(_stream(), timeout=timeout_sec)


def _measure_mp3_duration(audio_bytes: bytes) -> float:
    if not audio_bytes:
        return 0.0
    try:
        info = MP3(io.BytesIO(audio_bytes)).info
        return float(info.length or 0.0)
    except Exception:
        return round(len(audio_bytes) / 6000.0, 3)


def _align_sentences(
    sentences: list[str],
    word_boundaries: list[dict],
    segment_start: float,
    segment_duration: float,
) -> list[dict]:
    if not sentences:
        return []

    total_chars = sum(max(1, len(s)) for s in sentences)
    aligned = []

    if word_boundaries:
        last_wb_end = max(wb["end"] for wb in word_boundaries) or segment_duration
        scale = (segment_duration / last_wb_end) if last_wb_end > 0 and segment_duration > 0 else 1.0

        wb_idx = 0
        total_wbs = len(word_boundaries)

        for idx, sent in enumerate(sentences):
            word_tokens = re.findall(r"\S+", sent)
            expected_count = max(1, len(word_tokens))
            start_wb = wb_idx
            end_wb = min(total_wbs - 1, start_wb + expected_count - 1)

            if start_wb < total_wbs:
                rel_start = word_boundaries[start_wb]["start"] * scale
                if idx == len(sentences) - 1:
                    rel_end = segment_duration
                elif end_wb + 1 < total_wbs:
                    rel_end = word_boundaries[end_wb + 1]["start"] * scale
                else:
                    rel_end = word_boundaries[end_wb]["end"] * scale
                sent_words = [
                    {
                        "word": wb["word"],
                        "start": round(segment_start + wb["start"] * scale, 3),
                        "end": round(segment_start + wb["end"] * scale, 3),
                    }
                    for wb in word_boundaries[start_wb : end_wb + 1]
                ]
                wb_idx = end_wb + 1
            else:
                prev_end = aligned[-1]["end_time"] - segment_start if aligned else 0.0
                rel_start = prev_end
                rel_end = segment_duration if idx == len(sentences) - 1 else min(segment_duration, prev_end + 1.5)
                sent_words = []

            rel_end = max(rel_start + 0.15, rel_end)
            aligned.append(
                {
                    "text": sent,
                    "start_time": round(segment_start + rel_start, 3),
                    "end_time": round(segment_start + min(segment_duration, rel_end), 3),
                    "word_timings": sent_words,
                }
            )
    else:
        cursor = 0.0
        for idx, sent in enumerate(sentences):
            proportion = max(1, len(sent)) / total_chars
            dur = (segment_duration - cursor) if idx == len(sentences) - 1 else (segment_duration * proportion)
            aligned.append(
                {
                    "text": sent,
                    "start_time": round(segment_start + cursor, 3),
                    "end_time": round(segment_start + cursor + dur, 3),
                    "word_timings": [],
                }
            )
            cursor += dur

    return aligned


def _chunk_text_by_sentence(text: str, max_chars: int = 650) -> list[str]:
    sentences = split_sentences(clean_text_for_tts(text))
    if not sentences:
        return []
    chunks = []
    cur = ""
    for sent in sentences:
        if cur and len(cur) + 1 + len(sent) > max_chars:
            chunks.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip() if cur else sent
    if cur:
        chunks.append(cur)
    return chunks


async def _synthesize_segment_chunked_async(text: str, voice: str, timeout_sec: float = 40.0) -> tuple[bytes, list[dict]]:
    chunks = _chunk_text_by_sentence(text, max_chars=650)
    if not chunks:
        return b"", []
    if len(chunks) == 1:
        return await _synthesize_segment_async(chunks[0], voice, timeout_sec=timeout_sec)

    combined_bytes = bytearray()
    combined_wbs = []
    offset_cursor = 0.0
    for chunk_text in chunks:
        c_bytes, c_wbs = await _synthesize_segment_async(chunk_text, voice, timeout_sec=timeout_sec)
        c_dur = _measure_mp3_duration(c_bytes)
        combined_bytes.extend(c_bytes)
        for wb in c_wbs:
            combined_wbs.append(
                {
                    "word": wb["word"],
                    "start": wb["start"] + offset_cursor,
                    "end": wb["end"] + offset_cursor,
                }
            )
        offset_cursor += c_dur
    return bytes(combined_bytes), combined_wbs


def _synthesize_gtts_fallback(text: str, voice: str) -> bytes:
    spoken = clean_text_for_tts(text)
    if not spoken:
        return b""
    tld = "co.uk" if "en-GB" in voice else ("co.in" if "en-IN" in voice else "com")
    buf = io.BytesIO()
    gTTS(text=spoken, lang="en", tld=tld, slow=False).write_to_fp(buf)
    return buf.getvalue()


def synthesize_podcast_segments(
    segments: list[dict],
    voice: str,
    output_path: Path,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """
    Synthesizes podcast segments concurrently (up to 3 workers, sub-chunking long segments
    with 40s per-chunk timeout), concatenates MP3 audio in exact order, and computes timestamps.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    valid_segments = [s for s in segments if (s.get("script_text") or "").strip()]
    total_count = len(valid_segments)

    async def _run_all():
        semaphore = asyncio.Semaphore(3)
        completed_count = 0

        async def _worker(seg_idx: int, seg: dict):
            nonlocal completed_count
            script = (seg.get("script_text") or "").strip()
            last_err: Optional[Exception] = None
            audio_bytes = b""
            word_boundaries: list[dict] = []

            async with semaphore:
                for attempt in range(2):
                    try:
                        audio_bytes, word_boundaries = await _synthesize_segment_chunked_async(
                            script, voice, timeout_sec=40.0
                        )
                        if audio_bytes:
                            break
                    except Exception as exc:
                        last_err = exc
                        await asyncio.sleep(0.4)

            if not audio_bytes:
                try:
                    audio_bytes = await asyncio.to_thread(_synthesize_gtts_fallback, script, voice)
                    word_boundaries = []
                except Exception as fallback_exc:
                    raise RuntimeError(f"TTS synthesis failed on segment {seg_idx}: {repr(last_err)} | fallback: {repr(fallback_exc)}")

            completed_count += 1
            if on_progress:
                try:
                    on_progress(completed_count, total_count)
                except Exception:
                    pass

            return seg_idx, seg, audio_bytes, word_boundaries

        results = await asyncio.gather(*[_worker(idx, seg) for idx, seg in enumerate(valid_segments)])
        results.sort(key=lambda item: item[0])

        combined_audio = bytearray()
        cursor = 0.0
        timed_segments = []
        timed_sentences = []

        for seg_idx, seg, audio_bytes, word_boundaries in results:
            script = (seg.get("script_text") or "").strip()
            seg_duration = _measure_mp3_duration(audio_bytes)
            seg_start = round(cursor, 3)
            seg_end = round(cursor + seg_duration, 3)

            combined_audio.extend(audio_bytes)
            sentences = split_sentences(clean_text_for_tts(script))
            aligned_sents = _align_sentences(sentences, word_boundaries, seg_start, seg_duration)

            timed_segments.append(
                {
                    **seg,
                    "segment_index": seg_idx,
                    "start_time": seg_start,
                    "end_time": seg_end,
                }
            )
            for s in aligned_sents:
                timed_sentences.append(
                    {
                        "segment_index": seg_idx,
                        "text": s["text"],
                        "start_time": s["start_time"],
                        "end_time": s["end_time"],
                        "word_timings": s["word_timings"],
                    }
                )
            cursor += seg_duration

        return bytes(combined_audio), timed_segments, timed_sentences, round(cursor, 3)

    audio_bytes, timed_segments, timed_sentences, total_duration = asyncio.run(_run_all())
    output_path.write_bytes(audio_bytes)

    return {
        "audio_path": str(output_path),
        "total_duration_seconds": total_duration,
        "segments": timed_segments,
        "sentences": timed_sentences,
    }


def synthesize_preview_clip(text: str, voice: str, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    async def _run():
        audio_bytes, _ = await _synthesize_segment_async(text, voice, timeout_sec=15.0)
        if not audio_bytes:
            raise RuntimeError("Empty preview audio returned from Edge TTS")
        return audio_bytes

    data = asyncio.run(_run())
    output_path.write_bytes(data)
    return output_path
