#!/usr/bin/env python3
"""Atria X Bridge (x_bridge.py) - PCなし・ログインなしでXを読む読み取り専用ブリッジ。

経路 (すべて公開・認証なし):
  1. FxTwitter API v2 (api.fxtwitter.com)
       /2/conversation/{id}?ranking_mode=recency  スレッド+返信
       /2/status/{id}                            単体投稿
       /2/profile/{handle}                       プロフィール
       /2/profile/{handle}/statuses              最新投稿
       /2/profile/{handle}/followers|following   フォロワー/フォロー一覧
       /2/profile/{handle}/media                 メディア付き投稿
       /2/search?q=...                           検索フォールバック (2026-12-16実測503で停止中)
  3. Nitter系公開インスタンス (検索の主経路、2026-12-16実測)
       https://xcopy.uk/search?f=tweets&q=...   キーワード検索
       https://xcopy.uk/search?f=users&q=...    ユーザー検索
       (他ホストは403/429/520/502等。失敗ホストはその実行で止めて次へ)
  2. VxTwitter API (api.vxtwitter.com) フォールバック
       /Twitter/status/{id}, /{handle}

通知はログインなしでは取得できない。代替として watch サブコマンドで
「指定投稿への新規返信」「指定ハンドルの新規投稿」を差分検知する。

429を受けたらその経路はその実行で止める (リトライしない)。
秘密値 (Cookie等) は扱わない。書き込み操作は一切ない。

使い方:
  x_bridge.py thread <URL|ID> [--json] [--count N]
  x_bridge.py replies <URL|ID> [--json] [--since ID]
  x_bridge.py profile <@handle> [--json] [--count N]
  x_bridge.py followers|following|media <@handle> [--json] [--count N]
  x_bridge.py search <query> [--json] [--count N] [--users]
  x_bridge.py watch thread <URL|ID> [--json] [--state FILE]
  x_bridge.py watch profile <@handle> [--json] [--state FILE]
  x_bridge.py notifications   # 取得不可の説明のみ

終了コード: 0 ok / 2 引数不正 / 3 取得不可 / 4 レート制限
watch: 新規あり=0, 新規なし=10, 取得不可=3
"""
import argparse
import hashlib
import html as html_mod
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "atria-x-bridge/3.0 (read-only public mirror client)"
CACHE_TTL = int(os.environ.get("X_BRIDGE_CACHE_TTL", "60"))
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "state", "cache")


def _cache_get(url):
    if CACHE_TTL <= 0:
        return None
    try:
        path = os.path.join(CACHE_DIR, hashlib.sha256(url.encode()).hexdigest() + ".json")
        with open(path, encoding="utf-8") as f:
            ent = json.load(f)
        if time.time() - ent["ts"] <= CACHE_TTL:
            return ent["status"], ent["body"]
    except (OSError, ValueError, KeyError):
        pass
    return None


def _cache_put(url, status, body):
    if CACHE_TTL <= 0 or status == 429:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = os.path.join(CACHE_DIR, hashlib.sha256(url.encode()).hexdigest() + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "status": status, "body": body}, f)
    except OSError:
        pass
FX = "https://api.fxtwitter.com"
VX = "https://api.vxtwitter.com"
STATUS_RE = re.compile(r"(?:x|twitter|fxtwitter|vxtwitter)\.com/[^/]+/status(?:es)?/(\d+)")


class RouteError(Exception):
    def __init__(self, route, status, msg=""):
        self.route, self.status, self.msg = route, status, msg
        super().__init__(f"{route}: HTTP {status} {msg}".strip())


def fetch_json(url, route):
    cached = _cache_get(url)
    if cached:
        status, body = cached
        try:
            return json.loads(body), status
        except ValueError:
            raise RouteError(route, status, "non-JSON response (cache)")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read().decode("utf-8", "replace")
            status = r.status
        _cache_put(url, status, body)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace") if e.fp else ""
        status = e.code
        # 404/503等でもJSONが返ることがあるので下で判定する
        try:
            data = json.loads(body)
        except ValueError:
            raise RouteError(route, status, body[:120])
        if status == 429:
            raise RouteError(route, 429, "rate limited")
        return data, status
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RouteError(route, 0, str(e)[:120])
    try:
        return json.loads(body), status
    except ValueError:
        raise RouteError(route, status, "non-JSON response")


def fetch_retry(url, route, tries=3):
    """上流が間欠的に404/500を返す経路用。429は即停止。"""
    last = None
    for i in range(tries):
        data, status = fetch_json(url, route)
        if data.get("code") == 200:
            return data, status
        last = (data, status)
        if i + 1 < tries:
            time.sleep(1.5)
    return last


def post_id_of(target):
    m = STATUS_RE.search(target)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d{5,25}", target.strip()):
        return target.strip()
    return None


def norm_fx(p):
    if not isinstance(p, dict):
        return None
    author = p.get("author") or {}
    rt = p.get("replying_to") or {}
    media = []
    m = p.get("media") or {}
    if isinstance(m, dict):
        for kind in ("photos", "videos", "all"):
            for item in m.get(kind) or []:
                if isinstance(item, dict):
                    media.append({"type": item.get("type") or kind.rstrip("s"),
                                  "url": item.get("url"),
                                  "thumbnail": item.get("thumbnail_url")})
    seen_urls = set()
    media = [x for x in media if x["url"] and not (x["url"] in seen_urls or seen_urls.add(x["url"]))]
    quote = norm_fx(p["quote"]) if isinstance(p.get("quote"), dict) else None
    return {
        "id": str(p.get("id")),
        "author": author.get("screen_name"),
        "author_name": author.get("name"),
        "text": p.get("text") or "",
        "created_at": p.get("created_at"),
        "created_timestamp": p.get("created_timestamp"),
        "url": p.get("url") or f"https://x.com/{author.get('screen_name')}/status/{p.get('id')}",
        "replying_to_id": rt.get("status"),
        "replying_to_author": rt.get("screen_name"),
        "replies": p.get("replies"),
        "likes": p.get("likes"),
        "reposts": p.get("reposts"),
        "views": p.get("views"),
        "quotes": p.get("quotes"),
        "bookmarks": p.get("bookmarks"),
        "lang": p.get("lang"),
        "is_note_tweet": p.get("is_note_tweet"),
        "article": ({"title": (p.get("article") or {}).get("title"),
                     "preview_text": (p.get("article") or {}).get("preview_text"),
                     "text": (p.get("article") or {}).get("text")}
                    if isinstance(p.get("article"), dict) else None),
        "community_note": p.get("community_note"),
        "media": media,
        "quote": quote,
        "reposted_by": (p.get("reposted_by") or {}).get("screen_name")
                       if isinstance(p.get("reposted_by"), dict) else None,
        "source": "fxtwitter",
    }


def norm_vx(p):
    return {
        "id": str(p.get("tweetID")),
        "author": p.get("user_screen_name"),
        "author_name": p.get("user_name"),
        "text": p.get("text") or "",
        "created_at": p.get("date"),
        "created_timestamp": p.get("date_epoch"),
        "url": p.get("tweetURL"),
        "replying_to_id": p.get("replyingToID"),
        "replying_to_author": p.get("replyingTo"),
        "replies": p.get("replies"),
        "likes": p.get("likes"),
        "reposts": p.get("retweets"),
        "views": None,
        "source": "vxtwitter",
    }


def get_conversation(pid, count=50, cursor=None):
    """(status, thread[], replies[], errors[]) を返す。"""
    errors = []
    url = f"{FX}/2/conversation/{pid}?ranking_mode=recency&count={count}"
    if cursor:
        url += "&cursor=" + urllib.parse.quote(cursor)
    try:
        data, status = fetch_json(url, "fxtwitter/conversation")
        if data.get("code") == 200 and data.get("status"):
            return (
                norm_fx(data["status"]),
                [norm_fx(p) for p in data.get("thread") or []],
                [norm_fx(p) for p in data.get("replies") or []],
                errors,
                (data.get("cursor") or {}).get("bottom"),
            )
        errors.append(f"fxtwitter/conversation: code={data.get('code')} HTTP {status}")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    # フォールバック: 単体投稿のみ (返信は取れないことを明示)
    try:
        data, status = fetch_json(f"{VX}/Twitter/status/{pid}", "vxtwitter/status")
        if data.get("tweetID"):
            errors.append("vxtwitter/status: 単体投稿のみ取得。返信一覧は取得不可")
            return norm_vx(data), [], [], errors, None
        errors.append(f"vxtwitter/status: HTTP {status}")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    return None, [], [], errors, None


def get_profile(handle, count=20):
    """(profile, posts[], errors[]) を返す。"""
    errors = []
    profile = None
    try:
        data, status = fetch_json(f"{FX}/2/profile/{handle}", "fxtwitter/profile")
        u = data.get("user") or data.get("author") or {}
        if data.get("code") == 200 and u:
            profile = {
                "handle": u.get("screen_name"), "name": u.get("name"),
                "description": u.get("description"), "followers": u.get("followers"),
                "following": u.get("following"), "statuses": u.get("statuses"),
                "likes": u.get("likes"), "media_count": u.get("media_count"),
                "joined": u.get("joined"), "location": u.get("location"),
                "website": u.get("website"),
                "verified": (u.get("verification") or {}).get("verified"),
                "protected": u.get("protected"), "source": "fxtwitter",
            }
        else:
            errors.append(f"fxtwitter/profile: code={data.get('code')} HTTP {status}")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    posts = []
    try:
        data, status = fetch_retry(
            f"{FX}/2/profile/{handle}/statuses?count={count}", "fxtwitter/profile/statuses")
        if data.get("code") == 200 and data.get("results"):
            posts = [norm_fx(p) for p in data["results"]]
        else:
            errors.append(
                f"fxtwitter/profile/statuses: code={data.get('code')} HTTP {status} (上流で取得不可)")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    if not posts:
        found, search_errors, _c = search(f"from:{handle}", count)
        posts = [p for p in found
                 if (p.get("author") or "").lower() == handle.lower()]
        if not posts:
            errors.append("search(from:)でも取得不可: " + " / ".join(search_errors))
    if profile is None:
        try:
            data, status = fetch_json(f"{VX}/{handle}", "vxtwitter/profile")
            if data.get("screen_name"):
                profile = {
                    "handle": data.get("screen_name"), "name": data.get("name"),
                    "description": data.get("description"),
                    "followers": data.get("followers_count"),
                    "following": data.get("following_count"),
                    "statuses": data.get("tweet_count"),
                    "protected": data.get("protected"), "source": "vxtwitter",
                }
        except RouteError as e:
            errors.append(str(e))
            if e.status == 429:
                raise
    posts.sort(key=lambda p: int(p["id"]), reverse=True)
    return profile, posts[:count], errors


def norm_user(u):
    return {"handle": u.get("screen_name"), "name": u.get("name"),
            "description": u.get("description"), "followers": u.get("followers"),
            "following": u.get("following"), "statuses": u.get("statuses"),
            "likes": u.get("likes"), "media_count": u.get("media_count"),
            "protected": u.get("protected"),
            "url": u.get("url") or f"https://x.com/{u.get('screen_name')}"}


def get_list(handle, kind, count=20, cursor=None):
    """followers/following/media/likes。 (items[], next_cursor, errors[])"""
    url = f"{FX}/2/profile/{handle}/{kind}?count={count}"
    if cursor:
        url += "&cursor=" + urllib.parse.quote(cursor)
    data, status = fetch_retry(url, f"fxtwitter/profile/{kind}")
    if data.get("code") == 200 and data.get("results") is not None:
        next_cursor = (data.get("cursor") or {}).get("bottom")
        if kind in ("media", "likes"):
            return [norm_fx(p) for p in data["results"]][:count], next_cursor, []
        return [norm_user(u) for u in data["results"]][:count], next_cursor, []
    errors = [f"fxtwitter/profile/{kind}: code={data.get('code')} HTTP {status} "
              f"{data.get('message','')}"]
    if kind in ("media", "likes"):
        path = f"/{handle}/{kind}"
        if cursor:
            path += "?cursor=" + urllib.parse.quote(cursor)
        items, next_cursor, nitter_errors = fetch_nitter(path)
        if items:
            return items[:count], next_cursor, errors
        errors += nitter_errors[:3]
    return [], None, errors


# 検索経路: Nitter系公開インスタンス (2026-12-16実測: xcopy.ukで日英とも取得成功。
# 他は403/429/520/502等で、そのホストはその実行で止めて次へ進む)
NITTER_HOSTS = ["xcopy.uk", "nitter.netbub.com", "nitter.ip6arpa.uk",
                "xitter.cf", "nitter.gq", "teapawt.net", "nitter.catsarch.com",
                "nitter.r4fo.com", "nitter.mizuki.st"]


def _strip_tags(fragment):
    text = re.sub(r"<br\s*/?>", "\n", fragment)
    text = re.sub(r"<[^>]+>", "", text)
    return html_mod.unescape(text).strip()


def _parse_nitter_search(page, users=False):
    items = []
    chunks = re.split(r'class="timeline-item', page)[1:]
    for chunk in chunks:
        m_user = re.search(r'data-username="([^"]+)"', chunk)
        if not m_user:
            continue
        handle = m_user.group(1)
        m_name = re.search(r'class="fullname"[^>]*title="([^"]*)"', chunk)
        name = html_mod.unescape(m_name.group(1)) if m_name else None
        m_content = re.search(
            r'class="tweet-content[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
        text = _strip_tags(m_content.group(1)) if m_content else ""
        if users:
            items.append({"handle": handle, "name": name, "description": text,
                          "followers": None, "following": None, "statuses": None,
                          "likes": None, "media_count": None, "protected": None,
                          "url": f"https://x.com/{handle}", "source": "nitter"})
            continue
        m_id = re.search(r'/status/(\d+)', chunk)
        if not m_id:
            continue
        m_date = re.search(r'class="tweet-date"><a[^>]*title="([^"]*)"', chunk)
        stats = {}
        for icon, key in (("icon-comment", "replies"), ("icon-retweet", "reposts"),
                          ("icon-heart", "likes"), ("icon-views", "views")):
            m_stat = re.search(icon + r'"[^>]*></span>\s*([\d,\.KMB]*)', chunk)
            stats[key] = m_stat.group(1) if m_stat and m_stat.group(1) else None
        items.append({
            "id": m_id.group(1), "author": handle, "author_name": name,
            "text": text,
            "created_at": html_mod.unescape(m_date.group(1)) if m_date else None,
            "created_timestamp": None,
            "url": f"https://x.com/{handle}/status/{m_id.group(1)}",
            "replying_to_id": None, "replying_to_author": None,
            "replies": stats["replies"], "likes": stats["likes"],
            "reposts": stats["reposts"], "views": stats["views"],
            "source": "nitter",
        })
    return items


def search(query, count=20, users=False, cursor=None):
    errors = []
    kind = "users" if users else "tweets"
    q = urllib.parse.quote(query)
    for host in NITTER_HOSTS:
        url = f"https://{host}/search?f={kind}&q={q}"
        if cursor:
            url += "&cursor=" + urllib.parse.quote(cursor)
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                          "AppleWebKit/537.36 Chrome/120 Safari/537.36",
                          "Accept": "text/html"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                page = r.read().decode("utf-8", "replace")
                status = r.status
        except urllib.error.HTTPError as e:
            errors.append(f"nitter/{host}: HTTP {e.code}")
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            errors.append(f"nitter/{host}: {str(e)[:80]}")
            continue
        items = _parse_nitter_search(page, users)
        if items:
            for it in items:
                it["source"] = f"nitter/{host}"
            m_cur = re.search(r'href="[^"]*(?:[?&]|&amp;)cursor=([^"&]+)', page)
            return items[:count], errors, (urllib.parse.unquote(m_cur.group(1)) if m_cur else None)
        errors.append(f"nitter/{host}: HTTP {status} 結果0件/解析不可")
    # フォールバック: FxTwitter検索 (2026-12-16実測503で停止中。復旧すれば拾う)
    path = "/2/search/users" if users else "/2/search"
    try:
        data, status = fetch_json(f"{FX}{path}?q={q}&feed=latest&count={count}",
                                  "fxtwitter/search")
        if data.get("code") == 200 and data.get("results"):
            if users:
                return [norm_user(u) for u in data["results"]], errors, None
            return [norm_fx(p) for p in data["results"]], errors, None
        errors.append(f"fxtwitter/search: code={data.get('code')} HTTP {status} "
                      f"{data.get('message','')}")
    except RouteError as e:
        errors.append(str(e))
    return [], errors, None

def fetch_nitter(path):
    """Nitter系ホストを順に試してタイムラインHTMLを解析する。
    (items[], next_cursor, errors[])。失敗ホストはその実行で止めて次へ。"""
    errors = []
    for host in NITTER_HOSTS:
        url = f"https://{host}{path}"
        cached = _cache_get(url)
        if cached:
            status, page = cached
        else:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                              "AppleWebKit/537.36 Chrome/120 Safari/537.36",
                              "Accept": "text/html"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    page = r.read().decode("utf-8", "replace")
                    status = r.status
                _cache_put(url, status, page)
            except urllib.error.HTTPError as e:
                errors.append(f"nitter/{host}: HTTP {e.code}")
                continue
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                errors.append(f"nitter/{host}: {str(e)[:80]}")
                continue
        items = _parse_nitter_search(page, users=False)
        if items:
            for it in items:
                it["source"] = f"nitter/{host}"
            m_cur = re.search(r'href="[^"]*(?:[?&]|&amp;)cursor=([^"&]+)', page)
            return items, (urllib.parse.unquote(m_cur.group(1)) if m_cur else None), errors
        errors.append(f"nitter/{host}: HTTP {status} 結果0件/解析不可")
    return [], None, errors


def get_status(pid):
    """単体投稿。(post, errors[])"""
    errors = []
    try:
        data, status = fetch_json(f"{FX}/2/status/{pid}", "fxtwitter/status")
        if data.get("code") == 200 and data.get("status"):
            return norm_fx(data["status"]), errors
        errors.append(f"fxtwitter/status: code={data.get('code')} HTTP {status}")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    try:
        data, status = fetch_json(f"{VX}/Twitter/status/{pid}", "vxtwitter/status")
        if data.get("tweetID"):
            return norm_vx(data), errors
        errors.append(f"vxtwitter/status: HTTP {status}")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    # 最終経路: 公式oEmbed (本文と著者のみ、数値なし)
    try:
        url = ("https://publish.twitter.com/oembed?omit_script=1&url="
               + urllib.parse.quote(f"https://x.com/i/status/{pid}"))
        data, status = fetch_json(url, "twitter/oembed")
        if data.get("html"):
            text = _strip_tags(re.sub(r"<a[^>]*>.*?</a>", "", data["html"], flags=re.S))
            author = (data.get("author_url") or "").rstrip("/").split("/")[-1]
            return {"id": str(pid), "author": author,
                    "author_name": data.get("author_name"), "text": text,
                    "created_at": None, "created_timestamp": None,
                    "url": data.get("url"), "media": [], "quote": None,
                    "source": "twitter/oembed"}, errors
        errors.append(f"twitter/oembed: HTTP {status}")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    return None, errors


def get_quotes(pid, count=20):
    """引用投稿一覧。(items[], errors[])。FxTwitter quotesは検索系で503のことがある。"""
    errors = []
    try:
        data, status = fetch_json(f"{FX}/2/status/{pid}/quotes?count={count}",
                                  "fxtwitter/quotes")
        if data.get("code") == 200 and data.get("results") is not None:
            return [norm_fx(p) for p in data["results"]][:count], errors
        errors.append(f"fxtwitter/quotes: code={data.get('code')} HTTP {status} "
                      f"{data.get('message','')}")
    except RouteError as e:
        errors.append(str(e))
        if e.status == 429:
            raise
    items, search_errors, _cursor = search(f'"status/{pid}"', count)
    items = [p for p in items if p["id"] != str(pid)]
    if items:
        return items, errors
    errors.append("nitter検索でも引用は取得不可: " + " / ".join(search_errors[:3]))
    return [], errors


def get_trends():
    """トレンド。(trends[], errors[])。FxTwitter /2/trends は地域指定不可(実測: JP指定でもUS)。"""
    data, status = fetch_json(f"{FX}/2/trends", "fxtwitter/trends")
    if data.get("code") == 200 and data.get("trends") is not None:
        return data["trends"], []
    return [], [f"fxtwitter/trends: code={data.get('code')} HTTP {status}"]


def get_list_timeline(list_id, count=20, cursor=None):
    """公開リストの投稿。(items[], next_cursor, errors[])"""
    path = f"/i/lists/{list_id}"
    if cursor:
        path += "?cursor=" + urllib.parse.quote(cursor)
    items, next_cursor, errors = fetch_nitter(path)
    return items[:count], next_cursor, errors


def doctor():
    """各経路の生死を1回ずつ実測する。(rows[], errors[])"""
    rows = []
    probes = [
        ("fxtwitter/status", f"{FX}/2/status/2133114583967756639"),
        ("fxtwitter/conversation", f"{FX}/2/conversation/2133114583967756639?count=1"),
        ("fxtwitter/profile", f"{FX}/2/profile/sun_Kvolley"),
        ("fxtwitter/profile/statuses", f"{FX}/2/profile/sun_Kvolley/statuses?count=1"),
        ("fxtwitter/search", f"{FX}/2/search?q=openai&count=1"),
        ("fxtwitter/trends", f"{FX}/2/trends"),
        ("vxtwitter/status", f"{VX}/Twitter/status/2133114583967756639"),
    ]
    for name, url in probes:
        try:
            data, status = fetch_json(url, name)
            rows.append({"route": name, "http": status, "code": data.get("code"),
                         "ok": status == 200 and data.get("code") in (200, None)})
        except RouteError as e:
            rows.append({"route": name, "http": e.status, "code": None, "ok": False,
                         "error": str(e)})
    for host in NITTER_HOSTS:
        url = f"https://{host}/search?f=tweets&q=openai"
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                          "AppleWebKit/537.36 Chrome/120 Safari/537.36"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                page = r.read().decode("utf-8", "replace")
                rows.append({"route": f"nitter/{host}", "http": r.status, "code": None,
                             "ok": 'class="timeline-item' in page})
        except urllib.error.HTTPError as e:
            rows.append({"route": f"nitter/{host}", "http": e.code, "code": None, "ok": False})
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            rows.append({"route": f"nitter/{host}", "http": 0, "code": None, "ok": False,
                         "error": str(e)[:80]})
    return rows, []



def _num(v):
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        m = re.fullmatch(r"([\d,\.]+)([KMB]?)", v.strip())
        if m:
            return float(m.group(1).replace(",", "")) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]
    return None


def _post_ts(p):
    ts = p.get("created_timestamp")
    if ts:
        ts = int(ts)
        return ts * 1000 if ts < 100_000_000_000 else ts  # 秒→ms正規化
    # snowflake id -> ms since twitter epoch
    try:
        return (int(p["id"]) >> 22) + 1288834974657
    except (KeyError, ValueError, TypeError):
        return None


def receipt(posts, errors, layers_missing=None):
    """証拠レシート: 何を読めて何が欠けているかを明示する。"""
    missing = list(layers_missing or [])
    for p in posts:
        if p.get("media") and "attached_media_not_consumed" not in missing:
            missing.append("attached_media_not_consumed")
        if p.get("article") and not (p["article"] or {}).get("text") \
                and "article_body_not_read" not in missing:
            missing.append("article_body_not_read")
    if errors and "some_routes_failed" not in missing:
        missing.append("some_routes_failed")
    status = "PASS" if posts and not missing else ("PARTIAL" if posts else "FAIL")
    return {"status": status, "posts_read": len(posts),
            "sources": sorted({p.get("source") for p in posts if p.get("source")}),
            "missing_layers": missing, "errors": errors}


def analyze_account(handle, count=50):
    """競合アカウント分析: 直近投稿の反応統計・頻度・話題。"""
    profile, posts, errors = get_profile(handle, count)
    # 直近順はNitterタイムラインが正確。取れたらそちらを母集団にする
    tl, _c, tl_errors = fetch_nitter(f"/{handle}")
    tl = [p for p in tl if (p.get("author") or "").lower() == handle.lower()]
    if tl:
        tl = sorted(tl, key=lambda p: int(p["id"]), reverse=True)
        # 固定投稿・引用埋め込みの旧投稿を母集団から外す (最新から30日以内)
        newest = _post_ts(tl[0]) or 0
        recent = [p for p in tl if (_post_ts(p) or 0) >= newest - 30 * 86400000]
        posts = (recent if len(recent) >= 5 else tl)[:count]
    else:
        errors += tl_errors[:2]
    if not posts:
        return None, errors
    # 数値(いいね等)は単体投稿経路で補完する (Nitter側は空のことが多い)
    for p in posts:
        try:
            full, _e = get_status(p["id"])
        except RouteError:
            full = None
        if full:
            for k in ("likes", "reposts", "replies", "views", "bookmarks",
                      "quotes", "media", "replying_to_id", "created_timestamp"):
                if full.get(k) is not None:
                    p[k] = full[k]
    import statistics
    from collections import Counter
    stats = {}
    for key in ("likes", "reposts", "replies", "views", "bookmarks"):
        vals = [v for v in (_num(p.get(key)) for p in posts) if v is not None]
        stats[key] = {"n": len(vals),
                      "avg": round(statistics.mean(vals), 1) if vals else None,
                      "median": statistics.median(vals) if vals else None,
                      "max": max(vals) if vals else None}
    tags, mentions = Counter(), Counter()
    for p in posts:
        tags.update(t.lower() for t in re.findall(r"#(\w+)", p.get("text") or ""))
        mentions.update(m.lower() for m in re.findall(r"@(\w+)", p.get("text") or "")
                        if m.lower() != handle.lower())
    tss = [t for t in (_post_ts(p) for p in posts) if t]
    span_days = round((max(tss) - min(tss)) / 86400000, 3) if len(tss) > 1 else None
    top = sorted(posts, key=lambda p: _num(p.get("likes")) or 0, reverse=True)[:3]
    return {
        "profile": profile, "sample_posts": len(posts), "span_days": span_days,
        "posts_per_day": round(len(posts) / span_days, 2) if span_days and span_days >= 0.5 else None,
        "engagement": stats,
        "media_ratio": round(sum(1 for p in posts if p.get("media")) / len(posts), 2),
        "reply_ratio": round(sum(1 for p in posts if p.get("replying_to_id")) / len(posts), 2),
        "top_hashtags": tags.most_common(10), "top_mentions": mentions.most_common(10),
        "top_posts": top, "receipt": receipt(posts, errors), "errors": errors,
    }, errors


def reactions(target, count=50, since=None, until=None):
    """反応集計: キーワード検索 or 投稿への返信+引用。日付で絞り込み(取得後フィルタ)。"""
    errors = []
    pid = post_id_of(target)
    if pid:
        status, _thread, replies, errors, _c = get_conversation(pid, count)
        quotes, q_errors = get_quotes(pid, count)
        items = replies + quotes
        errors = errors + q_errors
        kind = "post"
    else:
        items, errors, _c = search(target, count)
        kind = "keyword"
    def in_range(p):
        ts = _post_ts(p)
        if ts is None:
            return True
        day = time.strftime("%Y-%m-%d", time.gmtime(ts / 1000))
        return (not since or day >= since) and (not until or day <= until)
    items = sorted([p for p in items if in_range(p)],
                   key=lambda p: _post_ts(p) or 0, reverse=True)
    from collections import Counter
    authors = Counter(p.get("author") for p in items)
    total = {k: sum(v for v in (_num(p.get(k)) for p in items) if v)
             for k in ("likes", "reposts", "replies")}
    return {"kind": kind, "target": target, "since": since, "until": until,
            "items": items, "authors": authors.most_common(20),
            "total_engagement": total,
            "note": "検索索引は関連度順・浅い索引。日付は取得後フィルタで網羅保証なし",
            "receipt": receipt(items, errors), "errors": errors}, errors


def fmt_post(p):
    head = f"@{p['author']} · {p.get('created_at') or ''} · {p['url']}"
    return head + "\n" + (p["text"] or "")


def emit(obj, as_json, text):
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=2))
    else:
        print(text)


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(path, state):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def default_state(kind, key):
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "state")
    return os.path.normpath(os.path.join(base, f"watch-{kind}-{key}.json"))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Atria X Bridge - X読み取りブリッジ (PCなし・ログインなし・読み取り専用)")
    ap.add_argument("--no-cache", action="store_true", help="キャッシュを使わない")
    ap.add_argument("--cache-ttl", type=int, help="キャッシュ有効秒数 (既定60)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("thread", "replies"):
        p = sub.add_parser(name)
        p.add_argument("target", help="投稿URLまたはID")
        p.add_argument("--json", action="store_true")
        p.add_argument("--count", type=int, default=50)
        p.add_argument("--cursor", help="ページネーション用カーソル (next_cursor)")
        if name == "replies":
            p.add_argument("--since", help="このIDより新しい返信だけ出す")

    p = sub.add_parser("profile")
    p.add_argument("handle", help="@handle または handle")
    p.add_argument("--account", help="--handle の別名指定")
    p.add_argument("--json", action="store_true")
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--with-replies", action="store_true", help="返信含む投稿 (Nitter経路)")

    for name in ("followers", "following", "media", "likes"):
        p = sub.add_parser(name)
        p.add_argument("handle")
        p.add_argument("--json", action="store_true")
        p.add_argument("--count", type=int, default=20)
        p.add_argument("--cursor", help="ページネーション用カーソル (next_cursor)")

    for name in ("status", "quotes"):
        p = sub.add_parser(name)
        p.add_argument("target", help="投稿URLまたはID")
        p.add_argument("--json", action="store_true")
        p.add_argument("--count", type=int, default=20)

    p = sub.add_parser("trends")
    p.add_argument("--json", action="store_true")
    p.add_argument("--count", type=int, default=30)

    p = sub.add_parser("list")
    p.add_argument("list_id", help="公開リストID (数字) またはリストURL")
    p.add_argument("--json", action="store_true")
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--cursor", help="ページネーション用カーソル (next_cursor)")

    p = sub.add_parser("doctor")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument("--json", action="store_true")
    p.add_argument("--count", type=int, default=20)
    p.add_argument("--users", action="store_true", help="ユーザー検索")
    p.add_argument("--cursor", help="ページネーション用カーソル (next_cursor)")

    p = sub.add_parser("watch")
    p.add_argument("kind", choices=["thread", "profile", "search"])
    p.add_argument("target", help="投稿URL/ID または @handle")
    p.add_argument("--json", action="store_true")
    p.add_argument("--count", type=int, default=50)
    p.add_argument("--state", help="状態ファイル (省略時は state/ 配下)")

    p = sub.add_parser("batch", help="複数URL/IDを一括取得")
    p.add_argument("targets", nargs="*", help="投稿URL/ID (複数可)")
    p.add_argument("--file", help="1行1URLのファイル")
    p.add_argument("--json", action="store_true")
    p.add_argument("--md", action="store_true", help="Markdown出力")

    p = sub.add_parser("analyze", help="アカウント分析 (反応統計・頻度・話題)")
    p.add_argument("handle")
    p.add_argument("--json", action="store_true")
    p.add_argument("--count", type=int, default=50)

    p = sub.add_parser("reactions", help="キーワード/投稿への反応集計 (日付絞り込み可)")
    p.add_argument("target", help="キーワード または 投稿URL/ID")
    p.add_argument("--json", action="store_true")
    p.add_argument("--count", type=int, default=50)
    p.add_argument("--since", help="YYYY-MM-DD 以降 (取得後フィルタ)")
    p.add_argument("--until", help="YYYY-MM-DD 以前 (取得後フィルタ)")

    sub.add_parser("notifications")
    args = ap.parse_args(argv)
    global CACHE_TTL
    if args.no_cache:
        CACHE_TTL = 0
    elif args.cache_ttl is not None:
        CACHE_TTL = args.cache_ttl

    try:
        if args.cmd == "notifications":
            msg = ("通知はログインなしでは取得できません。"
                   "代替: `watch thread <投稿URL>` で指定投稿への新規返信を、"
                   "`watch profile <@handle>` で指定ハンドルの新規投稿を差分検知してください。")
            print(msg)
            return 3

        if args.cmd in ("thread", "replies"):
            pid = post_id_of(args.target)
            if not pid:
                print(f"投稿URL/IDとして読めません: {args.target}", file=sys.stderr)
                return 2
            status, thread, replies, errors, next_cursor = get_conversation(pid, args.count, getattr(args, 'cursor', None))
            if status is None:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            replies = sorted(replies, key=lambda p: int(p["id"]))
            if args.cmd == "replies" and args.since:
                replies = [r for r in replies if int(r["id"]) > int(args.since)]
            obj = {"status": status, "thread": thread, "replies": replies,
                   "reply_count_reported": status.get("replies"),
                   "next_cursor": next_cursor, "errors": errors}
            if args.cmd == "replies":
                text = "\n\n".join(fmt_post(r) for r in replies) or "(返信なし/取得範囲内では0件)"
                if errors:
                    text += "\n\n[注記] " + " / ".join(errors)
            else:
                parts = ["== スレッド =="] + [fmt_post(p) for p in thread]
                parts += ["\n== 返信 =="] + [fmt_post(r) for r in replies]
                if errors:
                    parts.append("\n[注記] " + " / ".join(errors))
                text = "\n\n".join(parts)
            emit(obj, args.json, text)
            return 0

        if args.cmd == "profile":
            handle = (args.account or args.handle).lstrip("@")
            profile, posts, errors = get_profile(handle, args.count)
            if args.with_replies:
                wr_items, _c, wr_errors = fetch_nitter(f"/{handle}/with_replies")
                if wr_items:
                    posts = wr_items[:args.count]
                else:
                    errors += ["with_replies取得不可: " + " / ".join(wr_errors[:3])]
            if profile is None and not posts:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            obj = {"profile": profile, "posts": posts, "errors": errors}
            lines = []
            if profile:
                lines.append(f"@{profile['handle']} {profile.get('name') or ''} "
                             f"followers={profile.get('followers')} statuses={profile.get('statuses')}")
            lines += [fmt_post(p) for p in posts] or ["(最新投稿は取得不可)"]
            if errors:
                lines.append("\n[注記] " + " / ".join(errors))
            emit(obj, args.json, "\n\n".join(lines))
            return 0 if posts else 3

        if args.cmd in ("followers", "following", "media", "likes"):
            handle = args.handle.lstrip("@")
            items, next_cursor, errors = get_list(handle, args.cmd, args.count, getattr(args, 'cursor', None))
            if not items:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            obj = {"handle": handle, "kind": args.cmd, "items": items, "next_cursor": next_cursor, "errors": errors}
            if args.cmd in ("media", "likes"):
                text = "\n\n".join(fmt_post(p) for p in items)
            else:
                text = "\n".join(
                    f"@{u['handle']} {u.get('name') or ''} followers={u.get('followers')} "
                    f"statuses={u.get('statuses')}" for u in items)
            emit(obj, args.json, text)
            return 0

        if args.cmd == "search":
            items, errors, next_cursor = search(args.query, args.count, args.users, getattr(args, 'cursor', None))
            if not items:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            obj = {"query": args.query, "users": args.users, "items": items, "next_cursor": next_cursor, "errors": errors}
            if args.users:
                text = "\n".join(f"@{u['handle']} {u.get('name') or ''}" for u in items)
            else:
                text = "\n\n".join(fmt_post(p) for p in items)
            emit(obj, args.json, text)
            return 0


        if args.cmd in ("status", "quotes"):
            pid = post_id_of(args.target)
            if not pid:
                print(f"投稿URL/IDとして読めません: {args.target}", file=sys.stderr)
                return 2
            if args.cmd == "status":
                post, errors = get_status(pid)
                if post is None:
                    print("取得不可: " + " / ".join(errors), file=sys.stderr)
                    return 3
                text = fmt_post(post)
                if post.get("media"):
                    text += "\n[メディア] " + " ".join(
                        m["url"] for m in post["media"] if m.get("url"))
                if post.get("quote"):
                    text += "\n[引用元] " + fmt_post(post["quote"])
                emit({"status": post, "receipt": receipt([post], errors), "errors": errors}, args.json, text)
                return 0
            items, errors = get_quotes(pid, args.count)
            if not items:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            emit({"id": pid, "items": items, "errors": errors}, args.json,
                 "\n\n".join(fmt_post(p) for p in items))
            return 0

        if args.cmd == "trends":
            trends, errors = get_trends()
            if not trends:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            trends = trends[:args.count]
            emit({"trends": trends, "note": "地域指定不可 (JP指定でもUS中心、2026-12-16実測)",
                  "errors": errors}, args.json,
                 "\n".join(f"{t.get('name')}  ({t.get('context') or ''})" for t in trends))
            return 0

        if args.cmd == "list":
            m = re.search(r"lists/(\d+)", args.list_id) or re.fullmatch(r"(\d+)", args.list_id.strip())
            if not m:
                print(f"リストID/URLとして読めません: {args.list_id}", file=sys.stderr)
                return 2
            items, next_cursor, errors = get_list_timeline(m.group(1), args.count, args.cursor)
            if not items:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            emit({"list_id": m.group(1), "items": items, "next_cursor": next_cursor,
                  "errors": errors}, args.json,
                 "\n\n".join(fmt_post(p) for p in items))
            return 0

        if args.cmd == "doctor":
            rows, _errors = doctor()
            emit({"routes": rows}, args.json,
                 "\n".join(f"{'OK ' if r['ok'] else 'NG '} {r['route']}: HTTP {r['http']}"
                            + (f" code={r['code']}" if r.get('code') else "")
                            + (f" {r['error']}" if r.get('error') else "") for r in rows))
            return 0 if any(r["ok"] for r in rows) else 3

        if args.cmd == "batch":
            targets = list(args.targets)
            if args.file:
                with open(args.file, encoding="utf-8") as f:
                    targets += [ln.strip() for ln in f if ln.strip()]
            if not targets:
                print("対象URL/IDがありません", file=sys.stderr)
                return 2
            rows, ok_posts = [], []
            for t in targets:
                pid = post_id_of(t)
                if not pid:
                    rows.append({"target": t, "ok": False, "error": "URL/IDとして読めない"})
                    continue
                post, errors = get_status(pid)
                rows.append({"target": t, "ok": post is not None, "post": post,
                             "errors": errors})
                if post:
                    ok_posts.append(post)
            obj = {"items": rows, "receipt": receipt(ok_posts, [])}
            if args.md:
                text = "\n\n".join(
                    f"### @{r['post']['author']} ({r['post']['url']})\n\n{r['post']['text']}"
                    if r["ok"] else f"### {r['target']}\n\n(取得不可)" for r in rows)
            else:
                text = "\n\n".join(fmt_post(r["post"]) if r["ok"]
                                     else f"{r['target']}: 取得不可" for r in rows)
            emit(obj, args.json, text)
            return 0 if ok_posts else 3

        if args.cmd == "analyze":
            handle = args.handle.lstrip("@")
            result, errors = analyze_account(handle, args.count)
            if result is None:
                print("取得不可: " + " / ".join(errors), file=sys.stderr)
                return 3
            eng = result["engagement"]
            lines = [f"@{handle} 分析: 直近{result['sample_posts']}件 "
                     f"({result['span_days']}日, {result['posts_per_day']}件/日)",
                     "反応平均: " + ", ".join(
                         f"{k}={v['avg']}(中央値{v['median']},最大{v['max']})"
                         for k, v in eng.items() if v["avg"] is not None),
                     f"メディア付き率={result['media_ratio']} 返信率={result['reply_ratio']}",
                     "ハッシュタグ: " + ", ".join(f"#{t}({n})" for t, n in result["top_hashtags"]),
                     "メンション: " + ", ".join(f"@{t}({n})" for t, n in result["top_mentions"]),
                     "\n== 反応上位 =="] + [fmt_post(p) for p in result["top_posts"]]
            emit(result, args.json, "\n".join(lines))
            return 0

        if args.cmd == "reactions":
            result, errors = reactions(args.target, args.count, args.since, args.until)
            if not result["items"]:
                print("取得不可/0件: " + " / ".join(errors), file=sys.stderr)
                return 3
            lines = [f"反応 {len(result['items'])}件 ({result['kind']}: {args.target})",
                     "合計反応: " + ", ".join(f"{k}={int(v)}" for k, v in result["total_engagement"].items()),
                     "主な投稿者: " + ", ".join(f"@{a}({n})" for a, n in result["authors"][:10]),
                     "[" + result["note"] + "]", ""]
            lines += [fmt_post(p) for p in result["items"]]
            emit(result, args.json, "\n\n".join(lines))
            return 0

        if args.cmd == "watch":
            if args.kind == "thread":
                pid = post_id_of(args.target)
                if not pid:
                    print(f"投稿URL/IDとして読めません: {args.target}", file=sys.stderr)
                    return 2
                state_path = args.state or default_state("thread", pid)
                status, _thread, replies, errors, _cursor = get_conversation(pid, args.count)
                if status is None:
                    print("取得不可: " + " / ".join(errors), file=sys.stderr)
                    return 3
                items = sorted(replies, key=lambda p: int(p["id"]))
                key = f"thread:{pid}"
            elif args.kind == "search":
                state_path = args.state or default_state(
                    "search", hashlib.sha256(args.target.encode()).hexdigest()[:12])
                items, errors, _c = search(args.target, args.count)
                if not items:
                    print("取得不可: " + " / ".join(errors), file=sys.stderr)
                    return 3
                items = sorted(items, key=lambda p: int(p["id"]))
                key = f"search:{args.target}"
            else:
                handle = args.target.lstrip("@")
                state_path = args.state or default_state("profile", handle.lower())
                _profile, posts, errors = get_profile(handle, args.count)
                if not posts:
                    print("取得不可: " + " / ".join(errors), file=sys.stderr)
                    return 3
                items = sorted(posts, key=lambda p: int(p["id"]))
                key = f"profile:{handle.lower()}"
            state = load_state(state_path)
            seen = set(state.get(key, {}).get("seen_ids", []))
            first = key not in state
            new = [p for p in items if p["id"] not in seen]
            state[key] = {"seen_ids": sorted(seen | {p["id"] for p in items},
                                             key=lambda x: int(x))[-500:]}
            save_state(state_path, state)
            obj = {"key": key, "first_run": first, "new": new,
                   "total_seen": len(state[key]["seen_ids"]), "errors": errors}
            if first:
                text = f"初回記録: {len(items)}件を既読として記録しました (新規扱いしません)"
            elif new:
                text = "\n\n".join(fmt_post(p) for p in new)
            else:
                text = "(新規なし)"
            emit(obj, args.json, text)
            return 0 if (new and not first) else 10
    except RouteError as e:
        if e.status == 429:
            print(f"レート制限のため停止: {e}", file=sys.stderr)
            return 4
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
