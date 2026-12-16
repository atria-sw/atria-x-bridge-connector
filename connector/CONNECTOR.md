# Atria X Bridge (no PC, no login)

- `custom.x_bridge` reads public X (Twitter) content through unauthenticated public mirror APIs (FxTwitter, VxTwitter fallback, Nitter-style public instances). No PC, no account, no API key, no browser. Read-only; nothing is posted or liked.
- The CLI body is `~/workspace/x-bridge/bin/x_bridge.py` (single source; this connector only documents it). Full notes and measured results: `~/workspace/x-bridge/README.md`.
- Do not open x.com in the cloud browser for this (403). Do not ask the user for an X login, cookie or API key.

## Connect

- Nothing to connect. `require_auth` is false; endpoints are public.
- Upstream is unofficial and intermittent: FxTwitter profile statuses/media sometimes return 404/500 and succeed on retry (CLI retries up to 3 times, except on 429). Search runs on Nitter-style instances (primary `xcopy.uk`, verified 2026-12-16; other probed hosts 403/429/520/502, skipped per-run). Results are relevance-ranked, not guaranteed latest; `from:` works, `since:` returns 0.
- On HTTP 429 the CLI stops that route immediately (exit code 4). Do not retry in a loop or bulk-crawl.
- Responses are cached 60s by default (`state/cache/`); `--no-cache` / `--cache-ttl N` to control.

## Commands

```text
python3 ~/workspace/x-bridge/bin/x_bridge.py status <URL|ID> [--json]
python3 ~/workspace/x-bridge/bin/x_bridge.py thread <URL|ID> [--json] [--count N] [--cursor C]
python3 ~/workspace/x-bridge/bin/x_bridge.py replies <URL|ID> [--json] [--since ID] [--cursor C]
python3 ~/workspace/x-bridge/bin/x_bridge.py quotes <URL|ID> [--json] [--count N]
python3 ~/workspace/x-bridge/bin/x_bridge.py profile <@handle> [--json] [--count N] [--with-replies]
python3 ~/workspace/x-bridge/bin/x_bridge.py followers|following|media|likes <@handle> [--json] [--count N] [--cursor C]
python3 ~/workspace/x-bridge/bin/x_bridge.py search <query> [--json] [--count N] [--users] [--cursor C]
python3 ~/workspace/x-bridge/bin/x_bridge.py trends [--json] [--count N]
python3 ~/workspace/x-bridge/bin/x_bridge.py list <listID|URL> [--json] [--count N] [--cursor C]
python3 ~/workspace/x-bridge/bin/x_bridge.py watch thread|profile|search <target> [--json]
python3 ~/workspace/x-bridge/bin/x_bridge.py doctor [--json]
```

- `status`: single post with full text, media URLs, quoted post, likes/reposts/replies/quotes/bookmarks/views.
- `thread`/`replies`: full thread plus replies (catches replies `custom.x_thread` misses; verified 2026-12-16). JSON includes `next_cursor` for pagination and `reply_count_reported` to spot gaps.
- `profile`: metadata (followers, following, statuses, likes, media count, joined, verified) plus latest posts; `--with-replies` includes replies via Nitter route.
- `trends`: FxTwitter trends; region cannot be selected (US-centric even with JP parameter, measured 2026-12-16).
- `doctor`: probes every route once and lists alive/dead.
- `watch`: diff detection for thread replies, profile posts, and search results. First run records seen IDs (exit 10); later runs print only new items (exit 0 when new, 10 when none). State in `~/workspace/x-bridge/state/`. Use instead of notifications, which need a login.

## Exit codes

0 ok (watch: new items) / 2 bad input / 3 unavailable / 4 rate limited / 10 watch: nothing new.

## Limits (measured 2026-12-16)

- Public content only: no notifications, DMs, protected accounts, or deleted posts.
- Likes list unavailable (FxTwitter 404, Nitter 404). Quotes list unavailable for now (FxTwitter 503, Nitter search 0); the command reports this explicitly and will work if upstream recovers.
- Search depends on public Nitter-style instances (xcopy.uk worked; most others 403/429/5xx). If all hosts fail, the CLI reports each host's status and exits 3.

## Posting (third route)

Buffer free-tier relay client: `~/workspace/x-bridge/bin/x_post.py`; comparison and setup in `~/workspace/x-bridge/POSTING.md`. Not connected yet: needs the owner to connect X to Buffer once and store the API key securely. No direct cloud login to x.com (403 / lock risk).

## Atria v3 additions (2026-12-16)

```text
python3 ~/workspace/x-bridge/bin/x_bridge.py batch <URL...> [--file F] [--md] [--json]
python3 ~/workspace/x-bridge/bin/x_bridge.py analyze <@handle> [--count N] [--json]
python3 ~/workspace/x-bridge/bin/x_bridge.py reactions <keyword|URL> [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--json]
python3 ~/workspace/x-bridge/bin/x_bridge_mcp.py   # MCP server (stdio, 12 tools)
```

- `analyze`: engagement averages/medians/max, cadence, media ratio, hashtags/mentions, top posts.
- `reactions`: keyword or post reaction aggregation with post-fetch date filtering (index is relevance-ranked; no completeness guarantee).
- `status --json` includes an evidence `receipt` (PASS/PARTIAL/FAIL + missing layers).
- Fallback ladder: FxTwitter -> VxTwitter -> Nitter-style hosts -> official oEmbed.
- Competitor comparison: `~/workspace/x-bridge/COMPARISON.md`.
