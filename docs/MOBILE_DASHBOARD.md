# Mobile dashboard

`dashboard/mobile.html` is the approved single-file mobile dashboard. It is served
at `/dashboard` by `blackbird/server.py` with no build step. Text is Persian and
right-to-left. There is no CDN: the only remote script is Google Identity Services
(GSI), loaded when the page opens without a session because the server uses Google
sign-in.

## Login

`/dashboard` is served to every visitor, signed in or not. A visitor with no session
sees the login view; all data stays behind the session-guarded APIs, so nothing
private is shown. The login button sends one click to Google: the page prepares GSI
with the server's `GOOGLE_CLIENT_ID` (from `/api/session`) and places Google's own
button over the designed button. Google then opens its sign-in window, and the ID
token comes back to `POST /api/auth/google`. After a successful login the page
reloads `/dashboard` so the session cookie is used. Without `GOOGLE_CLIENT_ID` the
button stays visible and the status line says that the administrator must set it.

Two more methods sit on the same page:

- **GitHub.** `GET /api/auth/github/start` sends the browser to GitHub with a random
  `state` in an HttpOnly cookie. `GET /api/auth/github/callback` checks the state,
  exchanges the code, reads the primary verified email, and maps it to a role with
  the same member list as Google (`GOOGLE_AUTHORIZED_EMAILS`, `GOOGLE_ALLOWED_DOMAINS`).
  The button only shows when `GITHUB_CLIENT_ID` is set. The callback URL to register
  is `<origin>/api/auth/github/callback`.
- **Username and password.** `POST /api/auth/password` checks a local user store at
  `var/users.json` (override with `BLACKBIRD_USERS_FILE`). Passwords are kept only as
  PBKDF2-HMAC-SHA256 with a random salt and compared in constant time. Users are made
  only with the `scripts/add_user.py` script, never over the web. Failed attempts are
  rate-limited by the same throttle as Google. A non-member flag or a failed GitHub
  call comes back as `/dashboard?auth=<reason>` and the page shows a Persian message.

## Files

- `dashboard/mobile.html` — the page (inline CSS/JS, splash, ECG heartbeat, news frame).
- `dashboard/static/brand/blackbird_mark.webp` — griffin mark with transparent background;
  shown in the header dock, the intro splash and above the sign-in form.
- `dashboard/static/brand/blackbird_stone_bg.webp` — portrait dark stone texture.
- `dashboard/static/brand/blackbird_logo.webp` — full lockup (griffin, wordmark, "from NanDark").
- `scripts/make_brand_assets.py` — regenerates the three images from raw art (needs Pillow).

All three are WebP so the first mobile load stays small; the static route already
allows `.webp`.

The old `dashboard/index.html` and `dashboard/static/app.js` were removed; nothing
else imported them. `app.css`, `guide.js` and `galaxy.js` stay because `/guide` and
`/demo` still use them.

## Content Security Policy

The page is a single file, so `/dashboard` is served with a page-specific CSP that
allows `'unsafe-inline'` for style and script. Every other page and API keeps the
strict default CSP in `Handler._security_headers`.

## Data routes

`GET /api/mobile/status` (session required) returns:

| Key | Meaning |
| --- | --- |
| `account.equity`, `peak`, `start_of_day`, `today_pnl` | from `var/live_state.json` |
| `account.drawdown_pct` | from engine snapshot (fraction) |
| `account.sharpe` | always `null`: the engine does not record it |
| `account.halted`, `kill_flag` | engine halt or `var/kill.flag` |
| `positions[]` | one open paper position from `var/broker_paper.json` + engine stop |
| `market.exposure_pct` | `abs(qty * price) / equity` |
| `risk.*` | real config limits (`risk_per_trade`, `daily_loss_limit`, `total_loss_limit`) |
| `technique` | active strategy from the strategy bank; `score` is `null` |
| `equity_curve` | engine snapshot `equity_curve` when present, else `[]` |
| `journal` | last engine journal events |

Every value the engine does not persist is `null` and the page shows `—`. No demo
number is shown as live data.

## KILL

`POST /api/kill` is admin-only and same-origin. It halts the in-process engine,
writes `var/kill.flag` and appends a record to `var/kill_log.jsonl`, and prints a
line to the server log. `bb_engine.py` checks the same flag and pauses cycles until
the flag is removed. `/api/control` with `action: resume` removes the flag.

## Admin panel

The panel opens only when `/api/session` reports role `admin`; the role is not read
from `localStorage` any more. Data comes from `GET /api/panel` (admin-only, masked
environment values), and the edit form saves with `POST /api/panel`. Both routes
are also listed in `ADMIN_EXACT` in `blackbird/security/access.py`, so the access
layer blocks non-admins before the handler runs.

## Tests

`tests/test_mobile_api.py` covers the news shape and cache, the empty-on-error
behaviour, `/api/mobile/status` with and without engine state, admin-only KILL and
panel routes, and the served brand assets.
