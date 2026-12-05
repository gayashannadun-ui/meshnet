"""End-to-end test: register two fake nodes, check peer config, remove one.

Run from the project root:
    .venv/bin/python tests/test_api.py
No WireGuard, no network, no server process needed — uses TestClient.
"""
import os
import sys
import tempfile

# Isolated DB + enrol key for the test run
tmp = tempfile.mkdtemp()
os.environ["MESHNET_DATA_DIR"] = tmp
os.environ["MESHNET_ENROL_KEY"] = "test-enrol-key"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient  # noqa: E402

from server.main import app  # noqa: E402

# Two valid-format (base64, 32-byte) fake WireGuard public keys
KEY_A = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
KEY_B = "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE="

client = TestClient(app)
H = {"X-Enrol-Key": "test-enrol-key"}


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    assert cond, msg


r = client.get("/api/health")
check(r.status_code == 200 and r.json()["status"] == "ok", "health endpoint")

r = client.post("/api/register", headers=H,
                json={"hostname": "laptop", "public_key": KEY_A,
                      "endpoint": "203.0.113.10:51820"})
check(r.status_code == 200 and r.json()["ip"] == "10.100.0.2",
      f"node A registered as 10.100.0.2 (got {r.json()})")

r = client.post("/api/register", headers=H,
                json={"hostname": "phone", "public_key": KEY_B})
check(r.status_code == 200 and r.json()["ip"] == "10.100.0.3",
      "node B registered as 10.100.0.3")

r = client.post("/api/register", headers={},
                json={"hostname": "intruder", "public_key": "Ag=="})
check(r.status_code == 401, "register without enrol key is rejected (401)")

r = client.get("/api/nodes")
check(len(r.json()) == 2, "list returns 2 nodes")

r = client.get(f"/api/nodes/{KEY_A}/peers")
peers = r.json()["peers"]
keys = [p["public_key"] for p in peers]
check(KEY_B in keys and KEY_A not in keys,
      "peer config for A includes B + server, excludes A itself")
check(any(p["allowed_ips"] == ["10.100.0.1/32"] for p in peers),
      "peer config includes the server (10.100.0.1/32)")
check(any(p["allowed_ips"] == ["10.100.0.3/32"] for p in peers),
      "peer config includes B at 10.100.0.3/32")

# Client config generation (no wg binary needed)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "client"))
from meshnet_client import build_conf  # noqa: E402
conf = build_conf({"ip": "10.100.0.2"}, r.json(), "PRIVATEKEY==", None)
check("[Interface]" in conf and "Address = 10.100.0.2/24" in conf
      and "[Peer]" in conf and KEY_B in conf,
      "client build_conf() produces a valid-looking wg0.conf")

r = client.delete(f"/api/nodes/{KEY_B}", headers=H)
check(r.status_code == 200, "remove node B")
r = client.get("/api/nodes")
check(len(r.json()) == 1, "list returns 1 node after removal")

print("\nAll tests passed.")
