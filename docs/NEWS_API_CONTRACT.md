# BlackBird dashboard API contract

The mobile dashboard has two same-origin backend integrations.

## 1. Connection quality

- Request: `GET /healthz`
- Polling: every 10 seconds
- Expected: any successful HTTP 2xx response
- The client measures round-trip time and displays:
  - Green: under 350 ms
  - Amber: 350 ms or slower
  - Red: request failed, timed out, or returned non-2xx
- Timeout: 4.5 seconds

`/healthz` is unchanged by this update.

## 2. Market news

- Request: `GET /api/news`
- Polling: every 60 seconds
- Content-Type: `application/json`
- Supported response formats: an array directly, or an object containing `items`.
- Public route (headlines only, no account data). The server caches for 60 seconds.
- On any upstream error the route returns `{"ok": true, "items": []}` with HTTP 200. It never returns 500.

Example:

```json
{
  "items": [
    {
      "title": "Bitcoin trades in a narrow range",
      "source": "CoinDesk",
      "summary": "Traders are waiting for the next macro catalyst."
    }
  ]
}
```

The dashboard displays up to eight items. `title` is required for a useful item;
`source` and `summary` are optional. Values are rendered as text, not HTML.
The news iframe is sandboxed and receives data through `postMessage`.

## Provider

`blackbird/server.py` reads free, key-less RSS feeds (CoinDesk, then Cointelegraph
as a fallback) with standard-library `urllib` and `xml.etree`. No API key and no
third-party package is required. Titles and descriptions are stripped of HTML and
cut to 140 / 180 characters.

## Notes

- The dashboard is served from the same origin as the backend, so relative API
  paths need no CORS.
- Opening the HTML as a `file://` document shows `Local preview` / `نیازمند سرور`
  because file mode cannot call the backend.
- The login button uses the existing server Google sign-in (`POST /api/auth/google`).
  No new OAuth endpoint exists.
