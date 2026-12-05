"""
Meshnet — free, self-hosted, Tailscale-type mesh control plane.

WireGuard-based mesh VPN, like Tailscale, but yours.
- FastAPI + SQLite, no paid services.
- Nodes register with a pre-shared enrolment key, get a 10.100.0.x IP,
  and fetch the full peer list to build their wg0.conf.
- This is the CONTROL PLANE only. WireGuard itself runs on each node
  (wg-quick up wg0). v1 is direct WireGuard only — no DERP relay /
  NAT traversal yet (see README.md).

Run:
    MESHNET_ENROL_KEY=your-secret uvicorn server.main:app --host 0.0.0.0 --port 8000
Or: docker compose up
"""
import base64
import os
import sqlite3
import sys
import time
from pathlib import Path


def _is_frozen() -> bool:
    """True when running from a PyInstaller one-file exe."""
    return getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")


def _resource_path(relative: str) -> Path:
    """Path to a bundled resource - works from source and from a frozen exe.

    PyInstaller one-file extracts bundled data (--add-data) to sys._MEIPASS
    at runtime; from source the same files live next to this file.
    """
    if _is_frozen():
        return Path(sys._MEIPASS) / relative
    return Path(__file__).resolve().parent / relative


def _safe_chmod(path: Path, mode: int) -> None:
    """chmod where supported; a no-op on platforms that reject it
    (e.g. Windows, where os.chmod only honours the read-only bit)."""
    try:
        os.chmod(path, mode)
    except (OSError, NotImplementedError):
        pass

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

# From source, data lives in <repo>/data. From a frozen exe, put it next
# to the exe so it survives restarts (sys._MEIPASS is a temp dir).
if _is_frozen():
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("MESHNET_DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "meshnet.db"
SERVER_KEY_PATH = DATA_DIR / "server_private.key"
# Dashboard files: server/static/index.html from source,
# or the bundled "static" dir (--add-data "server/static;static") in an exe.
STATIC_DIR = _resource_path("static")

NETWORK = "10.100.0.0/24"
SERVER_IP = "10.100.0.1"
WG_PORT = int(os.environ.get("MESHNET_WG_PORT", "51820"))
ENROL_KEY = os.environ.get("MESHNET_ENROL_KEY", "")
if not ENROL_KEY:
    print("WARNING: MESHNET_ENROL_KEY is not set. "
          "Registration is open to anyone — set it in production!")

app = FastAPI(title="Meshnet", version="0.1.0")


# ---------- WireGuard keys ----------
def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def gen_keypair() -> tuple[str, str]:
    """Valid X25519 WireGuard keypair (same format as `wg genkey`)."""
    priv = x25519.X25519PrivateKey.generate()
    priv_raw = priv.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption())
    pub_raw = priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return _b64(priv_raw), _b64(pub_raw)


def get_server_keys() -> tuple[str, str]:
    if SERVER_KEY_PATH.exists():
        priv = SERVER_KEY_PATH.read_text().strip()
        priv_raw = base64.b64decode(priv)
        pub_raw = x25519.X25519PrivateKey.from_private_bytes(priv_raw) \
            .public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return priv, _b64(pub_raw)
    priv, pub = gen_keypair()
    SERVER_KEY_PATH.write_text(priv)
    _safe_chmod(SERVER_KEY_PATH, 0o600)
    return priv, pub


SERVER_PRIVATE_KEY, SERVER_PUBLIC_KEY = get_server_keys()


# ---------- DB ----------
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS nodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hostname TEXT NOT NULL,
                public_key TEXT UNIQUE NOT NULL,
                ip TEXT UNIQUE NOT NULL,
                endpoint TEXT,
                last_seen INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)


init_db()


def next_ip() -> str:
    with db() as conn:
        rows = conn.execute("SELECT ip FROM nodes").fetchall()
    used = {r["ip"] for r in rows}
    for n in range(2, 255):
        ip = f"10.100.0.{n}"
        if ip not in used:
            return ip
    raise HTTPException(409, "No free IPs left in 10.100.0.0/24")


def check_enrol_key(key: str | None):
    if ENROL_KEY and key != ENROL_KEY:
        raise HTTPException(401, "Invalid enrolment key")


# ---------- Models ----------
class RegisterRequest(BaseModel):
    hostname: str
    public_key: str
    endpoint: str | None = None  # e.g. "203.0.113.10:51820" (public IP:port)


ONLINE_WINDOW_S = 300  # last_seen within 5 minutes counts as online


def node_status(last_seen: int) -> str:
    return "online" if int(time.time()) - int(last_seen) <= ONLINE_WINDOW_S else "offline"


def node_out(row: dict) -> "NodeOut":
    return NodeOut(hostname=row["hostname"], public_key=row["public_key"],
                   ip=row["ip"], endpoint=row["endpoint"],
                   last_seen=row["last_seen"],
                   status=node_status(row["last_seen"]))


class NodeOut(BaseModel):
    hostname: str
    public_key: str
    ip: str
    endpoint: str | None
    last_seen: int
    status: str = "offline"


# ---------- Endpoints ----------
@app.get("/api/health")
def health():
    return {"status": "ok", "network": NETWORK, "server_ip": SERVER_IP,
            "server_public_key": SERVER_PUBLIC_KEY, "wg_port": WG_PORT}


@app.post("/api/register", response_model=NodeOut)
def register(req: RegisterRequest, x_enrol_key: str | None = Header(None)):
    check_enrol_key(x_enrol_key)
    now = int(time.time())
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM nodes WHERE public_key = ?", (req.public_key,)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE nodes SET hostname=?, endpoint=?, last_seen=? "
                "WHERE public_key=?",
                (req.hostname, req.endpoint, now, req.public_key))
            return node_out(dict(row) | {"hostname": req.hostname,
                                         "endpoint": req.endpoint,
                                         "last_seen": now})
        ip = next_ip()
        conn.execute(
            "INSERT INTO nodes (hostname, public_key, ip, endpoint, "
            "last_seen, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (req.hostname, req.public_key, ip, req.endpoint, now, now))
        return node_out({"hostname": req.hostname, "public_key": req.public_key,
                         "ip": ip, "endpoint": req.endpoint, "last_seen": now})


@app.get("/api/nodes", response_model=list[NodeOut])
def list_nodes():
    with db() as conn:
        rows = conn.execute("SELECT * FROM nodes ORDER BY ip").fetchall()
    return [node_out(dict(r)) for r in rows]


@app.get("/api/stats")
def stats():
    """Dashboard summary — derivable from /api/health + /api/nodes, but
    handy as one call. Backwards-compatible addition, no existing
    endpoint changed."""
    nodes = list_nodes()
    online = sum(1 for n in nodes if n.status == "online")
    return {"total": len(nodes), "online": online,
            "offline": len(nodes) - online, "network": NETWORK,
            "server_ip": SERVER_IP, "wg_port": WG_PORT}


class HeartbeatRequest(BaseModel):
    public_key: str


@app.post("/api/heartbeat")
def heartbeat(req: HeartbeatRequest):
    """Mark a node as seen now (lets the dashboard show it online).
    No enrol key needed — a public key alone cannot enrol a node."""
    with db() as conn:
        cur = conn.execute("UPDATE nodes SET last_seen=? WHERE public_key=?",
                           (int(time.time()), req.public_key))
        if cur.rowcount == 0:
            raise HTTPException(404, "Node not registered")
    return {"ok": True}


@app.get("/api/peers")
def get_peers_by_query(public_key: str):
    """Peer config via query param — public keys contain / + =, so a
    path segment is unreliable. Use this from the client."""
    return _peers_for(public_key)


@app.get("/api/nodes/{public_key}/peers")
def get_peers(public_key: str):
    return _peers_for(public_key)


def _peers_for(public_key: str):
    """Full WireGuard peer config for one node (itself excluded).

    Returns the server as a peer plus every other registered node.
    The client turns this into wg0.conf.
    """
    with db() as conn:
        me = conn.execute(
            "SELECT * FROM nodes WHERE public_key = ?", (public_key,)
        ).fetchone()
        if not me:
            raise HTTPException(404, "Node not registered")
        conn.execute("UPDATE nodes SET last_seen=? WHERE public_key=?",
                     (int(time.time()), public_key))
        rows = conn.execute(
            "SELECT * FROM nodes WHERE public_key != ?", (public_key,)
        ).fetchall()
    peers = [{
        "public_key": SERVER_PUBLIC_KEY,
        "endpoint": None,  # server endpoint is set by the client env / DNS
        "allowed_ips": [SERVER_IP + "/32"],
        "persistent_keepalive": 25,
    }]
    for r in rows:
        peers.append({
            "public_key": r["public_key"],
            "endpoint": r["endpoint"],
            "allowed_ips": [r["ip"] + "/32"],
            "persistent_keepalive": 25,
        })
    return {"node": node_out(dict(me)), "network": NETWORK,
            "server_public_key": SERVER_PUBLIC_KEY,
            "server_ip": SERVER_IP, "wg_port": WG_PORT, "peers": peers}


@app.delete("/api/nodes")
def remove_node_by_query(public_key: str,
                         x_enrol_key: str | None = Header(None)):
    """Delete via query param — public keys contain / + =, so a path
    segment is unreliable for real keys. Same auth/behaviour as the
    path version below, which is kept for backwards compatibility."""
    check_enrol_key(x_enrol_key)
    with db() as conn:
        cur = conn.execute("DELETE FROM nodes WHERE public_key = ?",
                           (public_key,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Node not found")
    return {"removed": public_key}


@app.delete("/api/nodes/{public_key}")
def remove_node(public_key: str, x_enrol_key: str | None = Header(None)):
    check_enrol_key(x_enrol_key)
    with db() as conn:
        cur = conn.execute("DELETE FROM nodes WHERE public_key = ?",
                           (public_key,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Node not found")
    return {"removed": public_key}


@app.get("/")
def dashboard():
    return FileResponse(STATIC_DIR / "index.html")


if __name__ == "__main__":
    # Entry point for the PyInstaller exe: `meshnet-server.exe` just runs
    # the server, no uvicorn command needed.
    #
    # Windows / PyInstaller notes (this is what broke the first GitHub
    # Actions build, run 47571083701):
    # - uvicorn loads its HTTP / WebSocket / lifespan backends with
    #   import_from_string() at Config.load() time, so PyInstaller's
    #   static analysis never sees them. The workflow therefore has to
    #   --collect-all uvicorn (and fastapi/starlette/anyio/httptools/
    #   websockets); without that the frozen exe dies instantly with
    #   ModuleNotFoundError: No module named 'uvicorn.lifespan.on'
    #   (or httptools_impl / websockets_impl) and never answers /api/health.
    # - Pin the backends explicitly (loop="asyncio", http="h11",
    #   ws="websockets-sansio") instead of "auto": h11 is pure Python,
    #   so the exe does not depend on the httptools C extension or on
    #   uvloop (unavailable on Windows) at startup, and
    #   websockets-sansio is the non-deprecated replacement for the
    #   old "websockets" backend in uvicorn 0.55+.
    # - multiprocessing.freeze_support() is required for a PyInstaller
    #   one-file exe on Windows whenever anything spawns a child
    #   process; harmless on other platforms.
    import multiprocessing
    import traceback

    import uvicorn

    multiprocessing.freeze_support()
    _host = os.environ.get("MESHNET_HOST", "0.0.0.0")
    _port = int(os.environ.get("MESHNET_PORT", "8000"))
    print(f"Meshnet server starting on {_host}:{_port} "
          f"(data dir: {DATA_DIR})", flush=True)
    try:
        uvicorn.run(app, host=_host, port=_port, loop="asyncio",
                    http="h11", ws="websockets-sansio", lifespan="on",
                    log_level="info")
    except Exception:
        # Print the real error instead of exiting silently — in the
        # frozen exe there is no other way to see why startup failed.
        traceback.print_exc()
        sys.exit(1)
