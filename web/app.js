let hashApplied = false;
/* 家庭 · Family —— 前端逻辑（无依赖） */
let lastSeq = 0;
let busy = false;
let currentRoom = 'living';
let memberMeta = {};
let memberById = {};
let membersRendered = false;

const logEl = document.getElementById('log');
const membersEl = document.getElementById('members');
const statusEl = document.getElementById('status');
const costEl = document.getElementById('cost');
const msgEl = document.getElementById('msg');
const sendBtn = document.getElementById('send');
const roastBtn = document.getElementById('roastBtn');
const roastBox = document.getElementById('roastBox');
const roastTopic = document.getElementById('roastTopic');
const roastGo = document.getElementById('roastGo');
const roomTitle = document.getElementById('roomTitle');
const roomFaces = document.getElementById('roomFaces');
const backBtn = document.getElementById('backBtn');
const memBtn = document.getElementById('memBtn');
const memPanel = document.getElementById('memPanel');
const memText = document.getElementById('memText');

/* ---------- 主题 ---------- */
const themeBtn = document.getElementById('themeBtn');

function applyTheme(dark) {
  document.body.classList.toggle('dark', dark);
  themeBtn.textContent = dark ? '☀️ 浅色' : '🌙 深色';
  try { localStorage.setItem('family.dark', dark ? '1' : '0'); } catch (e) {}
}

themeBtn.addEventListener('click', () => {
  applyTheme(!document.body.classList.contains('dark'));
});

(function initTheme() {
  let dark = false;
  try {
    const saved = localStorage.getItem('family.dark');
    dark = saved === '1';
  } catch (e) {}
  applyTheme(dark);
})();

function esc(s) {
  const d = document.createElement('div');
  d.textContent = s == null ? '' : String(s);
  return d.innerHTML;
}

/* ---------- 私聊绘图 ---------- */
const imageTools = document.getElementById('imageTools');
const imageToggle = document.getElementById('imageToggle');
const imageForm = document.getElementById('imageForm');
const imagePrompt = document.getElementById('imagePrompt');
const imageGenerate = document.getElementById('imageGenerate');
const imageStatus = document.getElementById('imageStatus');
const imageCharge = document.getElementById('imageCharge');
const imageRefPick = document.getElementById('imageRefPick');
const imageRefInput = document.getElementById('imageRefInput');
const imageRefPreview = document.getElementById('imageRefPreview');
const imageRefItem = document.getElementById('imageRefItem');
const imageRefError = document.getElementById('imageRefError');

// 参考图留在本机：本地校验 → FileReader 读成 data URL → 随描述一起提交。
const IMAGE_REF_COUNT = 3;
const IMAGE_REF_MAX = 10 * 1024 * 1024;
const IMAGE_REF_TOTAL = 20 * 1024 * 1024;
const IMAGE_REF_TYPES = {'image/png': 'image/png', 'image/jpeg': 'image/jpeg', 'image/webp': 'image/webp'};
let imageRefSeq = 0;

const imageRooms = new Map();
function newImageState(provider) {
  return {provider, open: false, draft: '', refs: [], refError: '',
    get reading() { return this.refs.some(ref => !ref.dataUrl); },
    sending: false, running: false, ready: false, error: '', request: null, revision: 0};
}

function imageSizeText(bytes) {
  return bytes >= 1024 * 1024
    ? (bytes / (1024 * 1024)).toFixed(1) + ' MiB'
    : Math.max(1, Math.round(bytes / 1024)) + ' KiB';
}

function renderImageRef(state) {
  const locked = state.sending || state.running;
  imageRefPick.disabled = locked || state.refs.length >= IMAGE_REF_COUNT;
  imageRefInput.disabled = imageRefPick.disabled;
  imageRefPick.textContent = `添加参考图（${state.refs.length}/${IMAGE_REF_COUNT}）`;
  // 轮询时复用缩略图节点，避免反复解码大图。
  const rows = state.refs.map((ref, i) => {
    const row = imageRefPreview.querySelector(`[data-ref-id="${ref.id}"]`) ||
      imageRefItem.content.firstElementChild.cloneNode(true);
    row.dataset.refId = ref.id;
    const img = row.querySelector('img');
    if (ref.dataUrl && img.hidden) { img.src = ref.dataUrl; img.hidden = false; }
    const label = `图 ${i + 1} · ${ref.name}`;
    row.querySelector('.image-ref-meta').textContent = label + ' · ' +
      (ref.dataUrl ? imageSizeText(ref.size) : '读取中…');
    const remove = row.querySelector('button');
    remove.disabled = locked;
    remove.setAttribute('aria-label', '移除' + label);
    return row;
  });
  if (rows.length !== imageRefPreview.children.length ||
      rows.some((row, i) => imageRefPreview.children[i] !== row)) {
    imageRefPreview.replaceChildren(...rows);
  }
  imageRefError.classList.toggle('hidden', !state.refError);
  imageRefError.textContent = state.refError || '';
}

function renderImageTools() {
  const state = imageRooms.get(currentRoom);
  imageTools.hidden = !state?.ready;
  if (!state) return;
  imageForm.hidden = !state.open;
  imageToggle.setAttribute('aria-expanded', String(state.open));
  if (imagePrompt.value !== state.draft) imagePrompt.value = state.draft;
  imagePrompt.readOnly = state.sending || state.running;
  imageGenerate.disabled = !state.ready || state.reading || state.sending ||
    state.running || !state.draft.trim();
  imageCharge.textContent = `每次向 ${state.provider} 提交 1 个付费请求，生成 1 张图。` +
    (state.refs.length ? `按编号发送 ${state.refs.length} 张参考图，输入图片可能增加费用。` : '费用按供应商标准结算。');
  imageStatus.textContent = state.sending ? '正在提交…'
    : state.reading ? '正在读取参考图…'
    : state.running ? '正在绘图…'
    : state.error;
  imageStatus.classList.toggle('err',
    !!state.error && !state.sending && !state.reading && !state.running);
  renderImageRef(state);
}

imageToggle.addEventListener('click', () => {
  const state = imageRooms.get(currentRoom);
  if (!state) return;
  state.open = !state.open;
  renderImageTools();
  if (state.open) imagePrompt.focus();
});
imagePrompt.addEventListener('input', () => {
  const state = imageRooms.get(currentRoom);
  if (!state) return;
  state.draft = imagePrompt.value;
  state.error = '';
  renderImageTools();
});

/* ----- 参考图：选图 / 预览 / 移除 / 粘贴 / 拖入 ----- */
function imageRefKind(file) {
  const type = String(file.type || '').toLowerCase();
  if (IMAGE_REF_TYPES[type]) return type;
  // 有些来源（截图工具、资源管理器）不给 MIME，只能按扩展名兜底。
  if (type && type !== 'application/octet-stream') return '';
  const name = String(file.name || '').toLowerCase();
  if (/\.png$/.test(name)) return 'image/png';
  if (/\.jpe?g$/.test(name)) return 'image/jpeg';
  if (/\.webp$/.test(name)) return 'image/webp';
  return '';
}

function addImageRefs(state, files) {
  if (!files.length || state.sending || state.running) return;
  let error = '';
  if (state.refs.length + files.length > IMAGE_REF_COUNT) {
    error = '最多可添加 3 张参考图，请减少本次选择的数量。';
  } else {
    let total = state.refs.reduce((sum, ref) => sum + ref.size, 0);
    for (const file of files) {
      if (!imageRefKind(file)) error = '参考图只支持 PNG / JPEG / WebP 格式。';
      else if (!file.size) error = '参考图是空文件，请重新选择。';
      else if (file.size > IMAGE_REF_MAX) error = '单张参考图不能超过 10 MiB。';
      total += file.size;
      if (error) break;
    }
    if (!error && total > IMAGE_REF_TOTAL) error = '参考图合计不能超过 20 MiB。';
  }
  state.refError = error;
  if (error) { renderImageTools(); return; }

  // 先占位再异步读取，同一批和后续批次都按添加顺序发送。
  for (const file of files) {
    const ref = {id: ++imageRefSeq, name: file.name || '参考图', size: file.size, dataUrl: ''};
    state.refs.push(ref);
    const reader = new FileReader();
    reader.onload = () => {
      if (!state.refs.includes(ref)) return;
      ref.dataUrl = reader.result;
      renderImageTools();
    };
    reader.onerror = reader.onabort = () => {
      if (!state.refs.includes(ref)) return;
      state.refs = state.refs.filter(item => item !== ref);
      state.refError = `无法读取「${ref.name}」，请重新添加。`;
      renderImageTools();
    };
    try { reader.readAsDataURL(file.slice(0, file.size, imageRefKind(file))); }
    catch { reader.onerror(); }
  }
  renderImageTools();
}

imageRefPick.addEventListener('click', () => imageRefInput.click());
imageRefInput.addEventListener('change', () => {
  const files = Array.from(imageRefInput.files || []);
  imageRefInput.value = '';
  const state = currentImageState();
  if (state) addImageRefs(state, files);
});
imageRefPreview.addEventListener('click', event => {
  const row = event.target.closest('button')?.closest('[data-ref-id]');
  const state = currentImageState();
  if (!row || !state || state.sending || state.running) return;
  state.refs = state.refs.filter(ref => String(ref.id) !== row.dataset.refId);
  state.refError = '';
  renderImageTools();
});

// 粘贴 / 拖进来的图只在展开的绘图面板里当参考图，不落到普通聊天的附件条。
function currentImageState() {
  const state = imageRooms.get(currentRoom);
  return state && state.open ? state : null;
}

function imageRefBusyText(state) {
  return state.sending ? '正在提交，稍后再换参考图。'
    : state.running ? '正在绘图，稍后再换参考图。' : '';
}

function routeImageRefEvent(event, files) {
  const state = currentImageState();
  if (!state) return false;
  const images = Array.from(files || []).filter(f => f && (imageRefKind(f) || /^image\//i.test(f.type || '')));
  if (!images.length) return false;   // 纯文本粘贴、非图片文件：保持原样
  event.preventDefault();
  event.stopPropagation();
  const busy = imageRefBusyText(state);
  if (busy) {
    state.refError = busy;
    renderImageTools();
    return true;
  }
  addImageRefs(state, images);
  return true;
}

imageTools.addEventListener('paste', (event) => {
  routeImageRefEvent(event, Array.from((event.clipboardData || {}).items || [])
    .filter(item => item.kind === 'file')
    .map(item => item.getAsFile()).filter(Boolean));
});
imageTools.addEventListener('drop', (event) => {
  const files = Array.from((event.dataTransfer && event.dataTransfer.files) || []);
  if (!routeImageRefEvent(event, files)) return;
  dragDepth = 0;
  showDropHint(false);
});

function newImageRequestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  // HTTP 局域网访问也能用 getRandomValues 生成 UUID v4。
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

async function readImageReply(response) {
  let text = '';
  try { text = await response.text(); } catch { return {}; }
  if (!text) return {};
  try { return JSON.parse(text); } catch { return {}; }
}

function imageFailureText(payload, status) {
  const server = payload && typeof payload.error === 'string' ? payload.error.trim() : '';
  if (server) return server.slice(0, 400);
  return '绘图请求失败' + (status ? '（HTTP ' + status + '）' : '') + '，请重试。';
}

imageForm.addEventListener('submit', async event => {
  event.preventDefault();
  const room = currentRoom;
  const state = imageRooms.get(room);
  const prompt = state?.draft.trim();
  if (!state || !prompt || !state.ready || state.sending || state.running || state.reading) return;
  const images = state.refs.map(ref => ref.dataUrl);
  // 网络失败后，按实际发送的描述、图片内容及顺序匹配重试。
  if (!state.request || state.request.prompt !== prompt || state.request.images.length !== images.length ||
      images.some((url, i) => url !== state.request.images[i])) {
    state.request = {room, prompt, images, request_id: newImageRequestId()};
  }
  const request = state.request;
  state.sending = true;
  state.revision++;
  state.error = '';
  renderImageTools();
  const body = {room: request.room, prompt: request.prompt, request_id: request.request_id};
  if (request.images.length) body.images = request.images;
  try {
    const response = await fetch('/api/image', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    const result = await readImageReply(response);
    if (!response.ok || !result.ok) {
      state.error = imageFailureText(result, response.status);
    } else {
      state.running = true;
      state.open = false;
      // 服务端已收下这份参考图：清掉预览，下一张不会沿用旧图。
      state.refs = [];
      state.refError = '';
    }
  } catch {
    state.error = '未收到提交结果，请查看聊天记录。用相同描述和参考图重试会复用本次请求。';
  } finally {
    state.sending = false;
    state.revision++;
    if (room === currentRoom) { renderImageTools(); poll(); }
  }
});

function updateImageState(state, snapshot) {
  state.ready = typeof snapshot.image_running === 'boolean';
  state.running = !!snapshot.image_running;
  const result = state.request && (snapshot.messages || []).find(m =>
    m.kind === 'image' && m.role === 'member' && m.request_id === state.request.request_id);
  if (result) {
    if (result.ok === false) {
      // 服务端把失败原因写进结果消息；面板上也显示一份，省得去翻聊天记录。
      state.error = String(result.text || '').trim().slice(0, 400) || '绘图未完成，请重试。';
    } else {
      if (state.draft.trim() === state.request.prompt && (!state.refs.length ||
          (state.refs.length === state.request.images.length &&
           state.refs.every((ref, i) => ref.dataUrl === state.request.images[i])))) {
        state.draft = '';
        state.refs = [];
        state.refError = '';
      }
      state.error = '';
    }
    state.request = null;
  }
  renderImageTools();
}

/* ---------- 房间切换 ---------- */
function switchRoom(room, label, memberObj) {
  currentRoom = room;
  roomRevision++;
  if (imageRooms.has(room)) imageRooms.get(room).ready = false;
  renderImageTools();
  lastSeq = 0;
  logEl.innerHTML = '';
  if (room === 'living') {
    roomTitle.textContent = '客厅';
    backBtn.classList.add('hidden');
    memBtn.classList.add('hidden');
    roastBtn.classList.remove('hidden');
    msgEl.placeholder = '跟家里人说话…（@大小姐 可以单独找她）';
  } else {
    roomTitle.textContent = (memberObj ? memberObj.name : label) + ' · 私聊';
    backBtn.classList.remove('hidden');
    memBtn.classList.remove('hidden');
    roastBtn.classList.add('hidden');
    msgEl.placeholder = '对 ' + (memberObj ? memberObj.name : label) + ' 说点什么…';
  }
  memPanel.classList.add('hidden');
  document.querySelectorAll('.member').forEach((el) => el.classList.remove('active'));
  const active = document.querySelector('.member[data-room="' + room + '"]');
  if (active) active.classList.add('active');
  poll();
}

/* ---------- 侧栏 ---------- */
function buildSidebar(members) {
  membersEl.innerHTML = '';
  if (!members || !members.length) {
    const hint = document.createElement('div');
    hint.className = 'member';
    hint.style.cursor = 'default';
    hint.innerHTML = `<span class="avatar avatar-fallback" style="background:var(--panel-2)">＋</span>
      <div><div class="mname">还没有成员</div>
      <div class="mmodel">点下面「添加成员」开始</div></div>`;
    membersEl.appendChild(hint);
    membersRendered = true;
    return;
  }
  const livingBtn = document.createElement('div');
  livingBtn.className = 'member active';
  livingBtn.dataset.room = 'living';
  livingBtn.innerHTML =
    '<span class="avatar avatar-fallback" style="background:linear-gradient(140deg,#243049,#1a2130)">🏠</span>' +
    '<div><div class="mname">客厅</div><div class="mmodel">全员可见</div></div>';
  livingBtn.addEventListener('click', () => switchRoom('living'));
  membersEl.appendChild(livingBtn);

  for (const m of members) {
    memberMeta[m.name] = m;
    memberById[m.id] = m;
    if (m.alias) memberMeta[m.alias] = m;
    const el = document.createElement('div');
    el.className = 'member';
    el.dataset.room = 'dm-' + m.id;
    el.title = '点这里和 ' + m.name + ' 私聊';
    const face = m.avatar
      ? `<img class="avatar" src="${m.avatar}" alt="">`
      : `<span class="avatar avatar-fallback" style="background:${m.color}">${m.emoji}</span>`;
    const effTxt = (m.effort && m.effort !== 'off') ? ` · 推理${m.effort}` : '';
    el.innerHTML = `${face}
      <div><div class="mname">${esc(m.name)}</div>
      <div class="mmodel sw-model" title="点这里换模型 / 改推理等级">${esc(m.model)}${effTxt} ⇄</div></div>
      <span class="live" id="live-${m.id}"></span>
      <button class="edit-btn" title="编辑这个成员">✎</button>`;
    el.addEventListener('click', () => switchRoom('dm-' + m.id, m.name, m));
    const swBtn = el.querySelector('.sw-model');
    if (swBtn) {
      swBtn.addEventListener('click', async (ev) => {
        ev.stopPropagation();
        const cfg = await ensureConfig();
        const full = (cfg.members || []).find((x) => x.id === m.id);
        openSwitch({ ...m, ...(full || {}) });
      });
    }
    const editBtn = el.querySelector('.edit-btn');
    editBtn.addEventListener('click', async (ev) => {
      ev.stopPropagation();
      const cfg = await ensureConfig();
      const full = (cfg.members || []).find((x) => x.id === m.id);
      openModal('member', full || m);
    });
    membersEl.appendChild(el);
  }
  membersRendered = true;
}

/* ---------- 顶部头像堆叠 ---------- */
function renderFaces(pending) {
  const pend = new Set(pending || []);
  let list;
  if (currentRoom === 'living') {
    list = Object.values(memberById);
  } else {
    const id = currentRoom.slice(3);
    list = memberById[id] ? [memberById[id]] : [];
  }
  roomFaces.innerHTML = list.map((m) => {
    const on = pend.has(m.name);
    return m.avatar
      ? `<img src="${m.avatar}" class="${on ? 'thinking' : ''}" title="${esc(m.name)}">`
      : `<span class="f ${on ? 'thinking' : ''}" style="background:${m.color}" title="${esc(m.name)}"></span>`;
  }).join('');
}

/* ---------- 空状态 ---------- */
function renderEmpty(show) {
  let box = document.getElementById('empty');
  if (!show) { if (box) box.remove(); return; }
  if (box) return;
  box = document.createElement('div');
  box.id = 'empty';
  box.innerHTML = `
    <div class="emojis">🏠</div>
    <h2>客厅空着</h2>
    <p>六位成员都在，只是还没开口。<br>说一句话，她们会同时开始想，谁先想完谁先答。</p>
    <div class="tips">
      <div>· 直接打字：全员一起回</div>
      <div>· <code>@大小姐</code>：只找某一位</div>
      <div>· 点左边头像：进私聊，只有你们两个看得见</div>
      <div>· <code>🔥 开一场锐评</code>：两轮互评，最容易出戏</div>
      <div>· 贴链接：自动抓正文；B站链接会走 API 取标题简介</div>
    </div>`;
  logEl.appendChild(box);
}

/* ---------- 消息渲染 ---------- */
function render(m) {
  if (m.role === 'link') {
    const el = document.createElement('div');
    el.className = 'msg link';
    const txt = (m.text || '').length > 600
      ? m.text.slice(0, 600) + ' …（已截断）' : (m.text || '');
    el.innerHTML =
      `<div class="who" style="color:#7fd1a8">🔗 链接内容 <span class="dim">${esc(m.url || '')}</span></div>
       <div class="body">${esc(txt)}</div>`;
    logEl.appendChild(el);
    const pb = document.getElementById('pending');
    if (pb) logEl.appendChild(pb);
    logEl.scrollTop = logEl.scrollHeight;
    return;
  }

  const el = document.createElement('div');
  el.className = 'msg ' + (m.role === 'human' ? 'human'
    : (m.role === 'summary' ? 'summary' : 'member'));
  const meta = memberMeta[m.member] || {};
  if (m.role === 'summary') {
    const b = [(m.ts || '').slice(5), (m.model || ''), (m.tokens || 0) + ' tok'];
    if (m.ms) b.push(m.ms + 's');
    el.innerHTML = `<div class="who">🧾 ${esc(m.member || '本轮结论')}</div>
      <div class="body">${esc(m.text || '')}</div>
      <div class="meta">${esc(b.join(' · '))}</div>`;
    logEl.appendChild(el);
    logEl.scrollTop = logEl.scrollHeight;
    return;
  }
  const face = m.role === 'human'
    ? (meUser.avatar ? `<img class="avatar-sm" src="${meUser.avatar}" alt="">` : '')
    : (meta.avatar ? `<img class="avatar-sm" src="${meta.avatar}" alt="">` : '');
  const who = m.role === 'human' ? (meUser.name || '你')
    : (meta.avatar ? '' : (meta.emoji || '') + ' ') + m.member;
  const color = meta.color || '#8b96a5';
  const toolHtml = (m.tools && m.tools.length)
    ? '<div class="tools">' + m.tools.map((t) =>
        `<span class="tool ${t.ok ? '' : 'bad'}">${esc(t.tool)} ${esc(t.arg)}</span>`).join('') + '</div>'
    : '';
  const bodyText = (m.text || '').trim();
  const bodyHtml = bodyText
    ? `<div class="body">${esc(bodyText)}</div>`
    : '<div class="body dim">（这一轮没说出话）</div>';
  const isDrawing = m.role === 'member' && m.kind === 'image';
  const bits = [(m.ts || '').slice(5), isDrawing ? m.model : (m.tokens || 0) + ' tok'].filter(Boolean);
  if (m.kind === 'image' && (m.ref_count || m.ref)) bits.push(`参考图 ${m.ref_count || 1} 张`);
  if (m.ms) bits.push(m.ms + 's');
  if (m.cache) bits.push('缓存 ' + m.cache);
  if (m.note) bits.push(m.note);
  el.innerHTML =
    `<div class="who" style="color:${m.role === 'human' ? '#dbe6ff' : color}">${face}${esc(who)}</div>
     ${toolHtml}
     ${bodyHtml}
     <div class="meta">${esc(bits.join(' · '))}</div>`;
  if (m.images?.length) {
    const shots = document.createElement('div');
    shots.className = 'shots';
    for (const url of m.images) {
      const img = document.createElement('img');
      img.src = url;
      img.alt = isDrawing ? `${who} 生成的图片` : '聊天图片';
      img.loading = 'lazy';
      shots.appendChild(img);
      if (isDrawing && /^\/uploads\/[\w.-]+\.(?:png|jpe?g|webp)$/i.test(url)) {
        const save = document.createElement('a');
        save.href = url;
        save.download = url.split('/').pop();
        save.textContent = '保存图片';
        shots.appendChild(save);
      }
    }
    el.insertBefore(shots, el.querySelector('.body'));
  }
  logEl.appendChild(el);
  const pbox = document.getElementById('pending');
  if (pbox) logEl.appendChild(pbox);
  logEl.scrollTop = logEl.scrollHeight;
}

function renderPending(names) {
  let box = document.getElementById('pending');
  if (!box) {
    box = document.createElement('div');
    box.id = 'pending';
    logEl.appendChild(box);
  }
  if (!names.length) { box.innerHTML = ''; return; }
  box.innerHTML = names.map((n) => {
    const meta = memberMeta[n] || {};
    const face = meta.avatar
      ? `<img class="avatar-sm" src="${meta.avatar}" alt="">` : '';
    return `<div class="msg member pending">
      <div class="who" style="color:${meta.color || '#888'}">${face}${esc(n)}</div>
      <div class="body dim">正在想…</div>
    </div>`;
  }).join('');
  logEl.appendChild(box);
}

/* ---------- 轮询 ---------- */
let roomRevision = 0;
let pollNumber = 0;
let appliedPoll = 0;
async function poll() {
  const revision = roomRevision;
  const number = ++pollNumber;
  const imageState = imageRooms.get(currentRoom);
  const imageRevision = imageState?.revision;
  try {
    const r = await fetch('/api/state?room=' + encodeURIComponent(currentRoom));
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const s = await r.json();
    if (revision !== roomRevision || number < appliedPoll) return;
    appliedPoll = number;
    if (!s.image_model) {
      imageRooms.delete(currentRoom);
      renderImageTools();
    } else if (!imageState || imageState.endpoint !== s.image_model.endpoint) {
      const state = newImageState(s.image_model.model + '（' + new URL(s.image_model.endpoint).host + '）');
      state.endpoint = s.image_model.endpoint;
      imageRooms.set(currentRoom, state);
      updateImageState(state, s);
    } else if (!imageState.sending && imageRevision === imageState.revision) {
      updateImageState(imageState, s);
    }
    if (s.user) meUser = s.user;
  if (!membersRendered && s.members) buildSidebar(s.members);
  // 支持 #dm-<id> 直接进房（分享链接/截图用）
  if (!hashApplied && location.hash.startsWith('#dm-')) {
    hashApplied = true;
    const id = location.hash.slice(4);
    const m = (s.members || []).find((x) => x.id === id);
    if (m) {
      switchRoom('dm-' + id, m.name, m);
      return;   // 已经切走了，别再用旧房间的数据渲染
    }
  }

    const pend = (s.job && s.job.pending) ? s.job.pending : [];
    for (const m of s.messages || []) {
      if (m.seq > lastSeq) { render(m); lastSeq = m.seq; }
    }
    renderEmpty(!(s.messages || []).length && !pend.length);
    renderPending(pend);
    renderFaces(pend);

    // 侧栏在线点：正在想的亮
    for (const id of Object.keys(memberById)) {
      const dot = document.getElementById('live-' + id);
      if (!dot) continue;
      const name = memberById[id].name;
      dot.className = 'live' + (pend.includes(name) ? ' on' : '');
    }

    if ((window.__reqTick = (window.__reqTick || 0) + 1) % 8 === 0) loadRequests();
    statusEl.textContent = (s.job && s.job.running)
      ? '⏳ ' + (s.job.label || '工作中')
      : '✓ 空闲';
    costEl.textContent = '本房间累计 ' + (s.total_tokens || 0) + ' tokens';
    busy = !!(s.job && s.job.running);
    sendBtn.disabled = busy;
    roastGo.disabled = busy;
  } catch (e) {
    if (revision === roomRevision && number >= appliedPoll) statusEl.textContent = '连接失败：' + e.message;
  }
}

/* ---------- 交互 ---------- */
async function post(path, body) {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const j = await r.json();
  if (!j.ok) alert(j.error || '失败');
  return j;
}

function send() {
  const text = msgEl.value.trim();
  if ((!text && !pendingImages.length) || busy) return;
  const payload = { text, room: currentRoom };
  if (pendingImages.length) payload.images = pendingImages.map((x) => x.url);
  msgEl.value = '';
  clearImages();
  post('/api/say', payload);
}

sendBtn.addEventListener('click', send);

/* ---------- 发图片 ---------- */
const attachBtn = document.getElementById('attachBtn');
const attachInput = document.getElementById('attachInput');
const attachStrip = document.getElementById('attachStrip');
let pendingImages = [];

function clearImages() {
  pendingImages = [];
  renderStrip();
}

function renderStrip() {
  if (!pendingImages.length) {
    attachStrip.classList.add('hidden');
    attachStrip.innerHTML = '';
    return;
  }
  attachStrip.classList.remove('hidden');
  attachStrip.innerHTML = pendingImages.map((im, i) =>
    `<div class="thumb"><img src="${im.url}" alt="">
       <button data-rm="${i}" title="移除">✕</button></div>`).join('');
  attachStrip.querySelectorAll('[data-rm]').forEach((b) => {
    b.addEventListener('click', () => {
      pendingImages.splice(Number(b.dataset.rm), 1);
      renderStrip();
    });
  });
}

attachBtn.addEventListener('click', () => attachInput.click());

async function addImageFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => f.type.startsWith('image/'))
    .slice(0, 4 - pendingImages.length);
  if (!files.length) return;
  for (const f of files) {
    if (f.size > 8 * 1024 * 1024) { alert('图片太大（上限 8 MB）：' + f.name); continue; }
    const data = await new Promise((res) => {
      const fr = new FileReader();
      fr.onload = () => res(fr.result);
      fr.readAsDataURL(f);
    });
    const r = await fetch('/api/upload', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ data }),
    });
    const j = await r.json();
    if (!j.ok) { alert(j.error || '上传失败'); continue; }
    pendingImages.push({ url: j.url, name: f.name });
  }
  renderStrip();
}

attachInput.addEventListener('change', async () => {
  const files = Array.from(attachInput.files || []);
  attachInput.value = '';
  await addImageFiles(files);
});

// 拖拽到窗口任意位置
let dragDepth = 0;
function showDropHint(on) {
  let h = document.getElementById('dropHint');
  if (on && !h) {
    h = document.createElement('div');
    h.id = 'dropHint';
    h.textContent = '松手，把图片发给家里';
    document.body.appendChild(h);
  } else if (!on && h) {
    h.remove();
  }
}
document.addEventListener('dragenter', (e) => {
  if (document.getElementById('reviewDesk').open) return;
  if (!Array.from(e.dataTransfer.types || []).includes('Files')) return;
  dragDepth++; showDropHint(true);
});
document.addEventListener('dragover', (e) => { e.preventDefault(); });
document.addEventListener('dragleave', (e) => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) showDropHint(false);
});
document.addEventListener('drop', async (e) => {
  e.preventDefault(); dragDepth = 0; showDropHint(false);
  if (document.getElementById('reviewDesk').open) return;
  await addImageFiles(e.dataTransfer.files);
});

// 直接粘贴图片（Ctrl+V）
msgEl.addEventListener('paste', async (e) => {
  const items = Array.from((e.clipboardData || {}).items || []);
  const files = items.filter((i) => i.kind === 'file' && i.type.startsWith('image/'))
    .map((i) => i.getAsFile()).filter(Boolean);
  if (files.length) { e.preventDefault(); await addImageFiles(files); }
});

// 点图放大
document.addEventListener('click', (e) => {
  const img = e.target.closest('.msg .shots img');
  if (!img) return;
  const box = document.createElement('div');
  box.id = 'lightbox';
  box.innerHTML = '<img src="' + img.src + '" alt=""><div class="hint">点击任意处关闭</div>';
  box.addEventListener('click', () => box.remove());
  document.body.appendChild(box);
});
msgEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
});
backBtn.addEventListener('click', () => switchRoom('living'));

memBtn.addEventListener('click', async () => {
  if (!currentRoom.startsWith('dm-')) return;
  const id = currentRoom.slice(3);
  const r = await fetch('/api/memory?member=' + encodeURIComponent(id));
  const j = await r.json();
  memText.textContent = j.text || '（还没有记忆）';
  memPanel.classList.toggle('hidden');
});

document.getElementById('memSumBtn').addEventListener('click', async () => {
  if (!currentRoom.startsWith('dm-')) return;
  const id = currentRoom.slice(3);
  memText.textContent = '整理中…（一次模型调用）';
  const r = await fetch('/api/memory/summarize', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id }),
  });
  const j = await r.json();
  if (!j.ok) { memText.textContent = '整理失败：' + (j.error || '未知'); return; }
  const m = await (await fetch('/api/memory?member=' + encodeURIComponent(id))).json();
  memText.textContent = '新增 ' + j.added + ' 条要点（消耗 ' + (j.tokens || 0) +
    ' tokens）\n\n' + (m.text || '');
});

roastBtn.addEventListener('click', () => roastBox.classList.toggle('hidden'));

/* ---------- 表情面板 ---------- */
const EMOJI = {
  '常用': ['😀', '😄', '😁', '😆', '😅', '😂', '🤣', '😊', '😇', '🙂', '😉', '😍',
           '🥰', '😘', '😋', '😜', '🤪', '🤨', '🧐', '🤔', '😐', '😑', '😶', '🙄',
           '😏', '😣', '😥', '😮', '🤐', '😯', '😪', '😫', '🥱', '😴', '😌', '😛',
           '😔', '🤤', '😒', '😓', '😕', '🙃', '🤑', '😲', '☹️', '🙁', '😖', '😞'],
  '手势': ['👍', '👎', '👌', '✌️', '🤞', '🤟', '🤘', '👏', '🙌', '🤝', '🙏', '💪',
           '👋', '🖐️', '✋', '👊', '👀', '🧠', '🫡', '🫠'],
  '动物': ['🐟', '👑', '🐉', '😈', '🐱', '🌙', '🦊', '🐼', '🐨', '🐯', '🦁', '🐸',
           '🐙', '🦄', '🐧', '🦉', '🐺', '🐹', '🦋', '🐌'],
  '符号': ['❤️', '💔', '💯', '✨', '🔥', '💧', '⭐', '🌟', '💫', '⚡', '🎉', '🎊',
           '🎈', '🧧', '📌', '✅', '❌', '⚠️', '❓', '❗', '💡', '🔍', '📎', '💬'],
  '食物': ['🍚', '🍜', '🍣', '🍰', '🍵', '☕', '🧋', '🍺', '🍬', '🍉', '🍓', '🥟'],
};
let emojiCat = '常用';
const emojiBtn = document.getElementById('emojiBtn');
const emojiPanel = document.getElementById('emojiPanel');
const emojiTabs = document.getElementById('emojiTabs');
const emojiGrid = document.getElementById('emojiGrid');
const msgInput = document.getElementById('msg');

function paintEmoji(paintTabs = true) {
  if (paintTabs) {
    emojiTabs.innerHTML = Object.keys(EMOJI).map((k) =>
      `<button data-cat="${esc(k)}" class="${k === emojiCat ? 'on' : ''}">${esc(k)}</button>`).join('');
  } else {
    // 只切换高亮，不重建按钮（重建会让被点的按钮脱离 DOM，导致面板误关）
    emojiTabs.querySelectorAll('button[data-cat]').forEach((b) => {
      b.classList.toggle('on', b.dataset.cat === emojiCat);
    });
  }
  emojiGrid.innerHTML = EMOJI[emojiCat].map((e) =>
    `<button data-emoji="${e}">${e}</button>`).join('');
}

function insertEmoji(ch) {
  const start = msgInput.selectionStart ?? msgInput.value.length;
  const end = msgInput.selectionEnd ?? msgInput.value.length;
  msgInput.value = msgInput.value.slice(0, start) + ch + msgInput.value.slice(end);
  const pos = start + ch.length;
  msgInput.setSelectionRange(pos, pos);
  msgInput.focus();
}

emojiBtn.addEventListener('click', (ev) => {
  ev.stopPropagation();
  if (emojiPanel.classList.contains('hidden')) paintEmoji();
  emojiPanel.classList.toggle('hidden');
});

emojiTabs.addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-cat]');
  if (!b) return;
  ev.stopPropagation();
  ev.preventDefault();
  emojiCat = b.dataset.cat;
  paintEmoji(false);
});

emojiGrid.addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-emoji]');
  if (!b) return;
  ev.stopPropagation();
  insertEmoji(b.dataset.emoji);
});

document.addEventListener('click', (ev) => {
  if (emojiPanel.classList.contains('hidden')) return;
  if (ev.target.closest && ev.target.closest('#emojiWrap')) return;
  // 点在面板内部的空白处也算"里面"
  if (emojiPanel.contains(ev.target)) return;
  emojiPanel.classList.add('hidden');
});

document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') emojiPanel.classList.add('hidden');
});

roastGo.addEventListener('click', () => {
  const topic = roastTopic.value.trim();
  if (!topic || busy) return;
  post('/api/roast', { topic });
  roastBox.classList.add('hidden');
  roastTopic.value = '';
});

document.getElementById('clearBtn').addEventListener('click', async () => {
  if (!confirm('清空这个房间的记录？（旧记录会归档，不删除）')) return;
  const r = await fetch('/api/clear', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ room: currentRoom }),
  });
  const j = await r.json();
  if (j.ok) { lastSeq = 0; logEl.innerHTML = ''; poll(); }
  else alert(j.error || '失败');
});

/* ---------- 成员向导 / 密钥管理 ---------- */
const modal = document.getElementById('modal');
const modalTitle = document.getElementById('modalTitle');
const memberForm = document.getElementById('memberForm');
const keysForm = document.getElementById('keysForm');
const switchForm = document.getElementById('switchForm');
const swEls = {
  who: document.getElementById('sw_who'),
  model: document.getElementById('sw_model'),
  effort: document.getElementById('sw_effort'),
  fallback: document.getElementById('sw_fallback'),
  hint: document.getElementById('sw_hint'),
  refresh: document.getElementById('sw_refresh'),
  apply: document.getElementById('sw_apply'),
};
let swMember = null;
const fP = {
  preset: document.getElementById('f_preset'), id: document.getElementById('f_id'),
  name: document.getElementById('f_name'), base: document.getElementById('f_base'),
  model: document.getElementById('f_model'), fb: document.getElementById('f_fallback'),
  key: document.getElementById('f_key'), style: document.getElementById('f_style'),
  emoji: document.getElementById('f_emoji'), vision: document.getElementById('f_vision'),
  del: document.getElementById('f_delete'), save: document.getElementById('f_save'),
  hint: document.getElementById('f_hint'),
};
let presets = {};
let editingId = null;

function openModal(which, member) {
  modal.classList.remove('hidden');
  const isMember = which === 'member';
  document.getElementById('opsForm').classList.add('hidden');
  document.getElementById('tasksForm').classList.add('hidden');
  document.getElementById('settingsForm').classList.add('hidden');
  switchForm.classList.add('hidden');
  memberForm.classList.toggle('hidden', !isMember);
  keysForm.classList.toggle('hidden', isMember || which === 'switch');
  modalTitle.textContent = isMember ? (member ? '编辑成员' : '添加成员') : '密钥管理';
  if (isMember) fillMemberForm(member);
  else if (which !== 'switch') renderKeyList();
}

// ---------- 切换模型 / 推理等级（运行时生效，不用改文件重启）----------
async function openSwitch(member) {
  if (!member) return;
  swMember = member;
  modal.classList.remove('hidden');
  memberForm.classList.add('hidden');
  keysForm.classList.add('hidden');
  document.getElementById('opsForm').classList.add('hidden');
  document.getElementById('tasksForm').classList.add('hidden');
  document.getElementById('settingsForm').classList.add('hidden');
  switchForm.classList.remove('hidden');
  modalTitle.textContent = '切换模型';
  swEls.who.textContent = member.name + ' · 当前 ' + member.model +
    (member.effort && member.effort !== 'off' ? '（推理 ' + member.effort + '）' : '');
  swEls.effort.value = member.effort || 'off';
  swEls.fallback.value = member.fallback || '';
  swEls.model.innerHTML = '<option>' + esc(member.model) + '</option>';
  swEls.hint.textContent = '正在拉取可用模型…';
  await loadModels(false);
}

async function loadModels(refresh) {
  if (!swMember) return;
  swEls.hint.textContent = '正在拉取可用模型…';
  try {
    const url = '/api/models?member=' + encodeURIComponent(swMember.id) +
      (refresh ? '&refresh=1' : '');
    const r = await fetch(url);
    const j = await r.json();
    if (!j.ok) {
      swEls.hint.textContent = '拉取失败：' + (j.error || '未知原因') +
        '（可以手动在「编辑成员」里改模型）';
      return;
    }
    const list = j.models || [];
    swEls.model.innerHTML = list
      .map((id) => `<option value="${esc(id)}"${id === swMember.model ? ' selected' : ''}>${esc(id)}</option>`)
      .join('');
    if (list.indexOf(swMember.model) < 0) {
      swEls.model.insertAdjacentHTML('afterbegin',
        `<option value="${esc(swMember.model)}" selected>${esc(swMember.model)}（当前，不在列表里）</option>`);
    }
    swEls.hint.textContent = '共 ' + list.length + ' 个模型' +
      (j.cached ? '（缓存）' : '（刚拉取）') + '，选好后点应用。';
  } catch (e) {
    swEls.hint.textContent = '拉取失败：' + e.message;
  }
}

swEls.refresh.addEventListener('click', () => loadModels(true));
swEls.apply.addEventListener('click', async () => {
  if (!swMember) return;
  const body = {
    id: swMember.id,
    model: swEls.model.value,
    effort: swEls.effort.value,
    fallback: swEls.fallback.value,
  };
  swEls.apply.disabled = true;
  try {
    const r = await fetch('/api/member/switch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await r.json();
    if (!j.ok) { alert(j.error || '切换失败'); return; }
    modal.classList.add('hidden');
    membersRendered = false;
    membersEl.innerHTML = '';
    poll();
  } catch (e) {
    alert('切换失败：' + e.message);
  } finally {
    swEls.apply.disabled = false;
  }
});

const drawing = Object.fromEntries(['Setup', 'Current', 'Choice', 'Consent', 'Import', 'Remove', 'Feedback']
  .map(name => [name, document.getElementById('drawing' + name)]));
let editedMember;

function renderDrawingSetup(m) {
  const choices = m?.image_choices || [];
  drawing.Setup.hidden = !choices.length;
  drawing.Feedback.textContent = '';
  if (!choices.length) return;
  drawing.Choice.replaceChildren(...choices.map((c, i) => new Option(c.model + ' · ' + new URL(c.endpoint).host, i)));
  const imported = choices.findIndex(c => c.endpoint === m.image_model?.endpoint);
  drawing.Choice.selectedIndex = Math.max(0, imported);
  drawing.Current.textContent = imported < 0 ? '尚未导入绘图模型' : '已导入 ' + drawing.Choice.selectedOptions[0].textContent;
  drawing.Remove.hidden = !m.image_model;
  showDrawingConsent();
}
function showDrawingConsent() {
  const c = editedMember.image_choices[drawing.Choice.selectedIndex];
  drawing.Consent.textContent = `先在侧栏「密钥」保存 ${c.key_env}。导入后，每次点击生成都会使用此密钥，将描述和参考图发送到 ${new URL(c.endpoint).origin}，可能产生费用。`;
}
drawing.Choice.addEventListener('change', showDrawingConsent);
async function saveDrawing(remove) {
  const m = editedMember;
  const choice = remove ? null : m.image_choices[drawing.Choice.selectedIndex];
  drawing.Import.disabled = drawing.Remove.disabled = true;
  try {
    const r = await fetch('/api/config/image', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: m.id, image_model: choice})});
    const result = await r.json();
    if (!result.ok) throw new Error(result.error || '保存失败');
    m.image_model = choice;
    if (editedMember === m) renderDrawingSetup(m);
    await poll();
  } catch (error) {
    if (editedMember === m) drawing.Feedback.textContent = error.message;
  } finally {
    drawing.Import.disabled = drawing.Remove.disabled = false;
  }
}
drawing.Import.addEventListener('click', () => saveDrawing(false));
drawing.Remove.addEventListener('click', () => saveDrawing(true));

function fillMemberForm(m) {
  editedMember = m;
  renderDrawingSetup(m);
  editingId = m ? m.id : null;
  fP.preset.innerHTML = Object.entries(presets)
    .map(([k, v]) => `<option value="${k}">${esc(v.label)}</option>`).join('');
  if (m) fP.preset.value = presets[m.provider] ? m.provider : 'custom';
  fP.id.value = m ? m.id : '';
  fP.name.value = m ? m.name : '';
  fP.base.value = m ? m.base_url : '';
  fP.model.value = m ? m.model : '';
  fP.fb.value = m ? (m.fallback || '') : '';
  fP.style.value = m ? (m.style || '') : '简洁直接';
  fP.emoji.value = m ? (m.emoji || '🤖') : '🤖';
  fP.vision.checked = !!(m && m.vision);
  fP.key.value = '';
  fP.key.placeholder = m && m.key_set ? '已保存（留空则不修改）' : 'sk-...';
  fP.del.classList.toggle('hidden', !m);
  paintFace(document.getElementById('f_face'),
            m && m.avatar ? m.avatar + '?t=' + Date.now() : null,
            m ? ((m.emoji || '') || '?') : '?');
  fP.hint.textContent = m ? ('密钥名：' + (m.key_env || '') +
    (m.key_set ? '（已配置）' : '（未配置，填上面的 Key）')) : '';
  fP.id.disabled = !!m;
}

fP.preset.addEventListener('change', () => {
  const p = presets[fP.preset.value];
  if (!p) return;
  if (p.base_url) fP.base.value = p.base_url;
  if (p.models && p.models.length && !fP.model.value) {
    fP.model.value = p.models[0];
    fP.model.placeholder = p.models.join(' / ');
  }
});

fP.save.addEventListener('click', async () => {
  const body = {
    id: fP.id.value.trim(), name: fP.name.value.trim(),
    base_url: fP.base.value.trim(), model: fP.model.value.trim(),
    fallback: fP.fb.value.trim(), style: fP.style.value.trim(),
    emoji: fP.emoji.value.trim(), vision: fP.vision.checked,
    api_key: fP.key.value.trim(), preset: fP.preset.value,
  };
  if (editedMember && fP.preset.value === (presets[editedMember.provider] ? editedMember.provider : 'custom')) {
    body.provider = editedMember.provider;
    body.key_env = editedMember.key_env;
  } else if (presets[fP.preset.value] && presets[fP.preset.value].key_env) {
    body.key_env = presets[fP.preset.value].key_env;
    body.provider = fP.preset.value;
  }
  const r = await fetch('/api/config/member', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const j = await r.json();
  if (!j.ok) { alert(j.error || '保存失败'); return; }
  modal.classList.add('hidden');
  membersRendered = false;
  membersEl.innerHTML = '';
  poll();
});

fP.del.addEventListener('click', async () => {
  if (!editingId || !confirm('删除成员 ' + editingId + '？（不会删聊天记录）')) return;
  const r = await fetch('/api/config/member/delete', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: editingId }),
  });
  const j = await r.json();
  if (!j.ok) { alert(j.error || '删除失败'); return; }
  modal.classList.add('hidden');
  membersRendered = false;
  membersEl.innerHTML = '';
  poll();
});

async function renderKeyList() {
  const r = await fetch('/api/config');
  const cfg = await r.json();
  const box = document.getElementById('k_list');
  const rows = (cfg.members || []).map((m) => {
    const state = m.key_set ? '✓ 已配置' : '✗ 未配置';
    return `<div style="margin:3px 0">${esc(m.name)} → <code>${esc(m.key_env || '')}</code> ${state}</div>`;
  });
  box.innerHTML = '<div style="margin-bottom:6px">成员用到的密钥：</div>' + rows.join('');
}

document.getElementById('k_save').addEventListener('click', async () => {
  const env = document.getElementById('k_env').value.trim();
  const value = document.getElementById('k_value').value.trim();
  const r = await fetch('/api/config/key', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ env, value }),
  });
  const j = await r.json();
  if (!j.ok) { alert(j.error || '保存失败'); return; }
  document.getElementById('k_value').value = '';
  renderKeyList();
  alert('已保存到本机 keys.json');
});

async function ensureConfig() {
  const r = await fetch('/api/config');
  const cfg = await r.json();
  presets = cfg.presets || {};
  return cfg;
}

document.getElementById('addMemberBtn').addEventListener('click', async () => {
  await ensureConfig();
  openModal('member');
});

document.getElementById('f_roster').addEventListener('click', async () => {
  if (!confirm('导入 6 个示例成员？（只有人设和接口地址，没有密钥；模型 ID 可能要根据你的账号改）')) return;
  const j = await (await fetch('/api/config/roster', { method: 'POST', body: '{}' })).json();
  if (!j.ok) { alert(j.error || '导入失败'); return; }
  alert('新增 ' + j.added + ' 个成员，现在共 ' + j.total + ' 个。\n\n' + (j.hint || ''));
  modal.classList.add('hidden');
  membersRendered = false;
  membersEl.innerHTML = '';
  poll();
});
document.getElementById('keysBtn').addEventListener('click', async () => {
  await ensureConfig();
  openModal('keys');
});
document.getElementById('modalClose').addEventListener('click', () => modal.classList.add('hidden'));
modal.addEventListener('click', (e) => { if (e.target === modal) modal.classList.add('hidden'); });

async function loadOps() {
  const statsBox = document.getElementById('statsBox');
  const auditBox = document.getElementById('auditBox');
  statsBox.textContent = '统计中…';
  auditBox.textContent = '读取中…';
  try {
    const s = await (await fetch('/api/stats')).json();
    const max = Math.max(1, ...(s.by_member || []).map((x) => x[1]));
    const rows = (s.by_member || []).map(([name, tok]) => {
      const meta = memberMeta[name] || {};
      const w = Math.round((tok / max) * 100);
      return `<div style="display:flex;align-items:center;gap:8px;margin:3px 0">
        <span style="width:96px;color:${meta.color || 'inherit'}">${esc(name)}</span>
        <span class="bar" style="width:${w}%;min-width:2px;flex:0 0 auto"></span>
        <span>${tok}</span></div>`;
    }).join('');
    statsBox.innerHTML =
      `<div style="margin-bottom:6px">累计 <b>${s.total_tokens}</b> tokens · ${s.rooms} 个房间文件</div>` +
      (rows || '<div class="dim">还没有数据</div>');
  } catch (e) { statsBox.textContent = '统计失败：' + e.message; }

  try {
    const a = await (await fetch('/api/audit')).json();
    const rows = (a.rows || []).slice(0, 80).map((r) =>
      `<div class="${r.result === 'ok' ? 'ok' : 'bad'}">${esc((r.ts || '').slice(5))}
       ${esc(r.member || '')} · ${esc(r.action || '')}
       ${esc((r.path || '').slice(-42))} → ${esc(r.result || '')}</div>`).join('');
    auditBox.innerHTML = rows || '<div class="dim">还没有工具调用记录</div>';
  } catch (e) { auditBox.textContent = '读取失败：' + e.message; }
}

document.getElementById('opsBtn').addEventListener('click', async () => {
  modal.classList.remove('hidden');
  modalTitle.textContent = '运维';
  memberForm.classList.add('hidden');
  keysForm.classList.add('hidden');
  document.getElementById('opsForm').classList.remove('hidden');
  document.getElementById('backupBox').textContent = '';
  await loadOps();
});

document.getElementById('backupBtn').addEventListener('click', async () => {
  const box = document.getElementById('backupBox');
  box.textContent = '备份中…';
  const j = await (await fetch('/api/backup', { method: 'POST' })).json();
  box.textContent = j.ok
    ? `已备份：${j.file}（${j.size_kb} KB）`
    : ('备份失败：' + (j.error || '未知'));
});

async function loadTasks() {
  const box = document.getElementById('taskList');
  try {
    const j = await (await fetch('/api/tasks')).json();
    const tasks = j.tasks || [];
    if (!tasks.length) {
      box.innerHTML = '<div class="dim">任务板是空的</div>';
      return;
    }
    box.innerHTML = tasks.map((t) => {
      const done = t.status === 'done';
      const cls = done ? 'ok' : (t.status === 'doing' ? '' : 'bad');
      return `<div class="${cls}" style="display:flex;gap:8px;align-items:center;padding:3px 0">
        <span style="min-width:22px">#${t.id}</span>
        <span style="flex:1;${done ? 'text-decoration:line-through;opacity:.6' : ''}">${esc(t.title)}
          ${t.files && t.files.length ? `<span class="dim"> · 文件：${esc(t.files.join('、'))}</span>` : ''}
        </span>
        <span class="dim">${done ? '已完成' : (t.status === 'doing' ? '进行中' : '待认领')}
          ${t.owner ? '· ' + esc(t.owner) : ''}</span>
        ${done ? '' : `<button class="btn-ghost" style="padding:1px 7px;font-size:11px" data-done="${t.id}">完成</button>`}
        <button class="btn-ghost" style="padding:1px 7px;font-size:11px" data-del="${t.id}">删</button>
      </div>`;
    }).join('');
    box.querySelectorAll('[data-done]').forEach((b) => b.addEventListener('click', async () => {
      await fetch('/api/tasks/complete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: b.dataset.done }) });
      loadTasks();
    }));
    box.querySelectorAll('[data-del]').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('删除任务 #' + b.dataset.del + '？')) return;
      await fetch('/api/tasks/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: b.dataset.del }) });
      loadTasks();
    }));
  } catch (e) {
    box.textContent = '读取失败：' + e.message;
  }
}

document.getElementById('tasksBtn').addEventListener('click', () => {
  modal.classList.remove('hidden');
  modalTitle.textContent = '任务板';
  memberForm.classList.add('hidden');
  keysForm.classList.add('hidden');
  document.getElementById('opsForm').classList.add('hidden');
  document.getElementById('tasksForm').classList.remove('hidden');
  loadTasks();
});

document.getElementById('t_add').addEventListener('click', async () => {
  const title = document.getElementById('t_title').value.trim();
  if (!title) return;
  await fetch('/api/tasks/add', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title, files: document.getElementById('t_files').value.trim() }),
  });
  document.getElementById('t_title').value = '';
  document.getElementById('t_files').value = '';
  loadTasks();
});

/* ---------- 设置页 / 头像上传 ---------- */
let meUser = { name: '主人', avatar: null };

function paintFace(el, url, fallbackText) {
  el.innerHTML = url ? `<img src="${url}" alt="">` : esc(fallbackText || '');
}

function bindAvatarUpload({ inputId, clearId, previewId, who, onDone }) {
  const input = document.getElementById(inputId);
  const clear = document.getElementById(clearId);
  const preview = document.getElementById(previewId);
  input.addEventListener('change', () => {
    const f = input.files && input.files[0];
    if (!f) return;
    if (f.size > 3 * 1024 * 1024) { alert('图片太大（上限 3 MB）'); return; }
    const reader = new FileReader();
    reader.onload = async () => {
      const wid = typeof who === 'function' ? who() : who;
      if (!wid) { alert('先填成员 ID'); return; }
      const r = await fetch('/api/avatar', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: wid, data: reader.result }),
      });
      const j = await r.json();
      if (!j.ok) { alert(j.error || '上传失败'); return; }
      paintFace(preview, j.url + '?t=' + Date.now(), '');
      if (onDone) onDone(j.url);
    };
    reader.readAsDataURL(f);
    input.value = '';
  });
  clear.addEventListener('click', async () => {
    const wid = typeof who === 'function' ? who() : who;
    if (!wid) return;
    await fetch('/api/avatar/remove', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: wid }),
    });
    paintFace(preview, null, '');
    membersRendered = false;
    membersEl.innerHTML = '';
    poll();
  });
}

async function openSettings() {
  modal.classList.remove('hidden');
  modalTitle.textContent = '设置';
  memberForm.classList.add('hidden');
  keysForm.classList.add('hidden');
  document.getElementById('opsForm').classList.add('hidden');
  document.getElementById('tasksForm').classList.add('hidden');
  document.getElementById('settingsForm').classList.remove('hidden');

  const cfg = await (await fetch('/api/config')).json();
  const s = cfg.settings || {};
  const user = (await (await fetch('/api/state?room=living')).json()).user || meUser;
  meUser = user;
  document.getElementById('s_user_name').value = user.name || '主人';
  paintFace(document.getElementById('s_user_face'), user.avatar, '你');
  document.getElementById('s_max_tokens').value = s.max_tokens || 600;
  document.getElementById('s_tool_rounds').value = s.max_tool_rounds || 6;
  document.getElementById('s_ctx_budget').value = s.ctx_budget || 24000;
  document.getElementById('s_ctx_entry').value = s.ctx_entry_max || 6000;
  document.getElementById('s_temperature').value = s.temperature || 0.9;
  document.getElementById('s_roast').value = s.roast_rounds || 2;
  document.getElementById('s_read').value = s.acl_read_roots || '';
  document.getElementById('s_write').value = s.acl_write_roots || '';
  document.getElementById('s_deny').value = s.acl_deny || '';
  document.getElementById('s_net').checked = s.net_enabled !== false;
  document.getElementById('s_shell').checked = !!s.shell_enabled;
  document.getElementById('s_shell_timeout').value = s.shell_timeout || 20;
}

document.getElementById('summaryBtn').addEventListener('click', async () => {
  const btn = document.getElementById('summaryBtn');
  const old = btn.textContent;
  btn.textContent = '提炼中…';
  btn.disabled = true;
  try {
    const r = await fetch('/api/summarize', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ room: currentRoom }),
    });
    const j = await r.json();
    if (!j.ok) alert(j.error || '提炼失败');
    else poll();
  } finally {
    btn.textContent = old;
    btn.disabled = false;
  }
});

document.getElementById('settingsBtn').addEventListener('click', openSettings);

document.getElementById('s_save').addEventListener('click', async () => {
  const body = {
    user_name: document.getElementById('s_user_name').value.trim(),
    max_tokens: document.getElementById('s_max_tokens').value,
    max_tool_rounds: document.getElementById('s_tool_rounds').value,
    ctx_budget: document.getElementById('s_ctx_budget').value,
    ctx_entry_max: document.getElementById('s_ctx_entry').value,
    temperature: document.getElementById('s_temperature').value,
    roast_rounds: document.getElementById('s_roast').value,
    acl_read_roots: document.getElementById('s_read').value,
    acl_write_roots: document.getElementById('s_write').value,
    acl_deny: document.getElementById('s_deny').value,
    net_enabled: document.getElementById('s_net').checked,
    shell_enabled: document.getElementById('s_shell').checked,
    shell_timeout: document.getElementById('s_shell_timeout').value,
  };
  const r = await fetch('/api/settings', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const j = await r.json();
  if (!j.ok) { alert(j.error || '保存失败'); return; }
  alert('设置已保存（权限类改动立即生效）');
  modal.classList.add('hidden');
  membersRendered = false;
  membersEl.innerHTML = '';
  poll();
});

bindAvatarUpload({ inputId: 's_user_file', clearId: 's_user_clear',
                    previewId: 's_user_face', who: 'me' });
bindAvatarUpload({ inputId: 'f_file', clearId: 'f_clear',
                    previewId: 'f_face', who: () => editingId });

poll();
setInterval(poll, 1200);


/* ---------- 写权限申请 ---------- */
const reqBtn = document.getElementById('reqBtn');
const reqBadge = document.getElementById('reqBadge');
const reqList = document.getElementById('reqList');
const reqRecent = document.getElementById('reqRecent');

async function loadRequests() {
  const r = await fetch('/api/requests');
  const j = await r.json();
  const pend = j.pending || [];
  if (pend.length) {
    reqBadge.textContent = pend.length;
    reqBadge.classList.remove('hidden');
  } else {
    reqBadge.classList.add('hidden');
  }
  if (!pend.length) {
    reqList.innerHTML = '<div class="dim">没有待处理的申请</div>';
  } else {
    reqList.innerHTML = pend.map((x) => `
      <div class="req-item">
        <div><b>${esc(x.member)}</b> 申请写 <span class="path">${esc(x.path)}</span>
          <span class="dim">· ${esc(x.ts)}</span></div>
        <div class="reason">${esc(x.reason || '（没写理由）')}</div>
        <button class="btn-ghost" data-act="allow_once" data-id="${x.id}">仅一次</button>
        <button class="btn-ghost" data-act="allow_always" data-id="${x.id}">长期允许</button>
        <button class="btn-ghost" data-act="deny" data-id="${x.id}">拒绝</button>
      </div>`).join('');
    reqList.querySelectorAll('button[data-act]').forEach((b) => {
      b.addEventListener('click', () => decideRequest(b.dataset.id, b.dataset.act));
    });
  }
  const recent = (j.recent || []).filter((x) => x.status !== 'pending').slice(0, 8);
  reqRecent.innerHTML = recent.map((x) =>
    `${esc(x.ts)} · ${esc(x.member)} · ${esc(x.status === 'allowed' ? '已批' : '已拒')}
     ${esc(x.grant === 'once' ? '（一次）' : '')} ${esc(x.path)}`).join('<br>') || '（暂无）';
}

async function decideRequest(id, action) {
  const r = await fetch('/api/requests/decide', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: Number(id), action }),
  });
  const j = await r.json();
  if (!j.ok) { alert(j.error || '操作失败'); return; }
  loadRequests();
  if (action === 'allow_always') { membersRendered = false; membersEl.innerHTML = ''; }
}

reqBtn.addEventListener('click', async () => {
  modal.classList.remove('hidden');
  modalTitle.textContent = '写权限申请';
  memberForm.classList.add('hidden');
  keysForm.classList.add('hidden');
  document.getElementById('opsForm').classList.add('hidden');
  document.getElementById('tasksForm').classList.add('hidden');
  document.getElementById('settingsForm').classList.add('hidden');
  document.getElementById('reqForm').classList.remove('hidden');
  await loadRequests();
});