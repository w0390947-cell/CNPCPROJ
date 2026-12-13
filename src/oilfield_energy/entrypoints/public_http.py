"""Apply the public record convention to JSON replies, including errors and live frames."""

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from oilfield_energy.modules.reporting.api import public_json, public_text


class PublicRecordMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        start = None
        chunks: list[bytes] = []

        async def publish(message: Message) -> None:
            nonlocal start
            if scope.get("local_research_case"):
                await send(message)
                return
            kind = message["type"]
            if kind == "websocket.send" and message.get("text"):
                body = public_json(message["text"].encode())
                await send({**message, "text": body.decode()})
                return
            if kind == "websocket.close" and message.get("reason"):
                message = {**message, "reason": public_text(message["reason"])}
            if kind == "http.response.start" and "json" in Headers(
                raw=message["headers"]
            ).get("content-type", ""):
                start = message
                return
            if kind == "http.response.body" and start is not None:
                chunks.append(message.get("body", b""))
                if message.get("more_body"):
                    return
                try:
                    body = await run_in_threadpool(public_json, b"".join(chunks))
                except (ValueError, RecursionError):
                    start["status"] = 409
                    body = b'{"detail":"Cannot publish this record with verifiable coded identities"}'
                headers = MutableHeaders(scope=start)
                headers["content-length"] = str(len(body))
                await send(start)
                await send({"type": "http.response.body", "body": body})
                return
            await send(message)

        await self.app(scope, receive, publish)
