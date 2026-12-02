"""
Fake HTTP server for testing the connector.

Simulates OpenAI-compatible and Anthropic-compatible endpoints with
scripted behavior based on API key.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from typing import Any
from urllib.parse import urlparse, parse_qs


class FakeServer:
    """Threaded fake server with scripted responses per API key."""

    def __init__(self) -> None:
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._requests: list[dict[str, Any]] = []
        self._requests_lock = threading.Lock()
        self._concurrent_count = 0
        self._concurrent_lock = threading.Lock()
        self._max_concurrent_observed = 0

    def start(self) -> str:
        """Start the server on a random port. Returns base URL."""
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.daemon_threads = True  # a slow request must not block the others
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}"

    def stop(self) -> None:
        """Stop the server."""
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass  # Suppress logging

            def do_POST(self) -> None:
                server._handle_request(self)

        return Handler

    def _handle_request(self, handler: BaseHTTPRequestHandler) -> None:
        # Track concurrency
        with self._concurrent_lock:
            self._concurrent_count += 1
            if self._concurrent_count > self._max_concurrent_observed:
                self._max_concurrent_observed = self._concurrent_count

        gezaehlt = True
        try:
            # Read body
            content_length = int(handler.headers.get("Content-Length", 0))
            body = handler.rfile.read(content_length) if content_length > 0 else b""

            # Parse authorization
            auth = handler.headers.get("Authorization", "")
            x_api_key = handler.headers.get("x-api-key", "")
            x_goog_key = handler.headers.get("x-goog-api-key", "")

            key_name = ""
            if auth.startswith("Bearer "):
                key_name = auth[7:]
            elif x_api_key:
                key_name = x_api_key
            elif x_goog_key:
                key_name = x_goog_key

            # Parse model from body
            model = ""
            try:
                data = json.loads(body.decode("utf-8"))
                model = data.get("model", "")
            except Exception:
                pass

            # Record request
            with self._requests_lock:
                self._requests.append({
                    "path": handler.path,
                    "key": key_name,
                    "model": model,
                })

            # Determine response based on key prefix
            status = 200
            response_body = {}
            headers = {"Content-Type": "application/json"}
            retry_after = None

            if key_name.startswith("good-"):
                # Success - echo key in content
                response_body = self._make_success_response(key_name, model, handler.path)
            elif key_name.startswith("limited-"):
                status = 429
                retry_after = 1
                headers["Retry-After"] = "1"
                response_body = {"error": {"message": "Rate limited", "type": "rate_limit_error"}}
            elif key_name.startswith("bad-"):
                status = 401
                response_body = {"error": {"message": "Invalid API key", "type": "auth_error"}}
            elif key_name.startswith("boom-"):
                status = 500
                response_body = {"error": {"message": "Internal server error", "type": "server_error"}}
            elif key_name.startswith("slow-"):
                time.sleep(0.3)
                response_body = self._make_success_response(key_name, model, handler.path)
            else:
                status = 401
                response_body = {"error": {"message": "Unknown key", "type": "auth_error"}}

            # Leave the concurrency count BEFORE the client can see the reply: a client that gets the
            # response may immediately reuse its slot, and counting after the write would overcount.
            with self._concurrent_lock:
                self._concurrent_count -= 1
            gezaehlt = False
            handler.send_response(status)
            for k, v in headers.items():
                handler.send_header(k, v)
            handler.end_headers()
            handler.wfile.write(json.dumps(response_body).encode("utf-8"))

        finally:
            if gezaehlt:
                with self._concurrent_lock:
                    self._concurrent_count -= 1

    def _make_success_response(self, key_name: str, model: str, path: str) -> dict[str, Any]:
        """Create a successful response based on the path."""
        if path.endswith("/v1/messages"):
            # Anthropic format
            return {
                "id": f"msg_{key_name}",
                "type": "message",
                "role": "assistant",
                "model": model or "test-model",
                "content": [{"type": "text", "text": f"Response from {key_name}"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 20},
            }
        else:
            # OpenAI format
            return {
                "id": f"chatcmpl_{key_name}",
                "object": "chat.completion",
                "model": model or "test-model",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": f"Response from {key_name}"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            }

    def get_requests(self) -> list[dict[str, Any]]:
        """Return copy of recorded requests."""
        with self._requests_lock:
            return list(self._requests)

    def get_max_concurrent(self) -> int:
        """Return maximum concurrent requests observed."""
        with self._concurrent_lock:
            return self._max_concurrent_observed

    def reset_stats(self) -> None:
        """Reset recorded requests and concurrency stats."""
        with self._requests_lock:
            self._requests.clear()
        with self._concurrent_lock:
            self._max_concurrent_observed = 0

    @property
    def url(self) -> str:
        """Return base URL of the server."""
        if self._server:
            port = self._server.server_address[1]
            return f"http://127.0.0.1:{port}"
        return ""
