# BlackBird on BotKeep (botkeep.cloud)

## Start command
```
BOTKEEP_MODE=1 python botkeep_main.py
```

## Required environment variables
- `PORT` or `SERVER_PORT` or `BLACKBIRD_PORT` — HTTP port given by BotKeep (fallback `BLACKBIRD_PORT`, default 8000). Bind is always `0.0.0.0`.
- `BOTKEEP_MODE=1` — enables single-process mode.
- `GOOGLE_CLIENT_ID` — Google OAuth Web Client ID (required for login).
- `GOOGLE_AUTHORIZED_EMAILS` — e.g. `vAHiD.GhaziNour@gmail.com:admin`.
- `BLACKBIRD_VAR_DIR` — persistent state dir (default `var`, relative to app root).

Optional: `BLACKBIRD_MODE`, `BLACKBIRD_SYMBOL`, `BLACKBIRD_FEED`, `BLACKBIRD_API_KEY`/`BLACKBIRD_API_SECRET` (live mode only), `ADMIN_TOKEN`, `BLACKBIRD_FRAME_ANCESTORS`.

## Health check
- `GET /healthz` → `{"status":"ok"}` (HTTP 200).
- `GET /` serves the dashboard.

## State on disk
`var/engine_status.json`, `var/broker_paper.json`, `var/journal/*.jsonl` (relative to app root).