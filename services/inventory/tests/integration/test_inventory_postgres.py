from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from services.integration_support import current_revision, docker_dependencies, upgrade_to_head

from app.main import Settings, create_app


@pytest.mark.integration
def test_fresh_postgres_migrates_to_head() -> None:
    with docker_dependencies() as endpoints:
        expected_head = upgrade_to_head("inventory", endpoints.database_url)
        assert current_revision(endpoints.database_url) == expected_head


@pytest.mark.integration
def test_parallel_reservations_do_not_oversell_postgres_stock() -> None:
    with docker_dependencies(include_redis=True) as endpoints:
        assert endpoints.redis_url is not None
        settings = Settings(
            database_url=endpoints.database_url,
            redis_url=endpoints.redis_url,
        )
        with TestClient(create_app(settings)) as client:
            seeded = client.post("/stock/widget", json={"quantity": 10})
            assert seeded.status_code == 200

            def reserve(index: int) -> int:
                response = client.post(
                    "/reserve",
                    json={
                        "order_id": f"postgres-parallel-order-{index}",
                        "items": [{"sku": "widget", "quantity": 1}],
                    },
                )
                return response.status_code

            with ThreadPoolExecutor(max_workers=10) as executor:
                statuses = list(executor.map(reserve, range(30)))

            assert statuses.count(200) == 10
            assert statuses.count(409) == 20
            assert client.get("/stock/widget").json() == {"sku": "widget", "quantity": 0}
