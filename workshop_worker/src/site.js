// Static website served by the workshop Worker: GitHub login, desktop pairing
// confirmation and a public catalog browser.

export const SITE_HTML = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ok-spa 创意工坊</title>
<link rel="stylesheet" href="/style.css">
<script defer src="/site.js"></script>
</head>
<body>
<header class="topbar"><div class="wrap">
  <a class="brand" href="/"><span class="mark">SP</span> ok-spa 创意工坊</a>
  <div id="account" class="account"></div>
</div></header>
<main class="wrap">
  <section id="pair" class="pair" hidden></section>
  <section class="hero">
    <div>
      <h1>创意工坊</h1>
      <p>浏览玩家分享的插件和战斗轴。在 ok-spa 桌面端的「创意工坊」里可以直接安装插件或下载到打轴。</p>
    </div>
  </section>
  <section class="tools">
    <input id="query" type="search" placeholder="搜索作品名、作者、标签或分享码 SP-123" aria-label="搜索">
    <select id="kind" aria-label="类型">
      <option value="">全部类型</option>
      <option value="plugin">插件</option>
      <option value="axis">战斗轴</option>
    </select>
    <button id="refresh" type="button">刷新</button>
  </section>
  <p id="notice" class="notice" hidden></p>
  <section id="works" class="grid" aria-live="polite"></section>
  <p id="empty" class="empty" hidden>还没有公开作品。</p>
</main>
</body>
</html>
`;

export const SITE_CSS = `:root {
  color-scheme: light dark;
  --bg: #f4f6fb; --surface: #ffffff; --surface-2: #f7f8fc; --border: #e3e6ef;
  --text: #181b25; --muted: #5c6375; --accent: #5b4be0; --accent-soft: #eeeafc;
  --danger: #b42318; --radius: 16px;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #111319; --surface: #1a1d26; --surface-2: #20242f; --border: #2c3140;
    --text: #eceef4; --muted: #a0a7b8; --accent: #8f84ff; --accent-soft: #262244; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.55 "Segoe UI", "Microsoft YaHei UI", "PingFang SC", sans-serif; }
.wrap { max-width: 1080px; margin: 0 auto; padding: 0 20px; }
.topbar { background: var(--surface); border-bottom: 1px solid var(--border); }
.topbar .wrap { display: flex; align-items: center; justify-content: space-between; height: 56px; gap: 12px; }
.brand { display: flex; align-items: center; gap: 10px; color: var(--text); text-decoration: none; font-weight: 700; font-size: 15px; }
.mark { display: inline-grid; place-items: center; width: 28px; height: 28px; border-radius: 9px;
  background: var(--accent); color: #fff; font-size: 12px; font-weight: 800; }
.account { display: flex; align-items: center; gap: 10px; color: var(--muted); font-size: 13px; }
main { padding: 28px 20px 60px; }
.hero { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; margin-bottom: 18px; }
.hero h1 { margin: 0 0 6px; font-size: 28px; letter-spacing: -0.01em; }
.hero p { margin: 0; color: var(--muted); max-width: 640px; }
button, select, input { font: inherit; color: inherit; }
button { cursor: pointer; border: 1px solid var(--border); background: var(--surface); color: var(--text);
  border-radius: 999px; padding: 7px 16px; transition: background .15s, border-color .15s; }
button:hover { background: var(--surface-2); }
button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
button.primary:hover { filter: brightness(1.06); }
button:disabled { opacity: .55; cursor: default; }
.tools { display: flex; gap: 10px; margin-bottom: 14px; flex-wrap: wrap; }
.tools input { flex: 1 1 260px; min-width: 0; border: 1px solid var(--border); background: var(--surface);
  border-radius: 999px; padding: 8px 16px; outline: none; }
.tools input:focus { border-color: var(--accent); }
.tools select { border: 1px solid var(--border); background: var(--surface); border-radius: 999px; padding: 8px 14px; }
.notice { margin: 0 0 14px; padding: 10px 14px; border-radius: 12px; background: var(--accent-soft); color: var(--text); }
.notice.error { background: #fdecea; color: var(--danger); }
@media (prefers-color-scheme: dark) { .notice.error { background: #3a1c1c; color: #ffb4ab; } }
.pair { margin-bottom: 18px; padding: 18px 20px; border-radius: var(--radius); background: var(--surface);
  border: 1px solid var(--accent); box-shadow: 0 8px 24px rgba(60, 50, 160, .12); }
.pair h2 { margin: 0 0 8px; font-size: 17px; }
.pair .code { display: inline-block; margin: 4px 0 8px; padding: 6px 14px; border-radius: 10px;
  background: var(--accent-soft); color: var(--accent); font: 700 22px/1.2 "Cascadia Mono", Consolas, monospace;
  letter-spacing: .14em; }
.pair p { margin: 0 0 12px; color: var(--muted); }
.pair .actions { display: flex; gap: 10px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 14px; }
.card { display: flex; flex-direction: column; gap: 8px; padding: 16px; border-radius: var(--radius);
  background: var(--surface); border: 1px solid var(--border); }
.card h3 { margin: 0; font-size: 16px; line-height: 1.35; }
.card .meta { color: var(--muted); font-size: 12px; display: flex; justify-content: space-between; gap: 8px; }
.card .desc { margin: 0; color: var(--muted); font-size: 13px; min-height: 40px; }
.card .tags { display: flex; flex-wrap: wrap; gap: 6px; }
.tag { font-size: 11px; padding: 2px 8px; border-radius: 999px; background: var(--accent-soft); color: var(--accent); }
.card .foot { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: auto;
  padding-top: 8px; border-top: 1px solid var(--border); color: var(--muted); font-size: 12px; }
.card .foot a { color: var(--accent); text-decoration: none; font-weight: 600; }
.card .foot a:hover { text-decoration: underline; }
.empty { color: var(--muted); text-align: center; padding: 40px 0; }
`;

export const SITE_JS = `'use strict';
const $ = (id) => document.getElementById(id);
const state = { user: null, items: [], loading: false };
const kindNames = { plugin: '插件', axis: '战斗轴' };

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

async function api(path, body) {
  const options = { headers: { 'X-Workshop': '1', 'X-Workshop-Types': '1' }, credentials: 'same-origin' };
  if (body !== undefined) {
    options.method = 'POST';
    options.body = JSON.stringify(body);
    options.headers['Content-Type'] = 'application/json';
  }
  const response = await fetch('/api/v1/' + path, options);
  let data = null;
  try { data = await response.json(); } catch (error) { data = null; }
  if (!response.ok) {
    const error = new Error((data && data.detail) || '请求失败');
    error.status = response.status;
    throw error;
  }
  return data;
}

function notice(text, isError) {
  const box = $('notice');
  box.hidden = !text;
  box.textContent = text || '';
  box.className = isError ? 'notice error' : 'notice';
}

function renderAccount() {
  const box = $('account');
  box.replaceChildren();
  if (state.user) {
    box.append(node('span', '@' + state.user.login));
    const out = node('button', '退出');
    out.type = 'button';
    out.onclick = async () => {
      try { await api('auth/logout', {}); } catch (error) { /* ignore */ }
      state.user = null;
      renderAccount();
      renderPair();
      notice('已退出登录。', false);
    };
    box.append(out);
  } else {
    const login = node('button', '使用 GitHub 登录', 'primary');
    login.type = 'button';
    login.onclick = () => { location.href = '/api/v1/auth/github'; };
    box.append(login);
  }
}

function renderPair() {
  const panel = $('pair');
  const challenge = sessionStorage.getItem('pair');
  panel.replaceChildren();
  panel.hidden = !challenge;
  if (!challenge) return;
  panel.append(
    node('h2', '确认 ok-spa 桌面端登录'),
    node('div', challenge.slice(0, 8).toUpperCase(), 'code'),
    node('p', '请与自己电脑上的 ok-spa 显示的配对码核对。若不是你发起的登录，请取消。'),
  );
  const actions = node('div', '', 'actions');
  const allow = node('button', state.user ? '允许这台设备登录' : '登录 GitHub 后确认', 'primary');
  allow.type = 'button';
  allow.onclick = async () => {
    if (!state.user) { location.href = '/api/v1/auth/github'; return; }
    allow.disabled = true;
    try {
      await api('auth/pair', { challenge });
      sessionStorage.removeItem('pair');
      renderPair();
      notice('已授权，请回到 ok-spa。', false);
    } catch (error) {
      notice(error.message || '授权失败', true);
      allow.disabled = false;
    }
  };
  const cancel = node('button', '取消');
  cancel.type = 'button';
  cancel.onclick = () => { sessionStorage.removeItem('pair'); renderPair(); };
  actions.append(allow, cancel);
  panel.append(actions);
}

function renderWorks() {
  const grid = $('works');
  grid.replaceChildren();
  const query = $('query').value.trim().toLowerCase();
  const kind = $('kind').value;
  const terms = query.split(/\\s+/).filter(Boolean);
  const visible = state.items.filter((work) => {
    if (kind && work.kind !== kind) return false;
    const haystack = [work.title, work.description, work.category, work.slug, '@' + work.author,
      'SP-' + work.id, ...(work.tags || [])].join(' ').toLowerCase();
    return terms.every((term) => haystack.includes(term.replace(/^#/, '')));
  });
  $('empty').hidden = visible.length > 0 || state.loading;
  if (!state.loading && !visible.length && state.items.length) $('empty').textContent = '没有匹配的作品。';
  for (const work of visible) {
    const card = node('article', '', 'card');
    card.append(node('h3', work.title));
    const meta = node('div', '', 'meta');
    meta.append(node('span', '@' + work.author + ' · ' + (work.category || kindNames[work.kind] || work.kind)));
    meta.append(node('span', 'SP-' + work.id));
    card.append(meta);
    const tags = node('div', '', 'tags');
    for (const tag of (work.tags || []).slice(0, 4)) tags.append(node('span', '#' + tag, 'tag'));
    if (tags.childElementCount) card.append(tags);
    card.append(node('p', work.description || '', 'desc'));
    const foot = node('div', '', 'foot');
    foot.append(node('span', '下载 ' + (work.downloads || 0) + ' · 点赞 ' + (work.likes || 0)));
    const link = node('a', work.kind === 'axis' ? '下载轴文件' : '下载插件包');
    link.href = '/api/v1/download/' + work.revision;
    foot.append(link);
    card.append(foot);
    grid.append(card);
  }
}

async function loadWorks() {
  state.loading = true;
  renderWorks();
  try {
    const data = await api('works?tab=all&limit=150');
    state.items = Array.isArray(data.items) ? data.items : [];
    state.loading = false;
    renderWorks();
  } catch (error) {
    state.loading = false;
    renderWorks();
    notice('加载目录失败：' + (error.message || '网络错误'), true);
  }
}

async function loadAccount() {
  try {
    const data = await api('me');
    state.user = data && data.user ? data.user : null;
  } catch (error) {
    state.user = null;
  }
  renderAccount();
  renderPair();
}

function setup() {
  const hash = /^#pair=([a-f0-9]{64})$/.exec(location.hash);
  if (hash) {
    sessionStorage.setItem('pair', hash[1]);
    history.replaceState({}, '', '/');
  }
  const params = new URLSearchParams(location.search);
  if (params.get('login') === 'unconfigured') notice('工坊服务尚未配置 GitHub 登录。', true);
  else if (params.get('login') === 'denied') notice('GitHub 授权未完成，请重试。', true);
  else if (params.get('login') === 'state') notice('登录请求已过期，请重试。', true);
  $('query').addEventListener('input', renderWorks);
  $('kind').addEventListener('change', renderWorks);
  $('refresh').addEventListener('click', () => { notice(''); loadAccount(); loadWorks(); });
  loadAccount();
  loadWorks();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setup);
else setup();
`;
