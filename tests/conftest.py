"""pytest bootstrap: never call real LLM/DB from developer .env."""

import os

os.environ["APP_ENV"] = "testing"
os.environ["DBPILOT_MEMORY"] = "true"
os.environ["DBPILOT_AGENT"] = "false"
os.environ["DBPILOT_LLM"] = "false"
os.environ["DBPILOT_LLM_LIVE"] = "false"
os.environ["DBPILOT_LIVE"] = "false"
os.environ["DOMAIN"] = "dbpilot"
os.environ["DBPILOT_BACKEND"] = "offline"
os.environ["DBPILOT_QDRANT_URL"] = ""
os.environ["DEEPSEEK_API_KEY"] = ""
os.environ["CROSS_ENCODER_FORCE"] = "false"
os.environ["LOCAL_EMBEDDING_FORCE"] = "false"
os.environ["EMBEDDING_API_KEY"] = ""
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./data/local/test.db"
os.environ["LOG_LEVEL"] = "WARNING"

from pathlib import Path

Path("data/local").mkdir(parents=True, exist_ok=True)
