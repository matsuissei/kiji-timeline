const $ = (id) => document.getElementById(id);
const feed = $("feed"), status = $("status"), pill = $("new-pill");
const state = { seed: "", after: "", before: 0, site: 0, loading: false, done: false, gen: 0, siteCount: 0 };

async function api(path, method = "GET", body) {
  if (window.pagesApi) return window.pagesApi(path, method, body);
  let res;
  try {
    res = await fetch(path, { method, headers: { "X-App": "1" }, body: body && JSON.stringify(body) });
  } catch {
    throw new Error("アプリのサーバーに接続できません。起動しているか確認してください");
  }
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function when(text) {
  if (!/^\d{4}-\d\d-\d\dT|^\w{3}, \d/.test(text)) return text;
  const d = new Date(text);
  return isNaN(d) ? text : d.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function image(src, cls) {
  const img = el("img", cls);
  img.alt = "";
  img.loading = "lazy";
  img.onerror = () => img.remove();
  img.src = src;
  return img;
}

function fill(post, a) {
  const from = a.source || a.site_title;
  let hue = 0;
  for (const c of from) hue = (hue * 31 + c.codePointAt(0)) % 360;
  const avatar = el("div", "avatar", [...from][0]);
  avatar.style.background = `hsl(${hue} 45% 38%)`;
  avatar.setAttribute("aria-hidden", "true");

  const body = el("div"), meta = el("div", "meta"), text = el("div", "text"), words = el("div");
  meta.append(el("b", "", from), el("span", "", when(a.time || "")));
  words.append(el("div", "title", a.title));
  if (a.summary) words.append(el("div", "summary", a.summary));
  text.append(words);
  if (a.image && !a.big) text.append(image(a.image, "thumb"));
  body.append(meta, text);
  if (a.image && a.big) body.append(image(a.image, "photo"));
  post.replaceChildren(avatar, body);
}

// 画面に近づいた記事だけ、大きい画像と概要を取りに行く。
// ブラウザの同時接続数には上限があるので、続きの読み込みをふさがないよう3件ずつにする。
let waiting = [], active = 0;

function pump() {
  while (active < 3 && waiting.length) {
    const post = waiting.shift();
    if (post.getBoundingClientRect().bottom < 0) { enricher.observe(post); continue; } // 通り過ぎた記事は後回し
    active++;
    api(`/api/articles/${post.dataset.id}/enrich`, "POST").then((a) => {
      // 読んでいる途中で位置がずれないよう、表示済みの記事は差し替えない
      if (scrollY < 50 || post.getBoundingClientRect().top > innerHeight) fill(post, a);
    }).catch(() => {}).finally(() => { active--; pump(); });
  }
}

const enricher = new IntersectionObserver((entries) => {
  for (const { isIntersecting, target } of entries) {
    if (!isIntersecting) continue;
    enricher.unobserve(target);
    waiting.push(target);
  }
  pump();
}, { rootMargin: "0px 0px 1500px 0px" });

function addPost(a) {
  const post = el("a", a.read ? "post read" : "post");
  post.href = a.url;
  post.target = "_blank";
  post.rel = "noopener noreferrer";
  post.dataset.id = a.id;
  fill(post, a);
  const markRead = () => {
    post.classList.add("read");
    api(`/api/articles/${a.id}/read`, "POST").catch(() => {});
  };
  post.addEventListener("click", markRead);
  post.addEventListener("auxclick", (e) => e.button === 1 && markRead());
  feed.append(post);
  if (!a.enriched) enricher.observe(post);
}

const bottom = new IntersectionObserver((es) => es.at(-1).isIntersecting && loadMore(), { rootMargin: "0px 0px 800px 0px" });

async function loadMore() {
  if (state.loading || state.done) return;
  state.loading = true;
  const gen = state.gen;
  try {
    const q = new URLSearchParams({ seed: state.seed, after: state.after, site: state.site, before: state.before });
    const data = await api(`/api/timeline?${q}`);
    if (gen !== state.gen) return;
    data.articles.forEach(addPost);
    state.after = data.next || "";
    state.done = !data.next;
    if (!state.done) status.textContent = "";
    else if (feed.children.length) status.textContent = "すべて表示しました。シャッフルすると順番が変わります。";
    else status.textContent = state.siteCount
      ? "表示できる記事がまだありません。「今すぐ記事を更新」を試してください。"
      : "まだサイトがありません。ニュースの一覧ページのURLを追加すると、ここに記事が流れます。";
  } catch (e) {
    if (gen !== state.gen) return;
    state.done = true;
    status.textContent = e.message;
  } finally {
    if (gen === state.gen) {
      state.loading = false;
      // 監視は出入りの変化にしか反応しないため、毎回付け直して今の位置を判定し直す
      bottom.unobserve($("sentinel"));
      if (!state.done) bottom.observe($("sentinel"));
    }
  }
}

async function reset() {
  enricher.disconnect();
  waiting = [];
  Object.assign(state, { gen: state.gen + 1, seed: Math.random().toString(36).slice(2), after: "", loading: false, done: false });
  const gen = state.gen;
  feed.replaceChildren();
  status.textContent = "";
  pill.hidden = true;
  scrollTo(0, 0);
  try {
    state.before = (await api("/api/sites")).now;
  } catch (e) {
    status.textContent = e.message;
    return;
  }
  if (gen !== state.gen) return;
  await updateSites();
  if (gen === state.gen) loadMore();
}

function siteRow(id, name, info, error) {
  const li = el("li"), pick = el("button", "pick");
  pick.type = "button";
  pick.setAttribute("aria-pressed", String(state.site === id));
  pick.append(el("span", "name", name), el("span", "info", info));
  if (error) pick.append(el("span", "site-err", `更新できませんでした: ${error}`));
  pick.onclick = () => { state.site = id; $("sites-panel").classList.remove("open"); reset(); };
  li.append(pick);
  return li;
}

async function updateSites() {
  const { sites, new: fresh } = await api(`/api/sites?since=${state.before || ""}`);
  state.siteCount = sites.length;
  if (!sites.some((s) => s.id === state.site)) state.site = 0;
  const rows = sites.map((s) => {
    const li = siteRow(s.id, s.title, `${new URL(s.url).hostname}・${s.count}件`, s.error);
    const del = el("button", "del", "削除");
    del.type = "button";
    del.setAttribute("aria-label", `${s.title}を削除`);
    del.onclick = async () => {
      if (!confirm(`「${s.title}」を削除しますか?\n取得済みの記事も消えます。`)) return;
      try {
        const r = await api(`/api/sites/${s.id}`, "DELETE");
        if (r.message) return message(r.message);
      } catch (e) { return message(e.message, true); }
      reset();
    };
    li.append(del);
    return li;
  });
  if (sites.length > 1) rows.unshift(siteRow(0, "すべてのサイト", `${sites.length}サイト`));
  $("sites").replaceChildren(...rows);
  $("refresh").hidden = !sites.length;
  pill.hidden = !fresh;
  pill.textContent = `新しい記事が${fresh}件あります`;
}

function message(text, isError) {
  $("add-msg").textContent = text;
  $("add-msg").className = isError ? "err" : "";
}

$("add").onsubmit = async (e) => {
  e.preventDefault();
  const button = e.target.querySelector("button");
  button.disabled = true;
  message("記事を探しています…");
  try {
    const r = await api("/api/sites", "POST", { url: $("url").value });
    message(r.message || `${r.count}件の記事を追加しました`);
    $("url").value = "";
    state.site = 0;
    reset();
  } catch (err) {
    message(err.message, true);
  } finally {
    button.disabled = false;
  }
};

$("refresh").onclick = async (e) => {
  e.target.disabled = true;
  e.target.textContent = "更新しています…";
  try { await api("/api/refresh", "POST"); await updateSites(); } catch (err) { message(err.message, true); }
  e.target.disabled = false;
  e.target.textContent = "今すぐ記事を更新";
};

$("shuffle").onclick = reset;
pill.onclick = reset;
$("open-sites").onclick = () => $("sites-panel").classList.add("open");
$("close-sites").onclick = () => $("sites-panel").classList.remove("open");
setInterval(() => state.before && updateSites().catch(() => {}), 60000);
reset();
