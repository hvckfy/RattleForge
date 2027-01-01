"""Loopback HTTP/1.1 + TLS events: read real chunk framing with a bounded timeout."""
from contextlib import ExitStack
from http.client import HTTPConnection
import json


def open_stream(stack, connection, cookie, path, last=None, status=200):
    stack.callback(connection.close)
    headers = {"Accept": "text/event-stream"}
    if cookie:
        headers["Cookie"] = cookie
    if last:
        headers["Last-Event-ID"] = last
    connection.request("GET", path, headers=headers)
    response = connection.getresponse()
    stack.callback(response.close)
    assert response.status == status, (path, response.status)
    if status == 200:
        assert response.getheader("Content-Type") == "text/event-stream"
        assert response.getheader("X-Accel-Buffering") == "no"
        assert "no-store" in response.getheader("Cache-Control", "")
    return response


def event(response):
    fields = {}
    for _ in range(8):
        line = response.readline(16385)
        assert line and len(line) <= 16384, "Missing or oversized event"
        if line == b"\n":
            if fields.get("data") != "ping":
                return fields
            fields = {}
        else:
            name, value = line[:-1].decode("utf-8").split(": ", 1)
            fields[name] = value
    raise AssertionError("Incomplete event")


def notifications(connect, cookie, normal_request):
    with ExitStack() as stack:
        path = "/notifications/events?offset=0"
        open_stream(stack, connect(), "", path, status=403)
        open_stream(stack, connect(), cookie, path, "broken", 400)
        for _ in range(3):
            # Force an invalidation without sending any user content over SSE.
            response = open_stream(stack, connect(), cookie, path, "inbox.9223372036854775807")
            data = event(response)
            assert data["id"].startswith("inbox.") and data["data"] == "refresh"
        normal_request()


def run_logs(address, cookie, runs, post, token, lease, chunk):
    path = runs + "/1/events?attempt=1"

    def client():
        return HTTPConnection(*address, timeout=8)

    with ExitStack() as stack:
        open_stream(stack, client(), cookie, path, "2.1.0", 400)
        open_stream(stack, client(), cookie, path, "1.2.0", 400)
        streams = [open_stream(stack, client(), cookie, path) for _ in range(4)]
        post("heartbeat" + lease, 204, token)
        post("log" + lease + "&offset=0", 204, token, chunk)
        first = event(streams[0])
        assert first["id"] == f"1.1.{len(chunk)}"
        assert json.loads(first["data"]).encode() == chunk
        streams[0].close()
        open_stream(stack, client(), cookie, path, "1.1.1", 400)
        # Reconnect at an exact UTF-8 byte boundary. Other subscribers don't
        # consume their copies while a normal heartbeat and finish are in flight.
        resumed = open_stream(stack, client(), cookie, path, first["id"])
        post("heartbeat" + lease, 204, token)
        post("log" + lease + f"&offset={len(chunk)}", 204, token, b"Done")
        post("finish" + lease + "&success=1", 204, token)
        second = event(resumed)
        assert second["id"] == f"1.1.{len(chunk) + 4}" and json.loads(second["data"]) == "Done"
        assert event(resumed) == {"data": "done"}
        assert resumed.read() == b""
