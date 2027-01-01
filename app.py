#!/usr/bin/env python3
"""記事タイムライン: 登録したサイトの記事をランダムに流すローカルアプリ(標準ライブラリのみ)。"""
import argparse
import hashlib
import ipaddress
import json
import os
import re
import socket
import sqlite3
import ssl
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from urllib.robotparser import RobotFileParser

import extract

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "data.db")
UA = "KijiTimeline/1.0 (personal feed reader)"
REFRESH_SEC = 30 * 60      # 自動更新の間隔
KEEP_SEC = 7 * 86400       # 一覧から消えた記事を残しておく期間
PAGE_SIZE = 20
MAX_BYTES = 8 * 1024 * 1024
HOST_INTERVAL = 0.5        # 同じサイトへの連続アクセスの間隔


class AppError(Exception):
    """画面にそのまま表示できるエラー。"""


# ---------- DB ----------
def db():
    con = sqlite3.connect(DB, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def run(sql, args=()):
    con = db()
    try:
        with con:
            cur = con.execute(sql, args)
            return cur.fetchall() if cur.description else cur
    finally:
        con.close()


def init_db():
    con = db()
    con.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS sites(
      id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE NOT NULL, title TEXT NOT NULL,
      fetched REAL DEFAULT 0, error TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS articles(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      site_id INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
      url TEXT NOT NULL, title TEXT NOT NULL, source TEXT, time TEXT, image TEXT, summary TEXT,
      big INTEGER DEFAULT 0, enriched INTEGER DEFAULT 0, read INTEGER DEFAULT 0,
      first_seen REAL, last_seen REAL, UNIQUE(site_id, url));
    """)
    con.close()


# ---------- 取得 ----------
def check_public(url):
    """ページ内のリンク経由で、社内・自宅ネットワークの機器へアクセスしないようにする。"""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise AppError("http / https のURLを入力してください")
    try:
        infos = socket.getaddrinfo(p.hostname, None)
    except (OSError, UnicodeError):
        raise AppError("サイトが見つかりません。URLを確認してください")
    if any(not ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos):
        raise AppError("ローカルネットワーク内のURLは登録できません")


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def make_opener():
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats()["x509_ca"] and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return urllib.request.build_opener(SafeRedirect, urllib.request.HTTPSHandler(context=ctx))


OPENER = make_opener()
_host_guard = threading.Lock()
_host_next = {}
_robots = {}


def wait_turn(host):
    with _host_guard:
        at = max(time.time(), _host_next.get(host, 0))
        _host_next[host] = at + HOST_INTERVAL
    time.sleep(max(0, at - time.time()))


def http_get(url):
    check_public(url)
    wait_turn(urlsplit(url).hostname)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "text/html,application/rss+xml,application/xml;q=0.9,*/*;q=0.5",
        "Accept-Language": "ja,en;q=0.5", "Accept-Encoding": "gzip"})
    with OPENER.open(req, timeout=15) as r:
        body = r.read(MAX_BYTES)
        if r.headers.get("Content-Encoding") == "gzip":
            body = zlib.decompressobj(31).decompress(body, MAX_BYTES)
        return body, r.headers.get_content_charset(), r.geturl()


def decode(body, charset):
    m = re.search(rb"""(?:charset|encoding)=["']?([\w-]+)""", body[:3000])
    for enc in (charset, m and m.group(1).decode(), "utf-8", "cp932", "euc-jp"):
        try:
            if enc:
                return body.decode("cp932" if enc.lower() in ("shift_jis", "x-sjis", "sjis") else enc)
        except (LookupError, UnicodeDecodeError):
            pass
    return body.decode("utf-8", "replace")


def allowed(url):
    p = urlsplit(url)
    origin = f"{p.scheme}://{p.netloc}"
    cached = _robots.get(origin)
    if not cached or cached[0] < time.time():
        rp = RobotFileParser()
        try:
            body, cs, _ = http_get(origin + "/robots.txt")
            rp.parse(decode(body, cs).splitlines())
        except urllib.error.HTTPError as e:
            rp.allow_all = e.code < 500
            rp.disallow_all = e.code >= 500
        cached = _robots[origin] = (time.time() + 6 * 3600, rp)
    return cached[1].can_fetch(UA, url)


def fetch(url):
    try:
        if not allowed(url):
            raise AppError("このサイトは自動取得を許可していません(robots.txt)")
        body, cs, final = http_get(url)
        return decode(body, cs), final
    except AppError:
        raise
    except urllib.error.HTTPError as e:
        raise AppError(f"サイトがエラーを返しました(HTTP {e.code})")
    except (OSError, ValueError, zlib.error, EOFError) as e:
        raise AppError(f"サイトに接続できませんでした({type(e).__name__})")


def load_site(url):
    """URL -> (タイトル, 記事一覧)。HTMLから見つからなければページが案内しているRSSを使う。"""
    text, final = fetch(url)
    host = urlsplit(final).hostname
    try:
        if extract.is_feed(text):
            title, items = extract.extract_feed(text, final)
        else:
            page, items = extract.extract_html(text, final)
            title = extract.clean(page.title)
            if len(items) < 5 and page.feeds and page.feeds[0]:
                try:
                    _, feed_items = extract.extract_feed(*fetch(page.feeds[0]))
                    items = feed_items if len(feed_items) > len(items) else items
                except (AppError, extract.ET.ParseError, ValueError):
                    pass
    except (extract.ET.ParseError, ValueError):
        raise AppError("ページの内容を読み取れませんでした")
    if not items:
        raise AppError("記事の一覧が見つかりませんでした。一覧・ランキングのページかRSSのURLを試してください")
    return title or host, items


def save_articles(site_id, items):
    now = time.time()
    con = db()
    try:
        with con:
            if not con.execute("SELECT 1 FROM sites WHERE id=?", (site_id,)).fetchone():
                return  # 取得中に削除された
            for i in items:
                con.execute("""INSERT INTO articles(site_id,url,title,source,time,image,summary,first_seen,last_seen)
                    VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(site_id,url) DO UPDATE SET title=excluded.title, last_seen=excluded.last_seen""",
                            (site_id, i["url"], i["title"], i["source"], i["time"], i["image"], i["summary"], now, now))
            con.execute("DELETE FROM articles WHERE site_id=? AND last_seen<?", (site_id, now - KEEP_SEC))
            con.execute("UPDATE sites SET fetched=?, error='' WHERE id=?", (now, site_id))
    finally:
        con.close()


def add_site(url):
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    url = extract.normalize_url(url)
    if not url:
        raise AppError("URLの形式が正しくありません")
    if run("SELECT 1 FROM sites WHERE url=?", (url,)):
        raise AppError("このサイトは登録済みです")
    title, items = load_site(url)
    try:
        site_id = run("INSERT INTO sites(url,title) VALUES(?,?)", (url, title)).lastrowid
    except sqlite3.IntegrityError:
        raise AppError("このサイトは登録済みです")
    save_articles(site_id, items)
    return {"id": site_id, "title": title, "count": len(items)}


def refresh_site(row):
    try:
        save_articles(row["id"], load_site(row["url"])[1])
    except Exception as e:
        if not isinstance(e, AppError):
            traceback.print_exc()
        msg = str(e) if isinstance(e, AppError) else "更新中にエラーが発生しました"
        run("UPDATE sites SET error=?, fetched=? WHERE id=?", (msg, time.time(), row["id"]))


def refresh(older_than=0):
    rows = run("SELECT * FROM sites WHERE fetched<=?", (time.time() - older_than,))
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(refresh_site, rows))


def refresher():
    while True:
        try:
            refresh(REFRESH_SEC)
        except Exception:
            traceback.print_exc()
        time.sleep(60)


# ---------- タイムライン ----------
def rank(seed, url):
    return hashlib.sha1(f"{seed}|{url}".encode()).hexdigest()


def timeline(seed, after, site, before):
    """seedごとに決まるランダム順。途中で記事が増減しても、重複や抜けが起きない。"""
    sql = """SELECT a.*, s.title AS site_title FROM articles a JOIN sites s ON s.id=a.site_id
             WHERE a.first_seen<=?"""
    args = [before]
    if site:
        sql += " AND s.id=?"
        args.append(site)
    unique = {r["url"]: r for r in run(sql, args)}
    ranked = sorted(((rank(seed, u), r) for u, r in unique.items()), key=lambda x: x[0])
    rest = [x for x in ranked if x[0] > after]
    chunk = rest[:PAGE_SIZE]
    return {"articles": [article_json(r) for _, r in chunk],
            "next": chunk[-1][0] if len(rest) > PAGE_SIZE else None}


def article_json(r):
    return {k: r[k] for k in ("id", "url", "title", "source", "time", "image", "summary",
                              "big", "enriched", "read", "site_title")}


def enrich(article_id):
    """記事ページが共有用に公開しているOGP(画像・概要)だけを1回取得する。"""
    sql = "SELECT a.*, s.title AS site_title FROM articles a JOIN sites s ON s.id=a.site_id WHERE a.id=?"
    rows = run(sql, (article_id,))
    if not rows:
        raise AppError("記事が見つかりません")
    r = rows[0]
    if not r["enriched"]:
        image = summary = ""
        try:
            text, final = fetch(r["url"])
            meta = extract.parse_page(text, final).meta
            image = extract.normalize_url(meta["og:image"], final) if meta.get("og:image") else ""
            summary = (meta.get("og:description") or meta.get("description") or "")[:200]
        except AppError:
            pass
        run("UPDATE articles SET enriched=1, big=?, image=?, summary=? WHERE id=?",
            (int(bool(image)), image or r["image"], summary or r["summary"], article_id))
        rows = run(sql, (article_id,))
        if not rows:
            raise AppError("記事が見つかりません")
    return article_json(rows[0])


def sites_json(since):
    rows = run("""SELECT s.*, COUNT(a.id) AS count FROM sites s LEFT JOIN articles a ON a.site_id=s.id
                  GROUP BY s.id ORDER BY s.id""")
    new = run("SELECT COUNT(DISTINCT url) AS n FROM articles WHERE first_seen>?", (since,))[0]["n"]
    return {"sites": [dict(r) for r in rows], "new": new, "now": time.time()}


# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    server_version = "KijiTimeline"

    def log_message(self, *a):
        pass

    def send(self, status, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src http: https: data:; "
                         "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        try:
            # 他のWebサイトからこのアプリを操作されないようにする
            port = self.server.server_address[1]
            if self.headers.get("Host") not in (f"localhost:{port}", f"127.0.0.1:{port}"):
                return self.send(403, {"error": "forbidden"})
            if self.command != "GET" and self.headers.get("X-App") != "1":
                return self.send(403, {"error": "forbidden"})
            self.route()
        except AppError as e:
            self.send(400, {"error": str(e)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, KeyError):
            self.send(400, {"error": "リクエストが正しくありません"})
        except Exception:
            traceback.print_exc()
            self.send(500, {"error": "アプリ内でエラーが発生しました"})

    do_GET = do_POST = do_DELETE = handle_request

    def route(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        m, path = self.command, u.path
        static = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        if m == "GET" and path in static:
            name, ctype = static[path]
            with open(os.path.join(HERE, "static", name), "rb") as f:
                return self.send(200, f.read(), ctype + "; charset=utf-8")
        if m == "GET" and path == "/api/timeline":
            return self.send(200, timeline(q.get("seed", ""), q.get("after", ""),
                                           int(q.get("site") or 0), float(q.get("before") or time.time())))
        if m == "GET" and path == "/api/sites":
            return self.send(200, sites_json(float(q.get("since") or time.time())))
        if m == "POST" and path == "/api/sites":
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10000)))
            return self.send(200, add_site(str(body["url"])))
        if m == "POST" and path == "/api/refresh":
            refresh()
            return self.send(200, {"ok": True})
        if hit := re.fullmatch(r"/api/sites/(\d+)", path):
            if m == "DELETE":
                run("DELETE FROM sites WHERE id=?", (int(hit[1]),))
                return self.send(200, {"ok": True})
        if hit := re.fullmatch(r"/api/articles/(\d+)/(enrich|read)", path):
            if m == "POST" and hit[2] == "enrich":
                return self.send(200, enrich(int(hit[1])))
            if m == "POST":
                run("UPDATE articles SET read=1 WHERE url=(SELECT url FROM articles WHERE id=?)", (int(hit[1]),))
                return self.send(200, {"ok": True})
        self.send(404, {"error": "not found"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    url = f"http://localhost:{args.port}"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        print(f"ポート {args.port} は使用中です。すでに起動している場合は {url} を開いてください。")
        if not args.no_browser:
            webbrowser.open(url)
        return
    init_db()
    threading.Thread(target=refresher, daemon=True).start()
    print(f"記事タイムライン: {url}  (Ctrl+C で終了)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
