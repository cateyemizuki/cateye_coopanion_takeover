const wv = window.chrome?.webview;
const postShell = (msg) => { try { wv?.postMessage(msg); } catch { } };

// Strip ?token=... from address bar once cookie is set
if (window.location.search.includes('token=')) {
  history.replaceState(null, '', window.location.pathname + window.location.hash);
}

const $ = (id) => document.getElementById(id);
const titlebarDrag = $('titlebarDrag');
const btnTheme = $('btnTheme');
const btnMin = $('btnMin');
const btnMax = $('btnMax');
const btnClose = $('btnClose');
const iconMax = $('iconMax');
const iconRestore = $('iconRestore');
const titleStatusPill = $('titleStatusPill');
const brandName = $('brandName');
const windowTitle = $('windowTitle');
const btnOpenNativeCoo = $('btnOpenNativeCoo');

const channelSelect = $('channelSelect');
const chatStatus = $('chatStatus');
const btnOlder = $('btnOlder');
const btnTogglePet = $('btnTogglePet');
const chatList = $('chatList');
const composeForm = $('composeForm');
const composeInput = $('composeInput');
const btnSend = $('btnSend');

const dressFrame = $('dressFrame');
const dressPlaceholder = $('dressPlaceholder');
const btnReloadDress = $('btnReloadDress');
const statusGrid = $('statusGrid');
const btnRefreshOverview = $('btnRefreshOverview');
const lightbox = $('lightbox');
const lightboxImg = $('lightboxImg');

const sourceLabel = { incoming: '收到', outgoing: 'MaiBot 已发出', action: '桌面交互' };
const dateFmt = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });

let activeTab = 'chat';
let selectedSession = '';
let view = null;
let historyRows = [];
let displayKey = '';
let draftId = null;
let busy = false;
let sending = false;
let loadedDressUrl = '';
let overview = null;

// --- Native Window Chrome Controls ---
btnMin.addEventListener('click', () => postShell({ type: 'minimize' }));
btnMax.addEventListener('click', () => postShell({ type: 'toggleMaximize' }));
btnClose.addEventListener('click', () => postShell({ type: 'close' }));

titlebarDrag.addEventListener('mousedown', (e) => {
  if (e.button !== 0 || e.detail >= 2) return;
  postShell({ type: 'startDrag' });
});
titlebarDrag.addEventListener('dblclick', (e) => {
  if (e.button !== 0) return;
  postShell({ type: 'toggleMaximize' });
});

for (const zone of document.querySelectorAll('.resize-zone')) {
  zone.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    postShell({ type: 'startResize', edge: zone.dataset.edge });
  });
}

function applyTheme(dark, persistLocal = true) {
  document.body.dataset.theme = dark ? 'dark' : 'light';
  postShell({ type: 'setTheme', dark });
  if (persistLocal) localStorage.setItem('maibot_shell_theme', dark ? 'dark' : 'light');
}
btnTheme.addEventListener('click', () => {
  applyTheme(document.body.dataset.theme !== 'dark', true);
});
const savedTheme = localStorage.getItem('maibot_shell_theme');
if (savedTheme === 'dark' || savedTheme === 'light') applyTheme(savedTheme === 'dark', false);

wv?.addEventListener('message', (e) => {
  const msg = e.data;
  if (!msg || typeof msg !== 'object') return;
  if (msg.type === 'windowState') {
    const maxed = Boolean(msg.maximized);
    document.body.classList.toggle('is-maximized', maxed);
    iconMax.hidden = maxed;
    iconRestore.hidden = !maxed;
    btnMax.title = maxed ? '向下还原' : '最大化';
  } else if (msg.type === 'navigateTab' && typeof msg.hash === 'string') {
    const tab = decodeURIComponent(msg.hash.replace(/^#/, ''));
    if (['chat', 'dress', 'status'].includes(tab)) switchTab(tab);
  }
});
postShell({ type: 'getState' });

// --- Tabs ---
function switchTab(tab) {
  if (!['chat', 'dress', 'status'].includes(tab)) tab = 'chat';
  activeTab = tab;
  for (const btn of document.querySelectorAll('.nav-item')) {
    const on = btn.dataset.tab === tab;
    btn.classList.toggle('is-active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  }
  for (const sec of document.querySelectorAll('.tab-panel')) {
    sec.classList.toggle('is-active', sec.id === 'tab-' + tab);
  }
  if (tab === 'dress') ensureDressFrame(false);
  if (tab === 'status') void refreshOverview();
}

for (const btn of document.querySelectorAll('.nav-item')) {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
}
if (window.location.hash) {
  const initTab = decodeURIComponent(window.location.hash.replace(/^#/, ''));
  if (['chat', 'dress', 'status'].includes(initTab)) switchTab(initTab);
}

// --- Open Native Coo UI (bottom-left button) ---
btnOpenNativeCoo.addEventListener('click', async () => {
  btnOpenNativeCoo.disabled = true;
  try {
    await fetch('/api/open-native-coo', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ path: '' }),
    });
  } finally {
    setTimeout(() => { btnOpenNativeCoo.disabled = false; }, 400);
  }
});

btnTogglePet.addEventListener('click', async () => {
  btnTogglePet.disabled = true;
  try {
    const res = await fetch('/api/toggle-pet-window', { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' });
    const data = await res.json().catch(() => ({}));
    if (data.ok) {
      btnTogglePet.textContent = data.onDesktop ? '隐藏桌宠' : '显示桌宠';
    }
    void refreshOverview();
  } finally {
    setTimeout(() => { btnTogglePet.disabled = false; }, 350);
  }
});

// --- Dress Frame ---
function ensureDressFrame(forceReload) {
  const url = overview?.dressUrl || '';
  if (!url) {
    dressFrame.hidden = true;
    dressPlaceholder.hidden = false;
    dressPlaceholder.textContent = '桌宠渲染服务尚未就绪，稍后会自动连接…';
    return;
  }
  dressPlaceholder.hidden = true;
  dressFrame.hidden = false;
  const uiTheme = document.body.dataset.theme === 'dark' ? 'dark' : 'light';
  const targetUrl = `${url}?appearance=${uiTheme}`;
  if (forceReload || loadedDressUrl !== targetUrl) {
    loadedDressUrl = targetUrl;
    dressFrame.src = forceReload ? `${targetUrl}&r=${Date.now()}` : targetUrl;
  }
}
btnReloadDress.addEventListener('click', () => {
  void refreshOverview().then(() => ensureDressFrame(true));
});

// --- Overview & Status ---
async function refreshOverview() {
  try {
    const res = await fetch('/api/overview');
    if (!res.ok) return;
    overview = await res.json();
    if (!savedTheme && overview.theme) {
      applyTheme(overview.theme === 'dark', false);
    }
    if (overview.displayName) {
      brandName.textContent = overview.displayName;
      const t = `MaiBot · ${overview.displayName}陪伴台`;
      windowTitle.textContent = t;
      postShell({ type: 'setTitle', title: t });
    }
    const ok = overview.mode === 'active' && overview.online && overview.paired;
    titleStatusPill.textContent = overview.mode === 'disabled' ? '接管已停用'
      : !overview.online ? '等待 MaiBot'
      : overview.paired ? '接管中' : '待配对';
    titleStatusPill.classList.toggle('is-warn', !ok);
    if (overview.health) {
      btnTogglePet.textContent = overview.health.ready ? '隐藏桌宠' : '显示桌宠';
    }

    if (activeTab === 'dress') ensureDressFrame(false);
    renderStatusCards();
  } catch { }
}

function renderStatusCards() {
  if (!overview) return;
  const h = overview.health || {};
  const s = overview.shell || {};
  const cards = [
    ['接管状态', overview.mode === 'active' ? (overview.online ? (overview.paired ? '在线 · 已接管' : '在线 · 等待配对') : '离线 · 等待 MaiBot') : '已停用', overview.error || (overview.target ? `目标会话：${overview.target}` : '无错误')],
    ['当前桌宠形象', h.nativeFigure || '加载中', `窗口状态：${h.window || '未知'} · 就绪：${h.ready ? '是' : '否'}`],
    ['作息与思考态', `作息：${h.sleep || 'unknown'}（已同步：${h.sleepApplied ? '是' : '否'}）`, `思考中：${h.thinking ? '是' : '否'}`],
    ['原生桌面壳（方案 A）', `v${s.version || '-'} (${s.source || '-'})`, s.cacheDir || ''],
    ['按需拉取仓库', s.shellRepo || '本地开发模式（未配置远程 GitHub 仓库）', s.error || '纯 JS World 包，按需下载校验 SHA-256'],
    ['装扮服务地址', overview.dressUrl || '未就绪', '修改装扮将实时生效并原子写回 config.json'],
  ];
  statusGrid.replaceChildren(...cards.map(([label, val, sub]) => {
    const card = document.createElement('div');
    card.className = 'stat-card';
    card.innerHTML = `<div class="stat-label"></div><div class="stat-value"></div><div class="stat-sub"></div>`;
    card.children[0].textContent = label;
    card.children[1].textContent = val;
    card.children[2].textContent = sub;
    return card;
  }));
}
btnRefreshOverview.addEventListener('click', () => void refreshOverview());

// --- Chat Sync ---
function updateChatControls() {
  const canSend = view?.mode === 'active' && view.paired && view.active === view.target && !sending;
  composeInput.disabled = !canSend;
  btnSend.disabled = !canSend;
  btnOlder.disabled = busy;
  btnOlder.hidden = !view?.more;
}

function renderMessage(item) {
  const li = document.createElement('li');
  li.className = 'chat-row is-' + item.direction;

  const meta = document.createElement('div');
  meta.className = 'chat-meta';
  const strong = document.createElement('strong');
  strong.textContent = item.action === 'touch' ? 'Coo 桌宠交互'
    : item.origin === 'desktop' && item.direction === 'incoming' ? '桌面发言'
    : sourceLabel[item.direction] ?? item.direction;
  const time = document.createElement('time');
  time.textContent = dateFmt.format(new Date(item.timestamp));
  meta.append(strong, time);

  const p = document.createElement('p');
  p.className = 'chat-text';
  p.textContent = item.text;
  li.append(meta, p);

  const qId = 'action:' + item.id;
  if (item.action === 'pet_ask' && qId === view?.question) {
    const box = document.createElement('div');
    box.className = 'chat-actions';
    for (const choice of item.options ?? []) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'chip-btn';
      btn.textContent = choice;
      btn.addEventListener('click', () => {
        for (const b of box.querySelectorAll('button')) b.disabled = true;
        void sendMessage(choice, 'answer-' + item.id, qId).then((ok) => {
          if (!ok) for (const b of box.querySelectorAll('button')) b.disabled = false;
        });
      });
      box.append(btn);
    }
    li.append(box);
  }

  if (item.media?.length) {
    const box = document.createElement('div');
    box.className = 'chat-actions';
    for (const part of item.media) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'chip-btn';
      btn.textContent = part.type === 'image' ? '查看图片' : '读取附件';
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        try {
          const r = await fetch(`/api/media?cursor=${item.cursor}&part=${part.part}`);
          if (!r.ok) throw new Error('附件暂时读不到');
          const blob = await r.blob();
          const objUrl = URL.createObjectURL(blob);
          if (blob.type.startsWith('image/')) {
            lightboxImg.src = objUrl;
            lightbox.hidden = false;
          } else {
            const a = document.createElement('a');
            a.href = objUrl;
            a.download = `MaiBot-${item.seq}-${part.part}`;
            a.click();
          }
        } catch (err) {
          chatStatus.textContent = err.message;
        } finally {
          btn.disabled = false;
        }
      });
      box.append(btn);
    }
    li.append(box);
  }

  return li;
}

function renderHistory(keepPos) {
  const sig = historyRows.map((m) => m.seq).join(',') + '|' + selectedSession + '|' + view?.question + '|' + view?.epoch;
  if (displayKey === sig) return;
  displayKey = sig;
  const prevHeight = chatList.scrollHeight;
  const nearBottom = prevHeight - chatList.clientHeight - chatList.scrollTop < 48;
  if (!historyRows.length) {
    const empty = document.createElement('div');
    empty.className = 'chat-empty';
    empty.textContent = '当前会话暂无同步消息';
    chatList.replaceChildren(empty);
  } else {
    chatList.replaceChildren(...historyRows.map(renderMessage));
  }
  if (keepPos) chatList.scrollTop += chatList.scrollHeight - prevHeight;
  else if (nearBottom) chatList.scrollTop = chatList.scrollHeight;
}

async function refreshChat(earlier = false) {
  if (busy) return;
  busy = true;
  updateChatControls();
  const before = earlier ? historyRows[0]?.cursor : undefined;
  try {
    const qs = new URLSearchParams();
    if (selectedSession) qs.set('session', selectedSession);
    if (before) qs.set('before', String(before));
    const res = await fetch('/api/history?' + qs.toString());
    if (!res.ok) throw new Error('同步失败');
    const page = await res.json();

    const rooms = page.conversations.map((r) => [r.id, r.id === page.target ? '陪伴私聊' : r.label]);
    if (page.target && !rooms.some(([id]) => id === page.target)) rooms.unshift([page.target, '陪伴私聊']);
    if (JSON.stringify(rooms) !== channelSelect.dataset.rooms) {
      channelSelect.dataset.rooms = JSON.stringify(rooms);
      channelSelect.replaceChildren(...rooms.map(([id, label]) => {
        const opt = document.createElement('option');
        opt.value = id;
        opt.textContent = label;
        return opt;
      }));
    }

    if (view && (view.active !== page.active || view.epoch !== page.epoch)) {
      historyRows = [];
      earlier = false;
    }
    selectedSession = page.active;
    channelSelect.value = selectedSession;

    if (earlier) {
      historyRows = [...page.messages, ...historyRows];
    } else {
      const bySeq = new Map(historyRows.map((row) => [row.seq, row]));
      for (const row of page.messages) bySeq.set(row.seq, row);
      historyRows = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
    }
    if (!earlier && view?.active === page.active && historyRows.length > page.messages.length) {
      page.more = view.more;
    }
    view = page;
    const stateTxt = page.mode === 'disabled' ? 'MaiBot 已停用接管'
      : !page.online ? '等待 MaiBot 连接'
      : page.paired ? 'MaiBot 接管中' : '等待陪伴私聊绑定';
    const pendingTxt = page.pending ? ` · 待确认 ${page.pending} 条` : '';
    chatStatus.textContent = page.error || stateTxt + pendingTxt;
    renderHistory(earlier);
  } catch {
    chatStatus.textContent = '会话同步暂时不可用';
  } finally {
    busy = false;
    updateChatControls();
  }
}

async function sendMessage(text, id, action) {
  if (sending || !text.trim()) return false;
  sending = true;
  updateChatControls();
  try {
    const res = await fetch('/api/send', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ id, text, action }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || '发送失败');
    chatStatus.textContent = '等待 MaiBot 接收…';
    return true;
  } catch (err) {
    chatStatus.textContent = err.message;
    return false;
  } finally {
    sending = false;
    updateChatControls();
  }
}

channelSelect.addEventListener('change', () => {
  selectedSession = channelSelect.value;
  historyRows = [];
  view = null;
  renderHistory(false);
  void refreshChat(false);
});
btnOlder.addEventListener('click', () => void refreshChat(true));
composeInput.addEventListener('input', () => { draftId = null; });
composeInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    composeForm.requestSubmit();
  }
});
composeForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = composeInput.value;
  draftId ??= crypto.randomUUID();
  if (await sendMessage(text, draftId)) {
    composeInput.value = '';
    draftId = null;
    void refreshChat(false);
  }
});

lightbox.addEventListener('click', () => {
  lightbox.hidden = true;
  if (lightboxImg.src.startsWith('blob:')) URL.revokeObjectURL(lightboxImg.src);
  lightboxImg.src = '';
});

// Initial boot
void refreshOverview();
void refreshChat(false);
setInterval(() => void refreshChat(false), 1400);
setInterval(() => void refreshOverview(), 5000);
