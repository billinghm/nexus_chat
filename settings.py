"""Settings, from the environment or this folder's .env (read afresh for every
answer, so adding a search key needs no restart).

    OLLAMA_URL        where the models are; default http://127.0.0.1:11434
    CHAT_MODEL        the model a new chat starts with
    CHAT_VISION_MODEL the model that looks at photos for one that can't see
    CHAT_NUM_GPU      layers to put on the graphics card; default 99, all of them
    CHAT_CARD_GB      the card's memory; a bigger model is left to Ollama; default 6
    TAVILY_API_KEY    web search by Tavily
    OLLAMA_API_KEY    web search by Ollama's own service
"""
from __future__ import annotations

import os

from dotenv import dotenv_values

ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
DEFAULT_MODEL = "qwen2.5:7b-instruct"


def get(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None and os.path.isfile(ENV_FILE):
        value = dotenv_values(ENV_FILE).get(name)
    return (value or "").strip() or default


def ollama_url() -> str:
    return get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
