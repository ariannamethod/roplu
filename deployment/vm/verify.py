"""Check the real guest controller, history and exact artifact across cold boots."""

import json
import sys
from http.client import HTTPConnection
from pathlib import Path
from roplu import __version__
from roplu.evidence import artifacts, records
from roplu.api import views
from roplu.state.db import Database
from roplu.api.server import make_server
from hashlib import sha256

db = Database(Path("/state/history"))
expected = sys.argv[1]
state = views.overview(db)
assert __version__ == expected == state["version"]
assert state["counts"]["active"] == 0 and state["drain"] is True
assert state["counts"]["attempts"] == 1 and state["capacity"]["free"] == 1
saved = json.loads(Path("/state/result.json").read_bytes())
(row,) = state["attempts"]
assert saved["id"] == row["id"] and row["phase"] == "RELEASED"
assert row["outcome"] == "SUCCEEDED" and row["cleanup"]["absent"] is True
assert row["daemon_id"] == Path("/run/engine-id").read_text().strip()
digest = "sha256:" + sha256(artifacts.read_bytes(db, saved["id"])).hexdigest()
assert digest == row["artifact_digest"] == saved["artifact_digest"]
assert records.verify_record(records.attempt_record(db, row["id"]))
with make_server(db, port=0) as server:
    server.timeout = 15
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=15)
    conn.request("GET", "/healthz")
    server.handle_request()
    response = conn.getresponse()
    assert response.status == 200 and json.load(response) == {
        "status": "ok",
        "version": expected,
    }
    conn.close()
print("Verified", expected, "health=200 active=0 attempts=1 free=1", row["id"], digest)
