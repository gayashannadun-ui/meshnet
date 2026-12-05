"""
Meshnet client agent — enrol this machine in the mesh and build wg0.conf.

Usage:
    MESHNET_SERVER=http://your-server:8000 \
    MESHNET_ENROL_KEY=your-secret \
    MESHNET_HOSTNAME=my-laptop \
    python3 client/meshnet_client.py [--up]

What it does:
  1. Generates (or reuses) a WireGuard keypair in ~/.meshnet/
  2. Registers with the control plane -> gets a 10.100.0.x IP
  3. Fetches all peers -> writes wg0.conf
  4. With --up (and WireGuard installed + root): `wg-quick up wg0`

Without --up it only writes the config and prints it — safe to run anywhere.
"""
import argparse
import base64
import os
import platform
import subprocess
import sys
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519

STATE_DIR = Path.home() / ".meshnet"
PRIVATE_KEY_FILE = STATE_DIR / "private.key"
# On Windows there is no /etc/wireguard — keep the config next to the keys
# (and let --up / wg-quick be a no-op there); on Linux/macOS use the
# standard WireGuard location unless MESHNET_CONF_PATH overrides it.
if os.name == "nt":
    CONF_PATH = Path(os.environ.get("MESHNET_CONF_PATH", STATE_DIR / "wg0.conf"))
else:
    CONF_PATH = Path(os.environ.get("MESHNET_CONF_PATH", "/etc/wireguard/wg0.conf"))


def _safe_chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except (OSError, NotImplementedError):
        pass


def gen_keypair():
    priv = x25519.X25519PrivateKey.generate()
    priv_raw = priv.private_bytes(serialization.Encoding.Raw,
                                  serialization.PrivateFormat.Raw,
                                  serialization.NoEncryption())
    pub_raw = priv.public_key().public_bytes(serialization.Encoding.Raw,
                                             serialization.PublicFormat.Raw)
    return (base64.b64encode(priv_raw).decode(),
            base64.b64encode(pub_raw).decode())


def get_or_create_keys():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if PRIVATE_KEY_FILE.exists():
        priv = PRIVATE_KEY_FILE.read_text().strip()
        priv_raw = base64.b64decode(priv)
        pub_raw = x25519.X25519PrivateKey.from_private_bytes(priv_raw) \
            .public_key().public_bytes(serialization.Encoding.Raw,
                                       serialization.PublicFormat.Raw)
        return priv, base64.b64encode(pub_raw).decode()
    priv, pub = gen_keypair()
    PRIVATE_KEY_FILE.write_text(priv)
    _safe_chmod(PRIVATE_KEY_FILE, 0o600)
    return priv, pub


def build_conf(node, peers_data, private_key, server_endpoint):
    lines = ["[Interface]",
             f"PrivateKey = {private_key}",
             f"Address = {node['ip']}/24",
             "ListenPort = 51820", ""]
    # Server peer first
    peers = peers_data["peers"]
    for p in peers:
        endpoint = p["endpoint"]
        if p["public_key"] == peers_data["server_public_key"] and server_endpoint:
            endpoint = server_endpoint
        lines += ["[Peer]",
                  f"PublicKey = {p['public_key']}",
                  f"AllowedIPs = {', '.join(p['allowed_ips'])}"]
        if endpoint:
            lines.append(f"Endpoint = {endpoint}")
        lines.append(f"PersistentKeepalive = {p.get('persistent_keepalive', 25)}")
        lines.append("")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--up", action="store_true",
                    help="also run wg-quick up wg0 (needs wg + root)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print wg0.conf, do not write it")
    args = ap.parse_args()

    server = os.environ.get("MESHNET_SERVER", "http://localhost:8000").rstrip("/")
    enrol = os.environ.get("MESHNET_ENROL_KEY", "")
    hostname = os.environ.get("MESHNET_HOSTNAME") or platform.node() or "meshnet-node"
    endpoint = os.environ.get("MESHNET_ENDPOINT")  # public IP:51820, if known
    server_endpoint = os.environ.get("MESHNET_SERVER_ENDPOINT")

    private_key, public_key = get_or_create_keys()
    print(f"Node {hostname} public key: {public_key}")

    with httpx.Client(timeout=15, trust_env=False) as c:  # ignore proxy env vars
        r = c.post(f"{server}/api/register",
                   headers={"X-Enrol-Key": enrol},
                   json={"hostname": hostname, "public_key": public_key,
                         "endpoint": endpoint})
        r.raise_for_status()
        node = r.json()
        print(f"Registered: {hostname} -> {node['ip']}")
        r = c.get(f"{server}/api/peers",
                  params={"public_key": public_key})
        r.raise_for_status()
        peers_data = r.json()

    conf = build_conf(node, peers_data, private_key, server_endpoint)
    if args.dry_run:
        print(conf)
        return 0
    try:
        CONF_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONF_PATH.write_text(conf)
        _safe_chmod(CONF_PATH, 0o600)
        print(f"Wrote {CONF_PATH} with {len(peers_data['peers'])} peers")
    except PermissionError:
        fallback = STATE_DIR / "wg0.conf"
        fallback.write_text(conf)
        print(f"Cannot write {CONF_PATH} (need root). Wrote {fallback} instead.")
        print("Copy it to /etc/wireguard/wg0.conf and run: sudo wg-quick up wg0")
        return 0
    if args.up:
        subprocess.run(["wg-quick", "up", "wg0"], check=False)
    else:
        print("To bring the tunnel up: sudo wg-quick up wg0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
