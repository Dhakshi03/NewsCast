# Google Sign-In Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add Google sign-in and registration to Newscast while preserving existing email/password authentication and protected routes.

**Architecture:** Add a Google-specific identity table keyed by the verified Google `sub`, verify Google ID tokens on the Flask server, link verified matching emails to existing users, and create the same Flask session used by current authentication. Render the Google Identity Services button from the existing landing page only when a public web client ID is configured.

**Tech Stack:** Flask, Flask-SQLAlchemy, Google Identity Services JavaScript, `google-auth`, vanilla ES modules, Vercel environment variables.

---

## File Map

- `requirements.txt`: Add the official Python Google authentication library.
- `config.py`: Read `GOOGLE_CLIENT_ID` from the environment.
- `backend/models.py`: Add a Google identity table without changing existing user columns.
- `backend/auth.py`: Expose the configured public client ID and add the verified-token sign-in endpoint.
- `static/js/main.js`: Add a Google button and credential callback to the existing landing form.
- `static/css/styles.css`: Style the Google button container and inline auth errors if custom styling is required.
- `.env.example`: Document the optional client ID.
- `README.md`: Document Google Cloud and Vercel setup.

## Task 1: Add Google Auth Configuration and Identity Storage

**Files:** `requirements.txt`, `config.py`, `backend/models.py`, `.env.example`

- [ ] Add `google-auth` to `requirements.txt` and `GOOGLE_CLIENT_ID=` to `.env.example`.
- [ ] Add `GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()` to `Config`.
- [ ] Add a `GoogleIdentity` SQLAlchemy model with integer primary key, unique `google_sub`, unique `user_id` foreign key to `users.id`, and relationship to `User`; keep one Google identity per Newscast user for this feature.
- [ ] Confirm `db.create_all()` will create this new table while leaving existing user schema intact.

## Task 2: Implement Server-Side Google Sign-In

**Files:** `backend/auth.py`

- [ ] Add `GET /api/auth/google/config`, returning only `{"client_id": configured_value}`; return an empty string when disabled.
- [ ] Add `POST /api/auth/google`, accepting a JSON `credential` ID token. If the field is absent, non-string, or blank, return the same generic 401 as any invalid credential before calling the verifier. Return a generic 503 if Google sign-in is not configured.
- [ ] Verify the token with `google.oauth2.id_token.verify_oauth2_token(credential, google.auth.transport.requests.Request(), GOOGLE_CLIENT_ID)`. Require non-empty `sub`, `email`, and `email_verified is True`; normalize email with `.strip().lower()`.
- [ ] Find a known `GoogleIdentity` by `sub`. If found, use its user. Otherwise look up `User` by verified normalized email. Attach the Google subject to a matching user without overwriting that user's name.
- [ ] For an unknown email, create a `User` using the verified name (fallback to the email local part), a cryptographically random hashed unusable password, and `onboarding_completed=False`. Add the default `UserPreference` using the configured default voice, then add the Google identity.
- [ ] Commit the user/preference/identity changes together. On `IntegrityError`, roll back and reload by `google_sub`; if found, sign into its user. Otherwise reload by normalized verified email. If the matching user exists and has no Google identity, attach the subject and retry once. If that user already has a different Google subject, return a generic 409 account-link conflict and do not sign in. If no account exists after rollback, return a generic 503 so the user can retry.
- [ ] Clear any previous session, set `session["user_id"]`, set `session.permanent = True`, and return the same `user` payload shape used by password login.

## Task 3: Add the Google Button to the Landing Page

**Files:** `static/js/main.js`, optionally `static/css/styles.css`

- [ ] Add a Google button container and a visible inline error message in `renderLanding` while leaving the existing password form unchanged.
- [ ] Fetch `/api/auth/google/config` when rendering the landing page. If no client ID is set, hide the Google button container.
- [ ] Load `https://accounts.google.com/gsi/client` once, initialize GIS with the configured client ID, and render the standard Google button into the container.
- [ ] In the credential callback, post only the ID token to `/api/auth/google` via `apiRequest`. On success set `appState.user`, load preferences, and navigate to onboarding or dashboard using the same branch as email/password sign-in.
- [ ] Show safe, actionable inline errors for configuration/network/token errors; do not log or display the raw credential.

## Task 4: Document Google Cloud and Vercel Setup

**Files:** `README.md`

- [ ] Document creating a Google OAuth Web client ID in Google Cloud and adding `https://newscast-flame.vercel.app` as an authorized JavaScript origin. Include localhost origin for local development.
- [ ] Document setting `GOOGLE_CLIENT_ID` in Vercel Production (and Preview if used) and redeploying. State that the client ID is public and that no client secret is needed for this GIS ID-token flow.
- [ ] Explain that Google-only accounts authenticate through Google; password setup/recovery is not included.

## Production Configuration and Manual Acceptance

- [ ] Obtain the user's Google Web client ID; do not invent credentials or commit secrets.
- [ ] Add the ID to Vercel's `GOOGLE_CLIENT_ID` production environment variable and redeploy after the user supplies it.
- [ ] In a browser, confirm the button appears, new Google users reach onboarding, existing verified-email accounts are linked and signed in, `/api/auth/me` reflects the signed-in user, and protected news routes no longer return 401.
- [ ] Confirm the existing email/password registration and sign-in UI remains present.

Automated test creation and execution are deferred unless the user asks for tests or implementation verification. Keep the security cases in the acceptance checklist above and do not claim them as verified without explicit follow-up authorization.

The workspace has no Git repository, so implementation commits are unavailable unless the project is later placed in a repository.
