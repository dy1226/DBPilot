from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

from app.config.settings import Settings
from app.main import create_app


def test_dbpilot_is_the_only_default(tmp_path, monkeypatch):
    monkeypatch.delenv("DOMAIN", raising=False)
    path = tmp_path / "pilot.db"
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{path.as_posix()}",
        dbpilot_index_dir=str(tmp_path / "index"),
    )
    with TestClient(create_app(settings)) as client:
        assert "DBPilot" in client.get("/").text
        assert client.get("/api/v1/ready").json()["ready"]
        assert client.get("/api/v1/capabilities").json()["index_version"]
        assert client.get("/api/v1/admin/skills").status_code == 404
        assert (
            client.post(
                "/api/v1/chat", json={"message": "MySQL", "confirm_action_id": "bad"}
            ).status_code
            == 422
        )
        assert "dbpilot_requests_total" in client.get("/metrics").text
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    assert set(inspect(engine).get_table_names()) == {
        "sessions",
        "messages",
        "diagnosis_runs",
        "observations",
    }
    engine.dispose()
