"""Nexus Chat: a private chat with the language models running on this machine (Ollama).

Embedded in a portal at /chat (behind its login), or standalone (python app.py,
this computer only). See README.md.
"""
from flask import Blueprint

nexus_chat_bp = Blueprint("chat", __name__, url_prefix="/chat",
                          template_folder="templates", static_folder="static", static_url_path="/static")

# A portal may give this app to several accounts: each has its own folder (people.py).
nexus_chat_bp.per_account = True

from . import routes  # noqa: E402,F401
