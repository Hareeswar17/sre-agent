import asyncio
import json
import time
from datetime import UTC, datetime

import aio_pika
import pytest
from fastapi.testclient import TestClient
from services.integration_support import (
    current_revision,
    docker_dependencies,
    upgrade_to_head,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import (
    PAYMENT_FAILED_ROUTING_KEY,
    Order,
    OrderItem,
    OutboxEvent,
    Settings,
    create_app,
    declare_event_topology,
)


@pytest.mark.integration
def test_fresh_postgres_migrates_to_head() -> None:
    with docker_dependencies() as endpoints:
        expected_head = upgrade_to_head("orders", endpoints.database_url)
        assert current_revision(endpoints.database_url) == expected_head


async def _seed_order(database_url: str, order_id: str) -> None:
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db:
            db.add(
                Order(
                    id=order_id,
                    status="pending",
                    created_at=datetime.now(UTC),
                    items=[OrderItem(sku="widget", quantity=1)],
                )
            )
            await db.commit()
    finally:
        await engine.dispose()


async def _publish_payment_failed(rabbitmq_url: str, order_id: str) -> None:
    connection = await aio_pika.connect(rabbitmq_url)
    try:
        channel = await connection.channel(publisher_confirms=True)
        exchange, _, _, _, _ = await declare_event_topology(channel)
        message = aio_pika.Message(
            json.dumps(
                {
                    "event_id": "00000000-0000-0000-0000-000000000101",
                    "order_id": order_id,
                    "status": "failed",
                    "request_id": "orders-integration",
                }
            ).encode(),
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )
        await exchange.publish(message, routing_key=PAYMENT_FAILED_ROUTING_KEY)
    finally:
        await connection.close()


async def _read_order_and_release(
    database_url: str,
    order_id: str,
) -> tuple[str | None, str | None]:
    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db:
            order = await db.get(Order, order_id)
            release_events = await db.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.routing_key == "inventory.release",
                )
            )
            release_payload = next(
                (
                    event.payload
                    for event in release_events
                    if json.loads(event.payload).get("order_id") == order_id
                ),
                None,
            )
            return order.status if order is not None else None, release_payload
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_payment_failed_delivery_creates_release_outbox_row() -> None:
    with docker_dependencies(include_rabbitmq=True) as endpoints:
        assert endpoints.rabbitmq_url is not None
        expected_head = upgrade_to_head("orders", endpoints.database_url)
        assert current_revision(endpoints.database_url) == expected_head
        order_id = "00000000-0000-0000-0000-000000000102"
        asyncio.run(_seed_order(endpoints.database_url, order_id))

        settings = Settings(
            database_url=endpoints.database_url,
            rabbitmq_url=endpoints.rabbitmq_url,
            inventory_url="http://127.0.0.1:1",
        )
        with TestClient(create_app(settings)) as client:
            assert client.get("/readyz").status_code == 200
            asyncio.run(_publish_payment_failed(endpoints.rabbitmq_url, order_id))

            deadline = time.monotonic() + 20.0
            order_status: str | None = None
            release_payload: str | None = None
            while time.monotonic() < deadline:
                order_status, release_payload = asyncio.run(
                    _read_order_and_release(endpoints.database_url, order_id)
                )
                # Separate READ COMMITTED queries can straddle the consumer commit.
                if order_status == "payment_failed" and release_payload is not None:
                    break
                time.sleep(0.1)

        assert order_status == "payment_failed"
        assert release_payload is not None, "payment.failed did not create inventory.release"
        payload = json.loads(release_payload)
        assert payload["order_id"] == order_id
        assert payload["items"] == [{"sku": "widget", "quantity": 1}]
