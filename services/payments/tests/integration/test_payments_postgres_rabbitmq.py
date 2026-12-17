import asyncio
import json
import time

import aio_pika
import pytest
from fastapi.testclient import TestClient
from services.integration_support import (
    current_revision,
    docker_dependencies,
    upgrade_to_head,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import (
    ORDER_CREATED_ROUTING_KEY,
    OutboxEvent,
    Payment,
    Settings,
    create_app,
    declare_event_topology,
)


@pytest.mark.integration
def test_fresh_postgres_migrates_to_head() -> None:
    with docker_dependencies() as endpoints:
        expected_head = upgrade_to_head("payments", endpoints.database_url)
        assert current_revision(endpoints.database_url) == expected_head


async def _publish_duplicate_order_event(rabbitmq_url: str, order_id: str) -> None:
    connection = await aio_pika.connect(rabbitmq_url)
    try:
        channel = await connection.channel(publisher_confirms=True)
        exchange, _, _, _, _ = await declare_event_topology(channel)
        body = json.dumps(
            {
                "event_id": "00000000-0000-0000-0000-000000000201",
                "order_id": order_id,
                "items": [{"sku": "widget", "quantity": 1}],
                "created_at": "2026-01-01T00:00:00+00:00",
                "request_id": "payments-integration",
            }
        ).encode()
        for _ in range(2):
            message = aio_pika.Message(
                body,
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            )
            await exchange.publish(message, routing_key=ORDER_CREATED_ROUTING_KEY)
    finally:
        await connection.close()


async def _payment_and_outbox_counts(database_url: str, order_id: str) -> tuple[int, int]:
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db:
            payments = await db.scalar(
                select(func.count()).select_from(Payment).where(Payment.order_id == order_id)
            )
            outbox_events = await db.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(OutboxEvent.payload.contains(order_id))
            )
            return int(payments or 0), int(outbox_events or 0)
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_duplicate_order_created_deliveries_create_one_payment() -> None:
    with docker_dependencies(include_redis=True, include_rabbitmq=True) as endpoints:
        assert endpoints.redis_url is not None
        assert endpoints.rabbitmq_url is not None
        expected_head = upgrade_to_head("payments", endpoints.database_url)
        settings = Settings(
            database_url=endpoints.database_url,
            redis_url=endpoints.redis_url,
            rabbitmq_url=endpoints.rabbitmq_url,
            payment_latency_ms=0,
            payment_failure_rate=0,
        )
        order_id = "integration-order-duplicate"
        with TestClient(create_app(settings)) as client:
            assert client.get("/readyz").status_code == 200
            assert current_revision(endpoints.database_url) == expected_head
            asyncio.run(_publish_duplicate_order_event(endpoints.rabbitmq_url, order_id))

            deadline = time.monotonic() + 20.0
            payment_response = None
            while time.monotonic() < deadline:
                payment_response = client.get(f"/payments/{order_id}")
                if payment_response.status_code == 200:
                    break
                time.sleep(0.1)

            assert payment_response is not None and payment_response.status_code == 200, (
                "duplicate order.created deliveries did not produce a payment; "
                f"last response: {payment_response}"
            )
            assert payment_response.json()["status"] == "completed"

        payment_count, outbox_count = asyncio.run(
            _payment_and_outbox_counts(endpoints.database_url, order_id)
        )
        assert payment_count == 1
        assert outbox_count == 1
