"""Invoked as a child of the isolated Swift fixture. No server, desktop access or model."""

import base64
import json
import socket
import sys
import time
from uuid import uuid4

lease = uuid4().hex
port = socket.socket(fileno=0)
port.settimeout(75)
reader = port.makefile("rb")
started = time.monotonic()


def call(op, **data):
    print(round(time.monotonic() - started, 3), op, "sent", flush=True)
    port.sendall((json.dumps({"seq": 1, "lease": lease, "op": op, **data}) + "\n").encode())
    response = reader.readline()
    print(round(time.monotonic() - started, 3), op, "received", len(response), flush=True)
    packet = json.loads(response)
    if "result" not in packet:
        print(packet.get("error", "revoked"), flush=True)
        sys.exit(1)
    return packet["result"]


time.sleep(0.3)
call("pick", member="QA", mode="auto", seconds=60)
begin = time.monotonic()
call("begin")
shot = call("view")
assert len(base64.b64decode(shot["image"])) > 2000
field = next(c for c in shot["controls"] if c["kind"] == "fill")
assert call("act", ref=field["ref"], kind="fill", value="QA", approved=False)["ack"]
new = call("view")
assert new["image"] != shot["image"]
print("PASS isolated socket and real fixture pixels.", flush=True)
# No server-side timer is running here. Let the Mac parent terminate the
# one-minute grant independently, then send another request with the old id.
event = json.loads(reader.readline())
elapsed = time.monotonic() - begin
assert event == {"event": "stop", "lease": lease} and 59.8 <= elapsed < 70
port.sendall((json.dumps({"seq": 2, "lease": lease, "op": "view"}) + "\n").encode())
response = json.loads(reader.readline())
assert "error" in response and "result" not in response
print(
    "PASS automatic macOS revocation after",
    round(elapsed, 2),
    "seconds. No further view.",
    flush=True,
)
