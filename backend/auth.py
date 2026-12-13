from functools import wraps
import secrets

from flask import Blueprint, current_app, g, jsonify, request, session
from sqlalchemy.exc import IntegrityError
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from backend.extensions import db
from backend.models import GoogleIdentity, User, UserPreference

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="newscast-auth")


def generate_auth_token(user_id: int, email: str = "", name: str = "") -> str:
    return _serializer().dumps({"user_id": user_id, "email": email, "name": name})


def verify_auth_token(token: str, max_age: int = 60 * 60 * 24 * 14):
    try:
        return _serializer().loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None


def get_current_user():
    if hasattr(g, "_current_user") and g._current_user is not None:
        return g._current_user

    token_data = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token_data = verify_auth_token(auth_header[7:].strip())
    if not isinstance(token_data, dict):
        token_data = {}

    # The signed token is the source of truth; the cookie session is a fallback.
    user_id = token_data.get("user_id") or session.get("user_id")
    rehydrate_email = (token_data.get("email") or session.get("user_email") or "").strip().lower() or None
    rehydrate_name = token_data.get("name") or session.get("user_name") or "Listener"
    if not user_id and not rehydrate_email:
        return None

    user = db.session.get(User, user_id) if user_id else None
    if user and rehydrate_email and (user.email or "").lower() != rehydrate_email:
        # On serverless each instance may have its own database, so the same numeric id
        # can belong to a different person here. Never trust the id over the signed email.
        user = None

    if not user and rehydrate_email:
        # Serverless cold-start /tmp DB rehydration from signed token or session cookie
        existing_by_email = User.query.filter_by(email=rehydrate_email).first()
        if existing_by_email:
            user = existing_by_email
        else:
            user = User(
                name=rehydrate_name,
                email=rehydrate_email,
                password_hash=generate_password_hash("rehydrated-session"),
                onboarding_completed=True,
            )
            db.session.add(user)
            db.session.flush()
            db.session.add(
                UserPreference(
                    user_id=user.id,
                    preferred_voice=current_app.config.get("TTS_DEFAULT_VOICE", "en-US-AndrewNeural"),
                )
            )
            db.session.commit()

    g._current_user = user
    return user


def _remember_session(user) -> None:
    session["user_id"] = user.id
    session["user_email"] = user.email
    session["user_name"] = user.name
    session.permanent = True


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user:
            return jsonify({"error": "Authentication required"}), 401
        return fn(*args, **kwargs)

    return wrapper


@auth_bp.route("/google/config", methods=["GET"])
def google_config():
    return jsonify({"client_id": current_app.config.get("GOOGLE_CLIENT_ID", "")})


@auth_bp.route("/google", methods=["POST"])
def google_login():
    client_id = current_app.config.get("GOOGLE_CLIENT_ID", "")
    if not client_id:
        return jsonify({"error": "Google sign-in is not configured"}), 503

    data = request.get_json(silent=True)
    credential = data.get("credential") if isinstance(data, dict) else None
    if not isinstance(credential, str) or not credential.strip():
        return jsonify({"error": "Google sign-in could not be verified"}), 401

    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token

        claims = id_token.verify_oauth2_token(
            credential.strip(), google_requests.Request(), client_id
        )
    except Exception:
        return jsonify({"error": "Google sign-in could not be verified"}), 401

    google_sub = claims.get("sub")
    email = claims.get("email")
    if not isinstance(google_sub, str) or not google_sub.strip():
        return jsonify({"error": "Google sign-in could not be verified"}), 401
    if not isinstance(email, str) or not email.strip() or claims.get("email_verified") is not True:
        return jsonify({"error": "Google sign-in requires a verified email"}), 401

    google_sub = google_sub.strip()
    email = email.strip().lower()
    name = (claims.get("name") or email.split("@", 1)[0]).strip()[:120]

    identity = GoogleIdentity.query.filter_by(google_sub=google_sub).first()
    user = identity.user if identity else User.query.filter_by(email=email).first()

    if user:
        linked_identity = GoogleIdentity.query.filter_by(user_id=user.id).first()
        if linked_identity and linked_identity.google_sub != google_sub:
            return jsonify({"error": "This account uses a different Google sign-in"}), 409
    else:
        user = User(
            name=name or email.split("@", 1)[0],
            email=email,
            password_hash=generate_password_hash(secrets.token_urlsafe(48)),
            onboarding_completed=False,
        )
        db.session.add(user)
        db.session.flush()
        db.session.add(
            UserPreference(
                user_id=user.id,
                preferred_voice=current_app.config.get("TTS_DEFAULT_VOICE", "en-US-AndrewNeural"),
            )
        )

    if not identity:
        db.session.add(GoogleIdentity(google_sub=google_sub, user_id=user.id))

    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        identity = GoogleIdentity.query.filter_by(google_sub=google_sub).first()
        if identity:
            user = identity.user
        else:
            user = User.query.filter_by(email=email).first()
            if not user:
                return jsonify({"error": "Google sign-in could not be completed. Please retry."}), 503
            linked_identity = GoogleIdentity.query.filter_by(user_id=user.id).first()
            if linked_identity:
                return jsonify({"error": "This account uses a different Google sign-in"}), 409
            db.session.add(GoogleIdentity(google_sub=google_sub, user_id=user.id))
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                identity = GoogleIdentity.query.filter_by(google_sub=google_sub).first()
                if not identity:
                    return jsonify({"error": "Google sign-in could not be completed. Please retry."}), 503
                user = identity.user

    session.clear()
    _remember_session(user)
    return jsonify({"user": user.to_dict(), "token": generate_auth_token(user.id, user.email, user.name)})


@auth_bp.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not name or len(name) < 2:
        return jsonify({"error": "Name must be at least 2 characters"}), 400
    if not email or "@" not in email:
        return jsonify({"error": "Valid email address is required"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400

    existing = User.query.filter_by(email=email).first()
    if existing:
        return jsonify({"error": "An account with this email already exists"}), 409

    user = User(
        name=name,
        email=email,
        password_hash=generate_password_hash(password),
        onboarding_completed=bool(data.get("onboarding_completed", False)),
    )
    db.session.add(user)
    db.session.flush()

    pref = UserPreference(
        user_id=user.id,
        preferred_voice=current_app.config.get("TTS_DEFAULT_VOICE", "en-US-AndrewNeural"),
    )
    db.session.add(pref)
    db.session.commit()

    _remember_session(user)

    return (
        jsonify(
            {
                "user": user.to_dict(),
                "token": generate_auth_token(user.id, user.email, user.name),
            }
        ),
        201,
    )


@auth_bp.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    user = User.query.filter_by(email=email).first()
    if not user or not check_password_hash(user.password_hash, password):
        return jsonify({"error": "Invalid email or password"}), 401

    _remember_session(user)

    return jsonify(
        {
            "user": user.to_dict(),
            "token": generate_auth_token(user.id, user.email, user.name),
        }
    )


@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"message": "Logged out successfully"})


@auth_bp.route("/me", methods=["GET"])
def me():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Not authenticated"}), 401
    return jsonify(
        {
            "user": user.to_dict(),
            "token": generate_auth_token(user.id, user.email, user.name),
        }
    )

