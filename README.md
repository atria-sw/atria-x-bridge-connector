# Atria X Bridge

Read public X (Twitter) like normal — **no PC, no login, no API key, read-only**.
A single-file Python CLI (stdlib only) that reads public posts through
unauthenticated public mirror APIs (FxTwitter, VxTwitter fallback,
Nitter-style public instances), with automatic route fallback, short-lived
caching, pagination cursors, and diff-watch polling.

Nothing is posted, liked, or followed. No cookies or credentials are handled.

## Usage

```bash
python3 bin/x_bridge.py status <URL|ID> [--json]
python3 bin/x_bridge.py thread <URL|ID> [--json] [--count N] [--cursor C]
python3 bin/x_bridge.py replies <URL|ID> [--json] [--since ID] [--cursor C]
python3 bin/x_bridge.py quotes <URL|ID> [--json] [--count N]
python3 bin/x_bridge.py profile <@handle> [--json] [--count N] [--with-replies]
python3 bin/x_bridge.py followers|following|media|likes <@handle> [--json] [--count N] [--cursor C]
python3 bin/x_bridge.py search <query> [--json] [--count N] [--users] [--cursor C]
python3 bin/x_bridge.py trends [--json] [--count N]
python3 bin/x_bridge.py list <listID|URL> [--json] [--count N] [--cursor C]
python3 bin/x_bridge.py watch thread|profile|search <target> [--json]
python3 bin/x_bridge.py doctor [--json]
python3 bin/x_bridge.py batch <URL...> [--file F] [--md] [--json]
python3 bin/x_bridge.py analyze <@handle> [--count N] [--json]
python3 bin/x_bridge.py reactions <keyword|URL> [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--json]
python3 bin/x_bridge_mcp.py   # MCP server (stdio, 12 tools)
```

Global options: `--no-cache`, `--cache-ttl N` (default 60s).

Exit codes: 0 ok (watch: new items) / 2 bad input / 3 unavailable /
4 rate limited / 10 watch: nothing new.

## What works (measured 2026-12-16)

- Single post: full text (incl. long posts), media URLs, quoted post,
  likes / reposts / replies / quotes / bookmarks / views
- Thread + replies with pagination cursor
- Profile metadata + latest posts, `--with-replies`, media posts
- Followers / following with pagination
- Keyword search (Japanese and English) and user search, `from:` operator,
  search pagination
- Trends (region cannot be selected; US-centric)
- Public list timelines
- `watch` diff detection for thread replies, profile posts, search results
  (use instead of notifications)
- `doctor`: probes every route and lists which are alive

## What does not work

- Notifications, DMs, protected accounts, deleted posts (login required)
- Likes list (upstream 404), quotes list (upstream 503 at measurement time;
  the command reports this and recovers automatically if upstream returns)
- Search is relevance-ranked, not guaranteed latest; `since:` returns 0
- Upstream mirrors are unofficial and intermittent; on HTTP 429 the CLI
  stops that route immediately instead of retrying

## Muse connector

`connector/` contains a Muse custom-connector definition
(`connector.yaml` + `CONNECTOR.md`) documenting this CLI.

## License

MIT

## Atria v3

Account analysis, reaction aggregation with date filtering, batch reads with
Markdown output, evidence receipts (PASS/PARTIAL/FAIL + missing layers), an
MCP server, and an FxTwitter -> VxTwitter -> Nitter -> oEmbed fallback ladder.
See [COMPARISON.md](COMPARISON.md) for a measured comparison against five
similar open-source projects.

Suggested GitHub repo name: `atria-x-bridge-connector`.
Description: "Atria X Bridge — read public X without PC or login: read-only
CLI, MCP server and Muse connector (posts, threads, profiles, search,
trends, lists, watch, account analysis, reaction aggregation)".
