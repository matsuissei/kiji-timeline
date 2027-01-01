// GitHub Pages版: サーバーの代わりに、暗号化された data.bin をブラウザ内で復号して使う。
{
  const repo = document.currentScript.dataset.repo;
  const PASS = "kiji-password", READ = "kiji-read";
  const RELOAD_MS = 5 * 60 * 1000;
  let password = localStorage.getItem(PASS) || "", data = null, loading = null, loadedAt = 0, lastSalt = "";
  let order = { key: "", list: [] };
  const read = new Set(JSON.parse(localStorage.getItem(READ) || "[]"));

  async function key(salt) {
    const raw = await crypto.subtle.importKey("raw", new TextEncoder().encode(password), "PBKDF2", false, ["deriveKey"]);
    return crypto.subtle.deriveKey({ name: "PBKDF2", hash: "SHA-256", salt, iterations: 600000 }, raw,
      { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
  }
  const pipe = async (bytes, stream) =>
    new Uint8Array(await new Response(new Blob([bytes]).stream().pipeThrough(stream)).arrayBuffer());

  async function unseal(b) {
    const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: b.slice(16, 28) }, await key(b.slice(0, 16)), b.slice(28));
    return JSON.parse(new TextDecoder().decode(await pipe(plain, new DecompressionStream("gzip"))));
  }

  async function seal(value) {
    const salt = crypto.getRandomValues(new Uint8Array(16)), iv = crypto.getRandomValues(new Uint8Array(12));
    const zipped = await pipe(new TextEncoder().encode(JSON.stringify(value)), new CompressionStream("gzip"));
    const body = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await key(salt), zipped));
    return btoa(String.fromCharCode(...salt, ...iv, ...body)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function askPassword(error) {
    return new Promise((resolve) => {
      const form = document.createElement("form");
      form.className = "lock";
      form.innerHTML = `<div><h2>記事タイムライン</h2><label for="pw">パスワード</label>
        <div class="row"><input id="pw" type="password" autocomplete="current-password" required>
        <button class="primary" type="submit">開く</button></div><p class="site-err" role="alert"></p></div>`;
      form.querySelector("p").textContent = error;
      form.onsubmit = (e) => {
        e.preventDefault();
        password = form.querySelector("input").value;
        form.remove();
        resolve();
      };
      document.body.append(form);
      form.querySelector("input").focus();
    });
  }

  async function load() {
    const res = await fetch("data.bin", { cache: "no-cache" });
    if (!res.ok) throw new Error("記事データを読み込めませんでした。少し待ってから開き直してください");
    const bytes = new Uint8Array(await res.arrayBuffer());
    loadedAt = Date.now();
    const salt = String(bytes.slice(0, 16));
    if (data && salt === lastSalt) return;
    let error = "";
    for (;;) {
      if (!password) await askPassword(error);
      try {
        data = await unseal(bytes);
        break;
      } catch {
        password = "";
        error = "パスワードが違います";
      }
    }
    localStorage.setItem(PASS, password);
    lastSalt = salt;
    order = { key: "", list: [] };
  }

  function fresh(maxAge) {
    if (data && Date.now() - loadedAt < maxAge) return Promise.resolve();
    return loading ??= load().catch((e) => {
      if (!data) throw e instanceof TypeError ? new Error("通信できませんでした。電波の状態を確認してください") : e;
    }).finally(() => { loading = null; });
  }

  function hash(text) {
    let h = 2166136261;
    for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
    h = Math.imul(h ^ (h >>> 16), 2246822507);
    return (h ^ (h >>> 13)) >>> 0;
  }

  function timeline(q) {
    const site = Number(q.get("site")), id = `${q.get("seed")}|${site}|${q.get("before")}`;
    if (order.key !== id) {
      const unique = new Map();
      for (const a of data.articles)
        if ((!site || a.site_id === site) && a.first_seen <= Number(q.get("before"))) unique.set(a.url, a);
      const list = [...unique.values()].map((a) => [hash(q.get("seed") + a.url), a]).sort((x, y) => x[0] - y[0]);
      order = { key: id, list: list.map((x) => x[1]) };
    }
    const from = Number(q.get("after")) || 0, to = from + 20;
    return {
      articles: order.list.slice(from, to).map((a) => ({ ...a, enriched: 1, read: read.has(a.url) })),
      next: to < order.list.length ? String(to) : null,
    };
  }

  // サイトの追加・削除は、暗号化した依頼をIssueとして送る。自動処理が読み取って反映する。
  async function request(action, url) {
    const tab = window.open("", "_blank"); // タップ直後に開かないとスマホでブロックされる
    const body = await seal({ action, url });
    const link = `https://github.com/${repo}/issues/new?` + new URLSearchParams({ title: "サイトの変更", body });
    if (tab) { tab.opener = null; tab.location.href = link; } else location.href = link;
    return { message: "開いたGitHubの画面で、そのまま送信ボタンを押してください。数分後に反映されます" };
  }

  window.pagesApi = async (path, method, body) => {
    const u = new URL(path, location.origin);
    if (method === "POST" && u.pathname === "/api/sites") {
      let url = body.url.trim();
      if (!url.includes("://")) url = "https://" + url;
      if (!/^https?:\/\/[^/]+\.[^/]+/.test(url) || !URL.canParse(url)) throw new Error("URLの形式が正しくありません");
      if (data.sites.some((s) => s.url === new URL(url).href)) throw new Error("このサイトは登録済みです");
      return request("add", url);
    }
    const id = Number(u.pathname.split("/")[3]);
    if (method === "DELETE") return request("remove", data.sites.find((s) => s.id === id).url);
    if (u.pathname.endsWith("/read")) {
      read.add(data.articles.find((a) => a.id === id)?.url);
      localStorage.setItem(READ, JSON.stringify([...read].slice(-3000)));
      return {};
    }
    if (u.pathname === "/api/refresh") { await fresh(0); return {}; }
    if (u.pathname === "/api/sites") {
      await fresh(RELOAD_MS);
      const since = Number(u.searchParams.get("since")) || data.now;
      return {
        now: data.now,
        new: new Set(data.articles.filter((a) => a.first_seen > since).map((a) => a.url)).size,
        sites: data.sites.map((s) => ({ ...s, count: data.articles.filter((a) => a.site_id === s.id).length })),
      };
    }
    return timeline(u.searchParams);
  };
}
