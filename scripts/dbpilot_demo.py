"""Run four synthetic DBPilot requests against an isolated local API."""

from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.main import create_app


def main() -> None:
    settings = Settings(
        domain="dbpilot", database_url="sqlite+aiosqlite:///:memory:", log_level="WARNING"
    )
    with TestClient(create_app(settings)) as client:
        for key in "ABCD":
            question = (
                "Redis 缓存命中率下降，为什么？"
                if key == "D"
                else "订单服务拿数据库连接超时，帮我分析原因"
            )
            response = client.post("/api/v1/chat", json={"message": question, "replay_id": key})
            response.raise_for_status()
            data = response.json()
            print(question)
            print(data["answer"])
            print("依据", [c["title"] for c in data["citations"]])
            print("工具", [o["tool"] for o in data["diagnosis"]["observations"]], "\n")


if __name__ == "__main__":
    main()
