# Meshnet on Windows — .exe builds

No Python, no Docker, no install needed on the Windows machine.
The GitHub Actions workflow (`.github/workflows/build-exe.yml`) builds
two one-file Windows executables on every push to `main`, and on manual
dispatch (Actions tab → "Build Windows EXE" → Run workflow).

## Download the .exe files

1. Go to the repo on GitHub → **Actions** tab → the latest
   "Build Windows EXE" run (green tick).
2. At the bottom, under **Artifacts**, download `meshnet-windows-exe`.
3. Unzip it. You get:
   - `meshnet-server.exe` — the control-plane server + web dashboard
   - `meshnet-agent.exe` — the client agent that enrols a machine

Windows may show a SmartScreen warning ("Windows protected your PC")
because the .exe is unsigned — click **More info → Run anyway**.
That is expected for a self-built, unsigned exe.

## Run the server

On the machine that will be the server (a PC that stays on):

```powershell
# PowerShell — set a long random enrol key first (required in production;
# without it, anyone can enrol a node)
$env:MESHNET_ENROL_KEY = "pick-a-long-random-secret"
.\meshnet-server.exe
```

Optional: `$env:MESHNET_HOST = "0.0.0.0"` (default) and
`$env:MESHNET_PORT = "8000"` (default). Data (the SQLite database and
the server key) is stored in a `data` folder next to the .exe, so it
survives restarts. If Windows Firewall asks, allow it — other machines
need to reach port 8000.

Then open the dashboard in a browser:

```
http://localhost:8000/
```

From another machine on the same network, use the server's IP instead,
e.g. `http://192.168.1.10:8000/`. If the server is on the internet,
put it behind HTTPS (reverse proxy) — the control plane speaks plain
HTTP in v1.

## Enrol a client machine

On each machine you want in the mesh (install WireGuard for Windows
first if you want the tunnel up, not just the config):

```powershell
$env:MESHNET_SERVER = "http://<server-ip>:8000"
$env:MESHNET_ENROL_KEY = "the-same-secret-as-the-server"
# Optional: $env:MESHNET_HOSTNAME = "my-laptop"

# Safe first: print the WireGuard config without writing anything
.\meshnet-agent.exe --dry-run

# Write wg0.conf next to the agent (wg0.conf in %USERPROFILE%\.meshnet\)
# and, on Linux/macOS with WireGuard + root, bring the tunnel up:
.\meshnet-agent.exe --up
```

On Windows, `--up` prints the config location; bring the tunnel up by
importing the generated `wg0.conf` into the WireGuard for Windows app
(or copy it to the WireGuard config folder and activate the tunnel).
Re-run the agent whenever a node joins or leaves — it refreshes the
peer list.

## What is in the build

- `meshnet-server.exe`: FastAPI + SQLite control plane, serves the
  dashboard at `/`, registers nodes, hands out `10.100.0.x` IPs and
  peer configs. Dashboard files are bundled inside the .exe.
- `meshnet-agent.exe`: generates a WireGuard keypair in
  `%USERPROFILE%\.meshnet\`, registers with the server, fetches peers
  and writes `wg0.conf`.

## Troubleshooting

- **Server exe exits immediately / dashboard blank:** check the
  enrol key is set and port 8000 is free (`netstat -ano | findstr 8000`).
  Run it from PowerShell so you can see its log output.
  (Fixed in v2: the first Actions build failed this way because
  PyInstaller had not bundled uvicorn's dynamically-loaded backends —
  the workflow now uses `--collect-all uvicorn` etc., and
  `server/main.py` pins `http="h11"` / `loop="asyncio"`.)
- **Agent says connection refused:** `MESHNET_SERVER` must point at
  the server machine's IP/hostname, not `localhost` (unless the agent
  runs on the server itself), and the server must be running.
- **Agent says 401:** `MESHNET_ENROL_KEY` does not match the server's.
- **The .exe files are not in Actions:** the workflow only runs on
  pushes to `main` (or manual dispatch) — check the Actions tab for a
  failed run and read its log.
