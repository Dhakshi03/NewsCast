# Google Sign-In Design

## Goal

Let Newscast users create an account or sign in with Google from the existing landing page, while retaining the app's current server-side session and authorization behavior.

## Existing Context

- The landing page in `static/js/main.js` has email/password Sign In and Create Account tabs.
- `backend/auth.py` creates Flask sessions for authenticated users; protected news and podcast routes depend on those sessions.
- `User.email` is unique and `User.password_hash` is required.
- Vercel production is served from `newscast-flame.vercel.app`.

## Design

Use Google Identity Services (GIS) on the existing landing page. The frontend obtains a Google ID token and posts it to a new `/api/auth/google` endpoint. The endpoint verifies the token server-side with Google's supported authentication library, checks the configured web client ID as the token audience, and requires a verified email. The app must identify Google accounts by Google's stable `sub` claim, not by email alone.

Add a Google-specific `GoogleIdentity` table with a unique Google subject and a user foreign key. This avoids modifying existing `users` rows and lets `db.create_all()` create the new table without a migration. On a known Google subject, sign into the associated Newscast user. If the verified Google email matches an existing Newscast email account, attach the Google subject to that user and sign them in. This automatic linking is intentional: it trusts Google's cryptographically verified `email_verified` claim and the configured token audience. Otherwise, create a user using Google's verified email and name claim, create default preferences, attach the identity, and start the existing Flask session. Never overwrite the name on an existing Newscast user during linking. Since `User.password_hash` is required, Google-only users receive a cryptographically random, unusable password hash and sign in through Google; password sign-in or recovery is unavailable unless a separate password setup/recovery feature is added later. Losing access to the linked Google account is outside this feature's recovery scope.

The landing page will display a GIS button alongside the existing email/password form. When `GOOGLE_CLIENT_ID` is unset, hide the button and preserve the existing authentication flow. The public client ID may be returned by a small config endpoint; no client secret is needed for the GIS ID-token flow. The frontend posts the credential over same-origin HTTPS, then follows the same preferences/onboarding/dashboard path as password authentication.

## Error Handling and Security

- Reject missing, invalid, expired, wrong-audience, or unverified-email credentials with a generic authentication error; do not create a session.
- Handle an already-linked Google subject as a normal sign-in and handle database uniqueness races by reloading the existing identity where possible.
- Automatic email matching is allowed only after server-side ID-token verification and only when Google's `email_verified` claim is true.
- Never trust frontend-provided name or email in place of verified token claims.
- Keep the Google client ID in Vercel environment configuration and expose it only as a public identifier; do not add client secrets or credentials to the repository.
- Keep existing email/password registration, login, logout, and protected route behavior unchanged.

## Configuration and Rollout

Add `GOOGLE_CLIENT_ID` to `config.py` and `.env.example`. Add Google Cloud setup notes to `README.md`: create a Web OAuth client, register `https://newscast-flame.vercel.app` as an authorized JavaScript origin, and set the client ID in Vercel Production (and Preview if desired). Redeploy after configuration. The button remains hidden until configured.

## Verification

- Unit or route tests cover valid verified claims, existing linked identity, verified-email account linking, new account plus preference creation, invalid token, unverified email, and missing configuration.
- Manual production check: the Google button appears after configuration, successful sign-in reaches onboarding or dashboard, `/api/auth/me` returns the signed-in user, and a protected news request no longer returns 401.
- Existing email/password sign-in and account creation continue to work.

## Out of Scope

- Google API access beyond sign-in, profile enrichment beyond token claims, account unlinking, password reset, and linking through other identity providers.
