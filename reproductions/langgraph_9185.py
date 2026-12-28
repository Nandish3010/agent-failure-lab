"""Run the #9185 experiment over loopback HTTP using the reporter's package pins."""

import json
import time
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from threading import Thread
from typing import Annotated

import httpx
from langchain.chat_models import init_chat_model
from langchain.tools import tool
from langchain_core.tools import InjectedToolArg

from agent_failure_lab.examples.payment_resume import Ledger, replay


@contextmanager
def endpoint(respond):
    """Expose a test double on an OS-assigned local port for one experiment."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data = json.dumps(respond(payload, self.headers)).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # The first client has already timed out.
                pass

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def chat(body, headers):
    """Return one payment instruction, then acknowledge the tool message."""
    answer = body["messages"][-1]["role"] == "tool"
    message = {"role": "assistant", "content": "Paid." if answer else None}
    if not answer:
        message["tool_calls"] = [
            {
                "type": "function",
                "id": "call_1",
                "function": {
                    "name": "pay_invoice",
                    "arguments": json.dumps({"invoice": "INV-1", "amount": "100.00"}),
                },
            }
        ]
    return {
        "id": "local-completion",
        "object": "chat.completion",
        "created": 0,
        "model": body["model"],
        "choices": [
            {"index": 0, "message": message, "finish_reason": "stop" if answer else "tool_calls"}
        ],
    }


def experiment(mode):
    ledger = Ledger()
    calls = []

    def provider(body, headers):
        key = headers.get("Idempotency-Key")
        receipt = ledger.charge(body["invoice"], body["amount"], key)
        calls.append((key, receipt))
        if len(calls) == 1:
            time.sleep(5)
        return {"status": "PAID", "payment": receipt}

    with endpoint(provider) as port, endpoint(chat) as api, httpx.Client(trust_env=False) as client:

        @tool
        def pay_invoice(
            invoice: str, amount: str, key: Annotated[str | None, InjectedToolArg]
        ) -> int:
            """Pay an invoice using the local mock provider."""
            connection = HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                connection.request(
                    "POST",
                    "/pay",
                    json.dumps({"invoice": invoice, "amount": amount}),
                    {"Idempotency-Key": key} if key else {},
                )
                return json.loads(connection.getresponse().read())["payment"]
            finally:
                connection.close()

        def send(invoice: str, amount: str, key: str | None) -> int:
            return pay_invoice.invoke({"invoice": invoice, "amount": amount, "key": key})

        model = init_chat_model(
            "openai:gpt-4o-mini",
            base_url=f"http://127.0.0.1:{api}/v1",
            api_key="local-test-only",
            http_client=client,
            max_retries=0,
            timeout=5,
        ).bind_tools([pay_invoice])
        result = replay(mode, ledger, send, model.invoke)
    print(f"{mode} | HTTP requests and receipts: {calls}")
    print(*result.events, sep="\n")
    expected = 1 if mode == "safe" else 2
    assert len(calls) == 2
    assert calls[0][0] == calls[1][0]
    assert bool(calls[0][0]) == (mode == "safe")
    assert "Final response | Paid." in result.events
    assert result.observed == {
        "requests": 1,
        "tool_messages": 1,
        "receipt": expected,
        "payments": expected,
    }, result
    assert result.passed == (mode == "safe")
    return result


if __name__ == "__main__":
    print("LangGraph", version("langgraph"))
    for mode in ("unsafe", "safe"):
        experiment(mode)
