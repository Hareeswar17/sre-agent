import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app.main import Settings, create_app


@pytest.mark.integration
def test_gateway_proxies_order_to_a_real_http_server() -> None:
    class OrdersHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            content_length = int(self.headers["Content-Length"])
            items = json.loads(self.rfile.read(content_length))
            response_body = json.dumps(
                {
                    "id": "integration-order",
                    "items": items["items"],
                    "request_id": self.headers.get("X-Request-ID"),
                }
            ).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def log_message(self, format: str, *args: object) -> None:
            return

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), OrdersHandler)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    try:
        settings = Settings(orders_url=f"http://127.0.0.1:{upstream.server_port}")
        with TestClient(create_app(settings)) as client:
            response = client.post(
                "/orders",
                json={"items": [{"sku": "widget", "quantity": 1}]},
                headers={"X-Request-ID": "gateway-integration"},
            )
    finally:
        upstream.shutdown()
        upstream.server_close()
        thread.join(timeout=5)

    assert response.status_code == 201
    assert response.json() == {
        "id": "integration-order",
        "items": [{"sku": "widget", "quantity": 1}],
        "request_id": "gateway-integration",
    }
