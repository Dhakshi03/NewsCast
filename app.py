import os
import time
from pathlib import Path
from flask import Flask, jsonify, render_template, request, send_from_directory

from config import Config
from backend.extensions import db
from backend.auth import auth_bp
from backend.preferences import preferences_bp
from backend.routes.news import news_bp
from backend.routes.podcasts import podcasts_bp
from backend.routes.deep_dives import deep_dives_bp
from backend.routes.assistant import assistant_bp
from backend.routes.profile import profile_bp


def create_app(test_config: dict | None = None) -> Flask:
    instance_path = None
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        instance_path = "/tmp/newscast-instance"

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
        instance_path=instance_path,
    )
    app.config.from_object(Config)

    if test_config:
        app.config.update(test_config)

    try:
        Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    Path(app.config["AUDIO_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)

    db.init_app(app)

    app.register_blueprint(auth_bp)
    app.register_blueprint(preferences_bp)
    app.register_blueprint(news_bp)
    app.register_blueprint(podcasts_bp)
    app.register_blueprint(deep_dives_bp)
    app.register_blueprint(assistant_bp)
    app.register_blueprint(profile_bp)

    with app.app_context():
        import backend.models  # noqa: F401
        # Several server instances can start at once after a deploy; if two try to create a new
        # table together, one loses the race. The table exists either way, so check again and carry on.
        for attempt in range(3):
            try:
                db.create_all()
                break
            except Exception as exc:  # noqa: BLE001
                db.session.rollback()
                print(f"[startup] create_all attempt {attempt + 1} failed: {type(exc).__name__}")
                time.sleep(0.5)

    @app.route("/api/health", methods=["GET"])
    def health():
        return jsonify(
            {
                "status": "ok",
                "llm_configured": bool(os.getenv("LLM_API_KEY", "").strip()),
                "llm_provider": os.getenv("LLM_PROVIDER", "gemini"),
            }
        )

    @app.route("/sw.js")
    def service_worker():
        resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
        resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(Path(app.static_folder) / "icons", "favicon.ico", mimetype="image/x-icon")

    @app.route("/apple-touch-icon.png")
    @app.route("/apple-touch-icon-precomposed.png")
    def apple_touch_icon():
        # iOS asks for this path directly when no link tag was seen yet.
        return send_from_directory(Path(app.static_folder) / "icons", "apple-touch-icon.png", mimetype="image/png")

    @app.route("/manifest.json")
    def manifest():
        return send_from_directory(app.static_folder, "manifest.json", mimetype="application/manifest+json")

    @app.after_request
    def edge_cache_headers(resp):
        # The app shell (HTML/JS/CSS) is the same for everyone. Let Vercel's CDN serve it from the edge
        # (s-maxage) instead of waking the Python function for each of ~15 files. Browsers still
        # revalidate every load, and every deploy starts with a fresh CDN cache, so updates show at once.
        path = request.path
        if (
            request.method == "GET"
            and resp.status_code == 200
            and not path.startswith("/api/")
            and path != "/sw.js"
        ):
            resp.headers["Cache-Control"] = "public, max-age=0, must-revalidate, s-maxage=86400, stale-while-revalidate=60"
        return resp

    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>")
    def serve_spa(path):
        if path.startswith("api/"):
            return jsonify({"error": "Endpoint not found"}), 404
        return render_template("index.html")

    return app


if __name__ == "__main__":
    application = create_app()
    port = int(os.getenv("PORT", "5000"))
    application.run(host="127.0.0.1", port=port, debug=False)

