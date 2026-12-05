# Meshnet — your own free Tailscale-type mesh network

A WireGuard-based mesh VPN, like Tailscale — but yours, free, and self-hosted.
No account, no paid plan, no vendor control plane. You run the server,
your devices enrol with a pre-shared key, and they get a `10.100.0.x`
mesh IP and a full WireGuard peer list.

> Built for Nadun Gayashan, 2026-12-06. Starter project, v0.1.0.
> **Not affiliated with Tailscale.** Uses the same idea (WireGuard +
> a control plane that hands out peer configs), with its own code.

## How it works

```
  laptop ─┐
          ├─ WireGuard (10.100.0.0/24, UDP 51820) ── each node talks directly to each other
  phone  ─┘
          │
          ▼  HTTPS (control plane only, no traffic goes through it)
   Meshnet server (FastAPI + SQLite)
   - registers nodes, assigns 10.100.0.x IPs
   - hands each node the full peer list -> wg0.conf
   - web dashboard at http://server:8000/
```

Traffic between nodes is direct WireGuard, encrypted end-to-end.
The server only coordinates — it never sees your traffic.

## Quick start

### 1. Run the server

```bash
cp .env.example .env
# edit .env — set a long random MESHNET_ENROL_KEY
docker compose up -d
# or without Docker:
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
MESHNET_ENROL_KEY=your-secret .venv/bin/uvicorn server.main:app --host 0.0.0.0 --port 8000
```

Dashboard: `http://<server-ip>:8000/` · Health: `http://<server-ip>:8000/api/health`

### 2. Enrol a node (laptop / phone / server)

Install WireGuard on the node first (`apt install wireguard`, or the
WireGuard app on phone / Windows / macOS), then:

```bash
pip install httpx cryptography   # client deps
MESHNET_SERVER=http://<server-ip>:8000 \
MESHNET_ENROL_KEY=your-secret \
MESHNET_HOSTNAME=my-laptop \
python3 client/meshnet_client.py --dry-run   # prints wg0.conf first, safe
# then, as root:
sudo MESHNET_SERVER=http://<server-ip>:8000 \
     MESHNET_ENROL_KEY=your-secret \
     python3 client/meshnet_client.py --up   # writes /etc/wireguard/wg0.conf + wg-quick up wg0
```

Re-run the client whenever a node joins/leaves — it refreshes the peer list.
Set `MESHNET_ENDPOINT=<public-ip>:51820` on a node if it is directly
reachable from the internet, so other nodes can reach it.

### 3. Test it

```bash
python3 tests/test_api.py   # 11 checks, no server / WireGuard needed
# then: ping 10.100.0.2 from another enrolled node
```

## Free hosting options (server needs to be always on)

| Option | Cost | Notes |
|---|---|---|
| Oracle Cloud free tier (Ampere VM) | Free | Best free VPS; 1–2 vCPU, public IP included |
| Raspberry Pi / home PC / old laptop | Free (electricity) | Great if it stays on; open port 8000 (and 51820 if you add a server peer) |
| Cheap VPS (Hetzner, DigitalOcean, Linode) | ~$4–6/mo | Simplest reliable option |
| GitHub Pages / Codespaces | **Not suitable** | Pages is static-only; Codespaces sleeps. Code can live on GitHub, the server cannot. |

## API

| Method | Endpoint | Auth | What it does |
|---|---|---|---|
| GET | `/api/health` | — | Status, network, server public key |
| POST | `/api/register` | `X-Enrol-Key` | Register / re-register a node → mesh IP |
| GET | `/api/stats` | — | Dashboard summary: total / online / offline nodes |
| GET | `/api/nodes` | — | List all nodes (each with `status`: online if seen in last 5 min) |
| POST | `/api/heartbeat` | — | Mark a node as seen now (updates its online status) |
| DELETE | `/api/nodes?public_key=…` | `X-Enrol-Key` | Remove a node (query form — public keys contain `/`, so the path form is unreliable for real keys) |
| DELETE | `/api/nodes/{public_key}` | `X-Enrol-Key` | Remove a node (kept for backwards compatibility) |
| GET | `/` | — | Web dashboard — sidebar, stat cards, live nodes table with search/filter/remove, mesh topology, enrol instructions; auto-refreshes every 10 s |

## How this differs from Tailscale

| | Tailscale | Meshnet (this) |
|---|---|---|
| Control plane | Tailscale's cloud | Your server, your data |
| Price | Free tier, then paid | Free, forever (you pay only for a server, if any) |
| NAT traversal | DERP relays + hole-punching | **Not in v1** — direct WireGuard only |
| Auth | Google / GitHub SSO, ACLs | One pre-shared enrolment key |
| Clients | Polished apps everywhere | Python script + `wg-quick` (you bring WireGuard) |
| MagicDNS, ACLs, exit nodes | Built in | Not built yet |

## Security notes

- **Change `MESHNET_ENROL_KEY`** before first use — anyone with it can enrol a node and get a mesh IP. Rotate it if it leaks (old nodes keep working until removed; new enrolments need the new key).
- The enrol key is a bearer secret sent over HTTP — run the server behind HTTPS (reverse proxy / Caddy / nginx) if it is on the public internet.
- Node private keys never leave the node (`~/.meshnet/private.key`, mode 0600). Only public keys are sent to the server.
- `/api/nodes` and `/api/peers` are unauthenticated in v1 — they reveal hostnames, mesh IPs and public keys (not private keys). Put the control plane behind a firewall / VPN / auth proxy in production, or add an API key (see TODO below).
- No credential IDs or secrets are hardcoded in this repo. `.env` is gitignored.

## What is NOT yet built (v1 limits)

- **No NAT traversal / DERP relay.** Two nodes behind NATs that cannot reach each other directly will not connect. At least one side needs a reachable endpoint (public IP / port forward), or add a relay node later.
- **No automatic peer refresh.** Re-run the client when the mesh changes; there is no background daemon yet.
- **No MagicDNS, ACLs, exit nodes, or SSO.** One flat `10.100.0.0/24`, all nodes can reach all nodes.
- **No HTTPS by default.** Use a reverse proxy.
- **No key rotation / expiry.** Remove a node with `DELETE /api/nodes/{public_key}`.
- The server's own WireGuard peer is advertised, but the server does not itself run WireGuard in Docker — add that (or run the server peer on the host) if you want the server on the mesh too.

## Project layout

```
meshnet/
├── server/main.py            FastAPI control plane + SQLite + key generation
├── server/static/index.html  Web dashboard (stats, nodes table, topology, enrol guide)
├── client/meshnet_client.py  Node agent: keys, register, fetch peers, write wg0.conf
├── tests/test_api.py         11 end-to-end checks (2 fake nodes)
├── Dockerfile                Server image
├── docker-compose.yml        Server + persistent volume
├── requirements.txt          fastapi, uvicorn, httpx, cryptography
├── .env.example              Copy to .env, set MESHNET_ENROL_KEY
└── README.md                 This file
```

## Verified (2026-12-06)

- `tests/test_api.py`: all 11 checks pass (register 2 nodes → 10.100.0.2/3, peer config, 401 without key, remove node).
- Live server started on 127.0.0.1:18081; health, register, list, peers, and dashboard all returned correctly.
- Live client dry-run against that server registered a node as 10.100.0.4 and generated a correct `wg0.conf` (server peer + other nodes).
- Two real bugs found and fixed during verification: httpx proxy env vars broke the client (`trust_env=False`), and WireGuard public keys contain `/` so peer lookup uses a query param (`/api/peers?public_key=…`) instead of a path segment.
- Docker was not available in the verification sandbox, so `docker compose up` was not run here — it was reviewed, not executed.
