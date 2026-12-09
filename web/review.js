(() => {
  const el = (id) => document.getElementById(id);
  const desk = el('reviewDesk');
  const brief = el('reviewBrief');
  const choices = el('reviewChoices');
  const results = el('reviewResults');
  const go = el('reviewGo');
  const errorEl = el('reviewError');
  let options, run, loading = false, submitting = false, timer, opening = 0;
  const selected = new Map();
  const cards = new Map();
  const statusLabels = { queued: '排队中', running: '评审中', done: '已完成', error: '未完成' };
  const number = (n) => n.toLocaleString();

  function node(tag, cls, text) {
    const item = document.createElement(tag);
    if (cls) item.className = cls;
    if (text !== undefined) item.textContent = text;
    return item;
  }

  function avatar(model) {
    const face = node('span', 'review-avatar', model.emoji || model.name.slice(0, 1));
    face.setAttribute('aria-hidden', 'true');
    if (model.avatar) {
      const image = node('img');
      image.alt = '';
      image.addEventListener('load', () => face.replaceChildren(image));
      image.src = model.avatar;
    }
    return face;
  }

  function modelLabel(model) {
    const label = node('span', 'review-model');
    label.append(node('strong', '', model.name), node('span', 'review-model-id', model.model));
    return label;
  }

  async function request(path, data) {
    const response = await fetch('/api/review' + path, data ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    } : {});
    const payload = await response.json();
    if (!response.ok || !payload.ok) throw new Error(payload.error || '请求失败');
    return payload;
  }

  function showError(message) {
    errorEl.textContent = message;
    errorEl.hidden = !message;
  }

  function updateForm() {
    if (!options) return;
    const { min, max, max_brief, max_output } = options;
    const count = selected.size;
    const length = Array.from(brief.value).length;
    el('reviewChars').textContent = `${number(length)} / ${number(max_brief)} 字符`;
    brief.setAttribute('aria-invalid', String(length > max_brief));
    el('reviewPickHelp').textContent = `已选 ${count} 个 · 每轮选 ${min}–${max} 个模型`;
    el('reviewSpend').textContent = count
      ? `最多 ${count} 次调用 · 共 ${number(count * max_output)} 输出 token`
      : `每个模型调用一次 · 单次最多 ${number(max_output)} 输出 token`;
    go.disabled = loading || submitting || !!run?.running || !brief.value.trim() || length > max_brief || count < min;
    go.firstChild.nodeValue = run?.running ? '评审进行中 ' : submitting ? '正在提交 ' : '开始评审 ';
    choices.querySelectorAll('input').forEach((input) => {
      input.disabled = input.dataset.ready !== 'true' || (!input.checked && count >= max);
    });
  }

  function renderOptions(payload) {
    options = payload;
    const available = new Map(payload.models.filter((m) => m.ready).map((m) => [m.id, m.model]));
    for (const [id, model] of selected) if (available.get(id) !== model) selected.delete(id);
    choices.replaceChildren();
    if (!available.size) {
      choices.append(node('p', 'review-note', '在成员设置中添加模型和 API Key 后即可选择。'));
    } else if (available.size < payload.min) {
      choices.append(node('p', 'review-note', '请再配置至少一个评审模型。'));
    }
    for (const model of payload.models) {
      const label = node('label', 'review-choice');
      const checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.dataset.ready = model.ready;
      checkbox.checked = selected.has(model.id);
      checkbox.addEventListener('change', () => {
        if (checkbox.checked) selected.set(model.id, model.model);
        else selected.delete(model.id);
        updateForm();
      });
      label.append(checkbox, avatar(model), modelLabel(model));
      if (!model.ready) label.append(node('span', 'review-note review-key', '缺少密钥'));
      choices.append(label);
    }
    updateForm();
  }

  function renderRun(next) {
    if (run?.id !== next?.id) {
      results.replaceChildren();
      cards.clear();
      el('reviewSource').parentNode.open = false;
    }
    run = next;
    if (!run) {
      el('reviewStatus').textContent = '';
      el('reviewUsage').textContent = '';
    }
    el('reviewEmpty').hidden = !!run;
    el('reviewRun').hidden = !run;
    if (run) {
      el('reviewSource').textContent = run.brief;
      let done = 0, failed = 0, tokens = 0, reported = 0;
      for (const row of run.results) {
        if (row.status === 'done') done++;
        if (row.status === 'error') failed++;
        if (Number.isInteger(row.tokens)) { tokens += row.tokens; reported++; }
        let item = cards.get(row.id);
        if (!item) {
          const card = node('article', 'review-result');
          const header = node('header', 'review-result-head');
          const badge = node('span', 'review-badge');
          const body = node('p', 'review-body');
          const meta = node('p', 'review-note');
          header.append(avatar(row), modelLabel(row), badge);
          card.append(header, body, meta);
          results.append(card);
          item = { card, badge, body, meta };
          cards.set(row.id, item);
        }
        if (item.card.dataset.status === row.status) continue;
        item.card.dataset.status = row.status;
        item.badge.textContent = statusLabels[row.status];
        item.body.textContent = row.text || row.error || (row.status === 'queued' ? '等待空闲通道…' : '正在阅读简报…');
        item.meta.textContent = [
          Number.isInteger(row.tokens) ? `${number(row.tokens)} tokens` : '',
          Number.isFinite(row.elapsed) ? `${row.elapsed} 秒` : '',
          row.truncated ? '回复已截断' : '',
        ].filter(Boolean).join(' · ');
      }
      const total = run.results.length;
      el('reviewProgress').max = total;
      el('reviewProgress').value = done + failed;
      const status = `${run.running ? '评审进行中' : '本轮已结束'} · ${done}/${total} 份意见${failed ? ` · ${failed} 项失败` : ''}`;
      if (el('reviewStatus').textContent !== status) el('reviewStatus').textContent = status;
      el('reviewUsage').textContent = reported ? `${number(tokens)} 已报告 tokens` : '';
    }
    updateForm();
  }

  function schedule(delay = 1100) {
    clearTimeout(timer);
    if (desk.open) timer = setTimeout(refresh, delay);
  }

  async function refresh() {
    const current = opening;
    try {
      const data = await request('');
      if (!desk.open || current !== opening) return;
      renderRun(data.run);
    } catch {
      if (!desk.open || current !== opening) return;
      el('reviewStatus').textContent = '暂时无法读取评审进度，正在重连…';
      schedule(3000);
      return;
    }
    if (run?.running) schedule();
  }

  el('reviewOpen').addEventListener('click', async () => {
    const current = ++opening;
    loading = true;
    updateForm();
    desk.showModal();
    showError('');
    await Promise.all([
      request('/options').then((payload) => {
        if (desk.open && current === opening) renderOptions(payload);
      }).catch(() => {
        if (desk.open && current === opening) showError('模型列表读取失败，请返回聊天后重新打开。');
      }),
      refresh(),
    ]);
    if (desk.open && current === opening) {
      loading = false;
      updateForm();
    }
  });
  el('reviewClose').addEventListener('click', () => desk.close());
  desk.addEventListener('close', () => { clearTimeout(timer); opening++; });
  brief.addEventListener('input', updateForm);
  el('reviewForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (go.disabled) return;
    submitting = true;
    showError('');
    updateForm();
    try {
      const data = await request('', { brief: brief.value, reviewers: Array.from(selected, ([id, model]) => ({ id, model })) });
      renderRun(data.run);
      schedule(200);
    } catch (err) {
      showError(err.message);
      schedule(200);
      try { renderOptions(await request('/options')); } catch { /* Keep the previous selection visible. */ }
    } finally {
      submitting = false;
      updateForm();
    }
  });
})();
