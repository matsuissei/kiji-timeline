"""GitHub Actionsで記事を集め、暗号化した静的サイトを _site/ に作る。

リポジトリもログも公開されるため、サイト名・URL・記事の内容は決して出力しないこと。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
import app
import extract
import vault

SITES = os.path.join(ROOT, "sites.enc")
OUT = os.path.join(ROOT, "_site")
COLS = ("url", "title", "source", "time", "image", "summary", "big", "enriched", "first_seen", "last_seen")
app.KEEP_SEC = 3 * 86400


def load_sites(password):
    if os.path.exists(SITES):
        with open(SITES, "rb") as f:
            try:
                return vault.unseal(password, f.read())
            except Exception:
                sys.exit("sites.enc を復号できません。SITE_PASSWORD を変えた場合は sites.enc を削除し、INITIAL_SITES を設定してください。")
    return [u for u in (extract.normalize_url(x) for x in os.environ.get("INITIAL_SITES", "").split()) if u]


def save_sites(password, sites):
    with open(SITES, "wb") as f:
        f.write(vault.seal(password, sites))


def apply_requests(password, sites, repo):
    """スマホ画面から作られたIssue(暗号化済み)を反映する。リポジトリの持ち主のものだけを扱う。"""
    owner = repo.split("/")[0]
    out = subprocess.run(["gh", "issue", "list", "-R", repo, "--author", owner, "--state", "open", "--limit", "100",
                          "--json", "number,body"], check=True, capture_output=True, text=True).stdout
    handled = []
    for issue in sorted(json.loads(out), key=lambda i: i["number"]):
        try:
            req = vault.unseal_text(password, issue["body"])
            url = extract.normalize_url(req["url"])
            action = req["action"]
        except Exception:
            continue  # このアプリの依頼ではないIssue
        if action == "add" and url and url not in sites:
            sites.append(url)
        elif action == "remove" and url in sites:
            sites.remove(url)
        handled.append(issue["number"])
    return handled


def load_previous(password, url):
    try:
        with urllib.request.urlopen(f"{url}?t={int(time.time())}", timeout=30) as r:
            blob = r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"sites": [], "articles": []}
        raise
    try:
        return vault.unseal(password, blob)
    except Exception:
        return {"sites": [], "articles": []}  # パスワードを変えた直後


def collect(sites, previous):
    titles = {s["url"]: s["title"] for s in previous["sites"]}
    old = {}
    for a in previous["articles"]:
        old.setdefault(a["site_url"], []).append(a)

    def one(url):
        site_id = app.run("INSERT INTO sites(url,title) VALUES(?,?)",
                          (url, titles.get(url) or app.urlsplit(url).hostname)).lastrowid
        for a in old.get(url, []):
            app.run(f"INSERT INTO articles(site_id,{','.join(COLS)}) VALUES(?{',?' * len(COLS)})",
                    (site_id, *(a[c] for c in COLS)))
        try:
            title, items = app.load_site(url)
            app.run("UPDATE sites SET title=? WHERE id=?", (title, site_id))
            app.save_articles(site_id, items)
        except Exception as e:
            msg = str(e) if isinstance(e, app.AppError) else "更新中にエラーが発生しました"
            app.run("UPDATE sites SET error=? WHERE id=?", (msg, site_id))

    def details(row):
        try:
            app.enrich(row["id"])
        except Exception:
            pass  # 画像や概要が取れなくても記事は表示できる

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one, sites))
    with ThreadPoolExecutor(12) as ex:
        list(ex.map(details, app.run("SELECT id FROM articles WHERE enriched=0")))


def export():
    return {
        "now": time.time(),
        "sites": [dict(r) for r in app.run("SELECT id,url,title,error FROM sites ORDER BY id")],
        "articles": [dict(r) for r in app.run(
            f"SELECT a.id,a.site_id,{','.join('a.' + c for c in COLS)},s.title AS site_title,s.url AS site_url "
            "FROM articles a JOIN sites s ON s.id=a.site_id")]}


def write_site(password, data, repo):
    shutil.rmtree(OUT, ignore_errors=True)
    shutil.copytree(os.path.join(ROOT, "static"), OUT)
    shutil.copy(os.path.join(HERE, "pages.js"), OUT)
    path = os.path.join(OUT, "index.html")
    with open(path, encoding="utf-8") as f:
        html = f.read()
    for old, new in (('<script src="app.js">', f'<script src="pages.js" data-repo="{repo}"></script>\n<script src="app.js">'),
                     ('<meta name="referrer"', '<meta name="robots" content="noindex,nofollow">\n<meta name="referrer"'),
                     ("起動中は30分ごとに自動で更新します。", "GitHubが約30分ごとに記事を集めます(混雑時は遅れます)。")):
        if old not in html:
            raise SystemExit(f"index.html に {old} がありません")
        html = html.replace(old, new)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(OUT, "data.bin"), "wb") as f:
        f.write(vault.seal(password, data))


def main():
    password, repo = os.environ.get("SITE_PASSWORD", ""), os.environ["GITHUB_REPOSITORY"]
    if len(password) < 12:
        sys.exit("SITE_PASSWORD に12文字以上のパスワードを設定してください")
    owner, name = repo.split("/")
    before = load_sites(password)
    sites = list(before)
    handled = apply_requests(password, sites, repo) if os.environ.get("GH_TOKEN") else []
    if sites != before or not os.path.exists(SITES):
        save_sites(password, sites)
    with open(os.path.join(ROOT, "handled.txt"), "w") as f:
        f.write("\n".join(map(str, handled)))
    with tempfile.TemporaryDirectory() as tmp:
        app.DB = os.path.join(tmp, "build.db")
        app.init_db()
        url = os.environ.get("PREVIOUS_URL") or f"https://{owner.lower()}.github.io/{name}/data.bin"
        collect(sites, load_previous(password, url))
        data = export()
    write_site(password, data, repo)
    failed = sum(bool(s["error"]) for s in data["sites"])
    print(f"サイト {len(sites)}件(うち取得失敗 {failed}件)、記事 {len(data['articles'])}件")


if __name__ == "__main__":
    main()
