"""Run Nexus Chat on its own: python app.py  ->  http://127.0.0.1:5093/chat/
(this computer only)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, redirect, request  # noqa: E402

from nexus_chat import nexus_chat_bp  # noqa: E402


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or os.urandom(32)
    app.config["CHAT_BROWSER_AUTH"] = lambda: request.remote_addr in ("127.0.0.1", "::1")
    if os.environ.get("CHAT_INSTANCE"):
        app.config["CHAT_INSTANCE"] = os.environ["CHAT_INSTANCE"]
    app.register_blueprint(nexus_chat_bp)
    app.add_url_rule("/", "index", lambda: redirect("/chat/"))
    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5093)), threaded=True)
