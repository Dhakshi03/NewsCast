import base64
import json
import os
import re
import time
from typing import Any, Optional
import requests

GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"
GEMINI_ALT_MODEL = "gemini-3.5-flash"
# Set once a configured Gemini model turns out to be retired (404), so later calls skip the dead model.
_gemini_model_override: Optional[str] = None


class LLMClient:
    """Configurable LLM client supporting Gemini, OpenAI, Groq, OpenRouter, or compatible endpoints."""

    def __init__(self):
        self.provider = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
        self.api_key = os.getenv("LLM_API_KEY", "").strip()
        self.model = os.getenv("LLM_MODEL", "").strip()
        self.base_url = os.getenv("LLM_BASE_URL", "").strip()

        if not self.model:
            defaults = {
                "gemini": GEMINI_FALLBACK_MODEL,
                "openai": "gpt-4o-mini",
                "groq": "llama-3.3-70b-versatile",
                "openrouter": "google/gemini-2.5-flash",
            }
            self.model = defaults.get(self.provider, GEMINI_FALLBACK_MODEL)
        if self.provider == "gemini" and _gemini_model_override:
            self.model = _gemini_model_override

    def _gemini_post(self, payload: dict, timeout: float, _retried: bool = False) -> requests.Response:
        global _gemini_model_override
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            if _retried:
                raise
            print(f"[llm] gemini {self.model} request failed ({type(exc).__name__}); retrying once")
            return self._gemini_post(payload, timeout, _retried=True)
        if resp.status_code == 404 and self.model != GEMINI_FALLBACK_MODEL:
            # Configured model was retired: switch to a current one and retry.
            _gemini_model_override = GEMINI_FALLBACK_MODEL
            self.model = GEMINI_FALLBACK_MODEL
            return self._gemini_post(payload, timeout, _retried)
        if resp.status_code in (429, 500, 503) and not _retried:
            # Busy or rate-limited: try once more on the other fast model (separate capacity and quota).
            original = self.model
            self.model = GEMINI_ALT_MODEL if original == GEMINI_FALLBACK_MODEL else GEMINI_FALLBACK_MODEL
            print(f"[llm] gemini {original} returned {resp.status_code}; retrying on {self.model}")
            time.sleep(0.4)
            try:
                return self._gemini_post(payload, timeout, _retried=True)
            finally:
                self.model = original
        if resp.status_code >= 400:
            print(f"[llm] gemini {self.model} returned {resp.status_code}")
        return resp

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.35,
        max_tokens: int = 2400,
    ) -> Optional[str]:
        if not self.api_key:
            return None

        try:
            if self.provider == "gemini":
                return self._call_gemini(system_prompt, user_prompt, temperature, max_tokens)
            return self._call_openai_compatible(system_prompt, user_prompt, temperature, max_tokens)
        except Exception as exc:
            print(f"[llm] {self.provider} call failed: {type(exc).__name__}")
            return None

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        max_tokens: int = 2400,
    ) -> Optional[dict[str, Any]]:
        raw = self.generate_text(
            system_prompt + "\nRespond ONLY with valid JSON. Do not wrap in markdown code fences if avoidable.",
            user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if not raw:
            return None
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    return None
            return None

    def transcribe_audio(self, audio_bytes: bytes, mime_type: str = "audio/webm", quick: bool = False) -> Optional[str]:
        """Server-side speech-to-text fallback for browsers without working Web Speech recognition."""
        if not self.api_key or not audio_bytes:
            return None
        mime = (mime_type or "audio/webm").split(";")[0].strip() or "audio/webm"
        try:
            if self.provider == "gemini":
                payload = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {
                                    "text": (
                                        "Transcribe the spoken words in this recording exactly as spoken, in English. "
                                        "Return only the transcript text with no quotes or commentary. "
                                        "If the recording is silent, only noise, or has no clear speech, return exactly NO_SPEECH. "
                                        "Never guess or invent words."
                                    )
                                },
                                {"inline_data": {"mime_type": mime, "data": base64.b64encode(audio_bytes).decode("ascii")}},
                            ],
                        }
                    ],
                    "generationConfig": {"temperature": 0.0, "maxOutputTokens": 300},
                }
                # quick = live preview: one short attempt, no retries (the final transcript does the retrying).
                resp = self._gemini_post(payload, timeout=8 if quick else 30, _retried=quick)
                resp.raise_for_status()
                candidates = resp.json().get("candidates") or []
                if not candidates:
                    return None
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts).strip().strip('"')
                if "NO_SPEECH" in text.upper().replace(" ", "_"):
                    return ""
                return text or None

            if self.provider in {"openai", "groq"} or self.base_url:
                base = self.base_url or (
                    "https://api.groq.com/openai/v1" if self.provider == "groq" else "https://api.openai.com/v1"
                )
                model = "whisper-large-v3-turbo" if self.provider == "groq" else "whisper-1"
                ext = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4", "audio/mpeg": "mp3", "audio/wav": "wav"}.get(mime, "webm")
                resp = requests.post(
                    f"{base.rstrip('/')}/audio/transcriptions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    files={"file": (f"speech.{ext}", audio_bytes, mime)},
                    data={"model": model, "language": "en"},
                    timeout=30,
                )
                resp.raise_for_status()
                return (resp.json().get("text") or "").strip() or None
        except Exception:
            return None
        return None

    def _call_gemini(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> Optional[str]:
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        resp = self._gemini_post(payload, timeout=25)
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts).strip() or None

    def _call_openai_compatible(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> Optional[str]:
        base = self.base_url
        if not base:
            base_map = {
                "openai": "https://api.openai.com/v1",
                "groq": "https://api.groq.com/openai/v1",
                "openrouter": "https://openrouter.ai/api/v1",
            }
            base = base_map.get(self.provider, "https://api.openai.com/v1")

        url = f"{base.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        resp = requests.post(url, headers=headers, json=payload, timeout=25)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return None
        return (choices[0].get("message", {}).get("content") or "").strip() or None


def get_llm_client() -> LLMClient:
    return LLMClient()

