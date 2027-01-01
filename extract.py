"""HTMLの一覧ページ / RSS から記事を取り出す。"""
import re
from collections import defaultdict
from html import unescape
from html.parser import HTMLParser
from statistics import median
from urllib.parse import parse_qsl, urldefrag, urlencode, urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
INLINE = {"b", "em", "strong", "mark", "i", "wbr", "br", "font", "u"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SKIP_TEXT = {"script", "style", "svg", "noscript", "template"}
CHROME = {"nav", "header", "footer"}
NON_ARTICLE = re.compile(
    r"/(tags?|categor(y|ies)|authors?|users?|login|signin|signup|register|help|about|privacy|terms|contact|search|ranking|rss|app)(/|$|\.)", re.I)
TIME_LIKE = re.compile(r"^[\d\s/:.,年月日時分秒前()()月火水木金土日曜\-]+$|^\d+\s*(分|時間|日|週間|か月)前")
TRACKING = re.compile(r"^(utm_|fbclid$|gclid$|yclid$)")


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_url(url, base=""):
    try:
        url = urldefrag(urljoin(base, (url or "").strip()))[0]
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return ""
    except ValueError:
        return ""
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)]
    return urlunsplit((p.scheme, p.netloc.lower(), p.path or "/", urlencode(query), ""))


class PageParser(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.title = ""
        self.meta = {}
        self.feeds = []
        self.links = []
        self.a = None
        self.heading = 0
        self.in_time = False
        self.in_title = False
        self.skip = 0
        self.chrome = 0
        self.article = 0

    def handle_starttag(self, tag, attrs):
        at = {k: v or "" for k, v in attrs}
        if tag in SKIP_TEXT:
            self.skip += 1
        elif tag in ("article", "main"):
            self.article += 1
        elif tag in CHROME and not self.article:
            self.chrome += 1
        elif tag == "title" and not self.skip:
            self.in_title = True
        elif tag == "base" and at.get("href"):
            self.base = urljoin(self.base, at["href"])
        elif tag == "meta":
            key = (at.get("property") or at.get("name") or "").lower()
            if key and at.get("content"):
                self.meta.setdefault(key, clean(at["content"]))
        elif tag == "link" and "alternate" in at.get("rel", "").lower():
            if re.search(r"(rss|atom)\+xml", at.get("type", "")):
                self.feeds.append(normalize_url(at.get("href"), self.base))
        elif tag == "a":
            self._close_link()
            url = normalize_url(at.get("href"), self.base)
            if url and not self.chrome:
                self.a = {"url": url, "chunks": [], "heading": "", "time": "", "image": "", "alt": "", "new": True}
        elif tag == "img" and self.a:
            src = at.get("data-src") or at.get("data-original") or at.get("src") or ""
            if src.startswith("data:"):
                src = at.get("srcset", "").split(" ")[0]
            if src and "favicon" not in src and not self.a["image"]:
                self.a["image"] = normalize_url(src, self.base)
            self.a["alt"] = self.a["alt"] or clean(at.get("alt"))
        if tag in HEADINGS:
            self.heading += 1
        if tag == "time":
            self.in_time = True
        if self.a and tag not in INLINE:
            self.a["new"] = True

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in SKIP_TEXT:
            self.skip = max(0, self.skip - 1)
        elif tag in ("article", "main"):
            self.article = max(0, self.article - 1)
        elif tag in CHROME and not self.article:
            self.chrome = max(0, self.chrome - 1)
        elif tag == "title":
            self.in_title = False
        elif tag == "a":
            self._close_link()
        elif tag == "time":
            self.in_time = False
        if tag in HEADINGS:
            self.heading = max(0, self.heading - 1)
        if self.a and tag not in INLINE:
            self.a["new"] = True

    def handle_data(self, data):
        if self.in_title:
            self.title += data
            return
        if self.skip or not self.a or not data.strip():
            return
        if self.in_time:
            self.a["time"] += data
            return
        if self.heading:
            self.a["heading"] += data
        if self.a["new"] or not self.a["chunks"]:
            self.a["chunks"].append(data)
            self.a["new"] = False
        else:
            self.a["chunks"][-1] += data

    def _close_link(self):
        if self.a:
            self.links.append(self.a)
            self.a = None

    def close(self):
        super().close()
        self._close_link()


def parse_page(html, url):
    p = PageParser(url)
    p.feed(html)
    p.close()
    return p


def _pick(link):
    """リンク内のテキストから (見出し, 見出しの後ろにあるテキスト) を選ぶ。"""
    chunks = [c for c in map(clean, link["chunks"]) if c and not TIME_LIKE.match(c)]
    heading = clean(link["heading"])
    if len(heading) >= 8:
        title = heading
    else:
        title = next((c for c in chunks if len(c) >= 12), "") or max(chunks, key=len, default="")
        if len(title) < 8 and len(link["alt"]) >= 12:
            title = link["alt"]
    after = chunks[chunks.index(title) + 1:] if title in chunks else []
    return title, after


def _shape(url, page_host):
    """同じ型のURL(=同じテンプレートのページ)をまとめるためのキー。"""
    p = urlsplit(url)
    if p.hostname != page_host:
        return "external"
    parts = [s for s in p.path.split("/") if s]
    out = ["*" if re.search(r"\d", s) or len(s) >= 16 else s for s in parts]
    if out:
        out[-1] = "*"
    return "/".join(out) + "?" + ",".join(sorted(k for k, _ in parse_qsl(p.query)))


def extract_html(html, url):
    page = parse_page(html, url)
    host = urlsplit(url).hostname
    own = normalize_url(url)
    found = {}
    for link in page.links:
        u = link["url"]
        path = urlsplit(u).path
        if u == own or path == "/" or NON_ARTICLE.search(path):
            continue
        title, after = _pick(link)
        item = found.setdefault(u, {"url": u, "title": "", "source": "", "time": "", "image": "", "summary": ""})
        # 画像リンクと見出しリンクが分かれているサイトは、同じURL同士を合体させる
        if len(title) >= 10 and not item["title"]:
            item["title"] = title
            if link["time"]:
                item["source"] = next((c for c in after if 2 <= len(c) <= 25), "")
            item["summary"] = next((c for c in after if len(c) >= 40), "")
        item["time"] = item["time"] or clean(link["time"])
        item["image"] = item["image"] or link["image"]

    groups = defaultdict(list)
    for item in found.values():
        if item["title"]:
            groups[_shape(item["url"], host)].append(item)
    score = {k: len(v) * min(median(len(i["title"]) for i in v), 40) for k, v in groups.items() if len(v) >= 3}
    if not score:
        return page, []
    best = max(score, key=score.get)
    keep = {best} if best == "external" else {
        k for k, s in score.items() if k != "external" and s >= score[best] * 0.3}
    if best == "external":  # 他サイトへのリンク集では、リンク先のドメインを配信元として表示する
        for i in groups[best]:
            i["source"] = i["source"] or urlsplit(i["url"]).hostname.removeprefix("www.")
    return page, [i for k, v in groups.items() if k in keep for i in v]


def is_feed(text):
    return bool(re.match(r"\s*(<\?xml[^>]*>\s*)?(<!--.*?-->\s*|<\?.*?\?>\s*)*<(rss|feed|rdf:RDF)\b", text[:5000], re.S))


def strip_tags(text):
    return clean(unescape(re.sub(r"<[^>]+>", " ", unescape(text or ""))))


def extract_feed(text, url):
    if "<!ENTITY" in text:
        raise ValueError("このRSSは読み込めません")
    root = ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text))
    local = lambda el: el.tag.rsplit("}", 1)[-1]
    title, items = "", []
    for el in root.iter():
        if local(el) in ("channel", "feed") and not title:
            title = next((clean(c.text) for c in el if local(c) == "title"), "")
        if local(el) not in ("item", "entry"):
            continue
        d = {}
        link = image = ""
        for c in el:
            name = local(c)
            if name == "link" and c.get("rel", "alternate") == "alternate":
                link = link or c.get("href") or c.text
            elif name in ("thumbnail", "content", "enclosure") and c.get("url"):
                if name == "thumbnail" or "image" in (c.get("type") or c.get("medium") or ""):
                    image = image or c.get("url")
            elif c.text:
                d.setdefault(name, c.text)
        u = normalize_url(link, url)
        t = strip_tags(d.get("title"))
        if u and t:
            items.append({
                "url": u, "title": t, "source": "", "image": normalize_url(image, url) if image else "",
                "time": clean(d.get("pubDate") or d.get("date") or d.get("published") or d.get("updated")),
                "summary": strip_tags(d.get("description") or d.get("summary"))[:200]})
    return title, items
