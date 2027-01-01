# 記事タイムライン

登録したサイトの記事を、ランダムな順番でタイムラインに流すローカルアプリです。
Python 3.9以上があれば動きます(追加インストール不要)。

## 起動
`start.command` をダブルクリックするか、`python3 app.py` を実行すると http://localhost:8765 が開きます。

## 仕組み
- `app.py`: サーバー、記事の取得、30分ごとの自動更新、保存(`data.db`)
- `extract.py`: 一覧ページ / RSS から記事を見つける処理
- `static/`: 画面
- テスト: `python3 -m unittest discover tests`

取得するのは見出し・時刻・画像のURL・共有用の概要だけで、本文は保存しません。
各サイトの robots.txt に従い、同じサイトへのアクセスは間隔を空けます。
一覧から消えた記事は7日後に削除します。
ログインが必要なページや、JavaScriptで一覧を描画するページは、RSSがなければ読み取れません。

## スマホ版(GitHub Pages)
`.github/workflows/pages.yml` が約30分ごとに `pages/build.py` を実行し、暗号化した記事データをPagesに公開します。
- Secrets: `SITE_PASSWORD`(閲覧用パスワード、12文字以上)、`INITIAL_SITES`(最初の登録サイト、改行区切り)
- 登録サイトの一覧は `sites.enc` に暗号化して保存します。
- 画面からのサイト追加・削除は、暗号化した依頼をIssueで送って反映します。
