# Newscast — AI-Powered Personalised and Interactive News Platform

**Listen when you want. Explore when you're curious. Go deeper when something matters.**

Newscast transforms daily multi-source news into personalised audio podcasts with synchronised dynamic news cards, Spotify-lyrics-style transcripts, voice commands, contextual AI Q&A, on-demand Deep Dives (structured articles, dedicated podcasts, or both), and offline local-first persistence via IndexedDB + OPFS.

## Architecture Overview

- **Backend**: Python + Flask + SQLAlchemy + SQLite (`app.py`, `backend/`)
  - **News Collection (`news_collector.py`)**: Live curated RSS feeds across 13 topics + regional Google News RSS + optional NewsAPI / GNews integration.
  - **News Intelligence (`news_intelligence.py`)**: Preference filtering, relevance ranking, duplicate detection, TF-IDF cosine-similarity story clustering, multi-source corroboration vs unverified claim comparison.
  - **Podcast Generation (`podcast_script.py`, `tts_service.py`, `podcast_sync.py`)**: Duration-matched conversational scripts, Edge TTS synthesis with exact word/sentence/segment timestamps, asynchronous background job tracking.
  - **Voice & Assistant (`voice_commands.py`, `assistant_service.py`)**: Deterministic local playback command parsing + contextual AI Q&A grounded in the currently active story segment.
  - **Deep Dive Engine (`deep_dive_service.py`)**: Multi-source research pipeline, timeline construction, beginner/enthusiast/expert depth adaptation, format auto-inference (`article`, `podcast`, `both`), and follow-up Q&A reusing existing research.
- **Frontend**: HTML5 + CSS3 + Vanilla ES Modules (`templates/index.html`, `static/`)
  - **Single Shared Audio Player (`audio_player.js`)**: Continuous playback across page navigation with a persistent Mini Player.
  - **Local-First Offline Storage (`local_storage.js`, `sw.js`)**: IndexedDB for metadata/scripts/timestamps/deep dives + OPFS (with IndexedDB fallback) for MP3 audio files, plus export and storage quota management.

## Setup & Environment Variables

1. Copy `.env.example` to `.env`:
   ```bash
   copy .env.example .env
   ```
2. Configure environment variables in `.env`:

| Variable | Required | Description |
|---|---|---|
| `FLASK_SECRET_KEY` | Yes (prod) | Secret key for Flask session cookies & auth tokens |
| `DATABASE_URL` | No | Defaults to `sqlite:///newscast.db` in `instance/` |
| `GOOGLE_CLIENT_ID` | No | Google Identity Services Web client ID; enables Google sign-in when set |
| `LLM_PROVIDER` | No | `gemini` (default), `openai`, `groq`, `openrouter`, or custom |
| `LLM_API_KEY` | Recommended | API key for generative scripts, summaries, Q&A, and deep dives (never exposed to frontend). If unset, uses built-in deterministic source-grounded synthesis. |
| `LLM_MODEL` | No | Model name (e.g., `gemini-3.5-flash-lite`, `gpt-4o-mini`, `llama-3.3-70b-versatile`) |
| `LLM_BASE_URL` | No | Custom OpenAI-compatible base URL |
| `NEWSAPI_KEY` | No | Optional NewsAPI.org key to supplement built-in RSS feeds |
| `GNEWS_API_KEY` | No | Optional GNews.io key to supplement built-in RSS feeds |
| `TTS_DEFAULT_VOICE` | No | Default Edge TTS voice (e.g., `en-US-AndrewNeural`) |

3. Install dependencies & run:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt
   .\.venv\Scripts\python.exe app.py
   ```
4. Open `http://127.0.0.1:5000` in your browser.

### Google Sign-In Setup

1. In Google Cloud Console, configure the OAuth consent screen and create an OAuth client ID with application type **Web application**.
2. Add `http://localhost:5000` to **Authorized JavaScript origins** for local development and `https://newscast-app.vercel.app` (and the older `https://newscast-flame.vercel.app`) for production.
3. Set the resulting client ID as `GOOGLE_CLIENT_ID` in your local `.env` or the Vercel project's Production environment (and Preview if you use preview deployments). The client ID is public; this sign-in flow does not use a client secret.
4. Restart the local app or redeploy Vercel. The Google button appears on the sign-in page only when this variable is configured.

Google-only accounts sign in through Google. Password setup, password recovery, and unlinking Google accounts are not included.

## Deploying to Vercel (for Phone & Real-Time Access)

Newscast includes [vercel.json](vercel.json) and [api/index.py](api/index.py) configured for Python Serverless deployment (`maxDuration: 60` seconds) with automatic serverless synchronous generation and `/tmp` writable paths when `VERCEL` is set:

1. Push the project to GitHub (make sure `.env` stays gitignored).
2. Import the repository in **Vercel** and add your Environment Variables in Vercel Project Settings:
   - `FLASK_SECRET_KEY` (strong random string)
   - `GOOGLE_CLIENT_ID` (optional; configure as described above to enable Google sign-in)
   - `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`
   - Optional: `NEWSAPI_KEY`, `GNEWS_API_KEY`
   - Optional (recommended for persistent accounts across serverless cold starts): `DATABASE_URL` pointing to a Postgres database (e.g. Neon or Supabase). Note: if using Postgres, add `psycopg2-binary==2.9.10` to `requirements.txt`. Without `DATABASE_URL`, Vercel uses `/tmp/newscast.db` while your generated podcasts are still saved permanently on your phone browser via IndexedDB + OPFS.
3. Deploy and open the generated `https://<your-app>.vercel.app` URL on your phone (you can also tap **Add to Home Screen** on iOS/Android for a full-screen mobile app experience).

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

