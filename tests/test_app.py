import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app, extract


class Extract(unittest.TestCase):
    def test_split_image_and_title_links_are_merged(self):
        rows = "".join(
            f'<article><a href="/news/{n}?utm_source=x"><img data-src="/i/{n}.jpg"></a>'
            f'<h3><a href="/news/{n}">これは記事の見出しです その{n}</a></h3></article>' for n in range(100, 105))
        html = f'<nav><a href="/news/999">ナビゲーションの中の長いリンク</a></nav>{rows}<a href="/login">ログインはこちらからどうぞ</a>'
        _, items = extract.extract_html(html, "https://example.com/")
        self.assertEqual(len(items), 5)
        self.assertEqual(items[0]["url"], "https://example.com/news/100")
        self.assertEqual(items[0]["image"], "https://example.com/i/100.jpg")

    def test_link_collection_uses_destination_as_source(self):
        html = "".join(f'<a href="https://www.site{n}.com/p/{n}">よそのサイトの記事の見出し{n}</a>' for n in range(5))
        _, items = extract.extract_html(html + '<a href="https://x.page.link/app">便利なアプリ版もあります!</a>', "https://example.com/")
        self.assertEqual([i["source"] for i in items], [f"site{n}.com" for n in range(5)])

    def test_feeds_and_unsafe_links(self):
        rss = ('<?xml version="1.0"?><rss><channel><title>T</title><item><title>A &amp; B</title><link>https://e.com/1</link>'
               '<description>&lt;p&gt;本文&lt;/p&gt;</description></item>'
               '<item><title>bad</title><link>javascript:alert(1)</link></item></channel></rss>')
        self.assertTrue(extract.is_feed(rss))
        title, items = extract.extract_feed(rss, "https://e.com/rss")
        self.assertEqual((title, len(items), items[0]["title"], items[0]["summary"]), ("T", 1, "A & B", "本文"))


class Timeline(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        app.DB = os.path.join(self.dir.name, "t.db")
        app.init_db()
        self.site = app.run("INSERT INTO sites(url,title) VALUES('https://e.com/','E')").lastrowid
        self.save(range(50))

    def tearDown(self):
        self.dir.cleanup()

    def save(self, ns):
        app.save_articles(self.site, [dict(url=f"https://e.com/{n}", title=f"t{n}", source="", time="",
                                           image="", summary="") for n in ns])

    def walk(self, seed):
        out, after = [], ""
        while after is not None:
            page = app.timeline(seed, after, 0, 9e12)
            out += [a["url"] for a in page["articles"]]
            after = page["next"]
        return out

    def test_every_article_once_in_random_order(self):
        a, b = self.walk("a"), self.walk("b")
        self.assertEqual((len(a), len(set(a))), (50, 50))
        self.assertEqual(set(a), set(b))
        self.assertNotEqual(a, b)
        self.assertEqual(a, self.walk("a"))

    def test_refetch_does_not_duplicate_and_delete_cascades(self):
        self.save(range(40, 60))
        self.assertEqual(len(self.walk("a")), 60)
        app.run("DELETE FROM sites WHERE id=?", (self.site,))
        self.assertEqual(self.walk("a"), [])

    def test_local_network_is_refused(self):
        for u in ("http://127.0.0.1/", "http://192.168.0.1/", "file:///etc/passwd"):
            with self.assertRaises(app.AppError):
                app.check_public(u)


if __name__ == "__main__":
    unittest.main()
