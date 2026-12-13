const sourceLabel = {
  incoming: '收到', outgoing: 'MaiBot 已发出', action: '桌面交互',
};

function mount(ctx) {
  const sheet = ctx.ui.sheet({ title: '接管会话' });
  const header = ctx.ui.rowbar();
  const channel = ctx.ui.h('select', 'coo-takeover-select');
  channel.setAttribute('aria-label', '会话');
  const status = ctx.ui.h('span', 'coo-takeover-status');
  status.setAttribute('role', 'status');
  const openShellBtn = ctx.ui.button('打开独立桌面窗口', { size: 'sm', variant: 'primary' });
  openShellBtn.addEventListener('click', async () => {
    openShellBtn.disabled = true;
    try {
      await ctx.invoke('open-shell', ['chat']);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      openShellBtn.disabled = false;
    }
  }, { signal: ctx.signal });
  const openDressBtn = ctx.ui.button('装扮', { size: 'sm' });
  openDressBtn.addEventListener('click', async () => {
    openDressBtn.disabled = true;
    try {
      await ctx.invoke('open-shell', ['dress']);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      openDressBtn.disabled = false;
    }
  }, { signal: ctx.signal });
  header.append(channel, status, openShellBtn, openDressBtn);

  const older = ctx.ui.button('更早消息', { size: 'sm' });
  older.hidden = true;
  const rows = ctx.ui.h('ol', 'coo-takeover-history');
  rows.setAttribute('aria-label', '已同步消息');
  const form = ctx.ui.h('form', 'coo-takeover-compose');
  const input = ctx.ui.h('textarea', 'coo-takeover-input');
  input.setAttribute('aria-label', '发给 MaiBot');
  input.placeholder = '发给 MaiBot';
  input.maxLength = 8000;
  input.rows = 2;
  const submit = ctx.ui.button('发送', { variant: 'primary' });
  submit.type = 'submit';
  form.append(input, submit);
  sheet.body.append(header, older, rows, form);
  ctx.root.append(sheet.el);

  let selected = '';
  let view = null;
  let history = [];
  let draftId = null;
  let busy = false;
  let sending = false;
  let displayKey = '';
  const date = new Intl.DateTimeFormat(ctx.language, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });

  function controls() {
    const enabled = view?.mode === 'active' && view.paired && view.active === view.target && !sending;
    input.disabled = !enabled;
    submit.disabled = !enabled;
    older.disabled = busy;
    older.hidden = !view?.more;
  }

  function line(item) {
    const row = ctx.ui.h('li', 'coo-takeover-row is-' + item.direction);
    const top = ctx.ui.h('div', 'coo-takeover-label');
    const source = item.action === 'touch' ? 'Coo 桌宠交互'
      : item.origin === 'desktop' && item.direction === 'incoming'
        ? '桌面发言' : sourceLabel[item.direction] ?? item.direction;
    const time = ctx.ui.h('time', null, date.format(new Date(item.timestamp)));
    time.dateTime = item.timestamp;
    top.append(ctx.ui.h('strong', null, source), time);
    row.append(top, ctx.ui.h('p', 'coo-takeover-text', item.text));
    const questionId = 'action:' + item.id;
    if (item.action === 'pet_ask' && questionId === view.question) {
      const options = ctx.ui.h('div', 'coo-takeover-options');
      for (const choice of item.options ?? []) {
        const option = ctx.ui.button(choice, { size: 'sm' });
        option.addEventListener('click', () => {
          for (const b of options.querySelectorAll('button')) b.disabled = true;
          void send(choice, 'answer-' + item.id, questionId).then((ok) => {
            if (!ok) for (const b of options.querySelectorAll('button')) b.disabled = false;
          });
        }, { signal: ctx.signal });
        options.append(option);
      }
      row.append(options);
    }
    if (item.media?.length) {
      const downloads = ctx.ui.h('div', 'coo-takeover-options');
      for (const part of item.media) {
        const button = ctx.ui.button(part.type === 'image' ? '查看图片' : '读取附件', { size: 'sm' });
        button.addEventListener('click', async () => {
          button.disabled = true;
          try {
            const blob = await ctx.invokeBinary('media', [item.cursor, part.part]);
            if (ctx.signal.aborted) return;
            const url = URL.createObjectURL(blob);
            ctx.own({ dispose: () => URL.revokeObjectURL(url) });
            if (blob.type.startsWith('image/')) ctx.ui.lightbox(url);
            else {
              const link = ctx.ui.h('a', null, '保存附件');
              link.href = url;
              link.download = 'MaiBot-' + item.seq + '-' + part.part;
              button.replaceWith(link);
            }
          } catch (error) {
            status.textContent = error.message;
          } finally {
            button.disabled = false;
          }
        }, { signal: ctx.signal });
        downloads.append(button);
      }
      row.append(downloads);
    }
    return row;
  }

  function show(keepPosition) {
    const signature = history.map((msg) => msg.seq).join(',') + '|' + selected + '|' + view?.question + '|' + view?.epoch;
    if (displayKey === signature) return;
    displayKey = signature;
    const height = rows.scrollHeight;
    const wasNearBottom = height - rows.clientHeight - rows.scrollTop < 40;
    rows.replaceChildren(...history.map(line));
    if (keepPosition) rows.scrollTop += rows.scrollHeight - height;
    else if (wasNearBottom) rows.scrollTop = rows.scrollHeight;
  }

  async function refresh(earlier = false) {
    if (busy || ctx.signal.aborted) return;
    busy = true;
    controls();
    const before = earlier ? history[0]?.cursor : undefined;
    try {
      const page = await ctx.invoke('history', [selected, before]);
      if (ctx.signal.aborted) return;
      const newOptions = page.conversations.map((room) => [room.id, room.id === page.target ? '陪伴私聊' : room.label]);
      if (page.target && !newOptions.some(([id]) => id === page.target)) newOptions.unshift([page.target, '陪伴私聊']);
      if (JSON.stringify(newOptions) !== channel.dataset.rooms) {
        channel.dataset.rooms = JSON.stringify(newOptions);
        channel.replaceChildren(...newOptions.map(([id, label]) => {
          const option = ctx.ui.h('option', null, label);
          option.value = id;
          return option;
        }));
      }
      if (view && (view.active !== page.active || view.epoch !== page.epoch)) {
        history = [];
        earlier = false;
      }
      selected = page.active;
      channel.value = selected;
      if (earlier) history = [...page.messages, ...history];
      else {
        const bySequence = new Map(history.map((row) => [row.seq, row]));
        for (const row of page.messages) bySequence.set(row.seq, row);
        history = [...bySequence.values()].sort((a, b) => a.seq - b.seq);
      }
      if (!earlier && view?.active === page.active && history.length > page.messages.length) page.more = view.more;
      view = page;
      const state = page.mode === 'disabled' ? 'MaiBot 已停用接管，请使用原对话台'
        : !page.online ? '等待 MaiBot 连接'
        : page.paired ? 'MaiBot 接管中' : '等待陪伴私聊绑定';
      const pending = page.pending ? ' · 待确认 ' + page.pending + ' 条' : '';
      status.textContent = page.error || state + pending;
      show(earlier);
    } catch (error) {
      if (!ctx.signal.aborted) status.textContent = '会话同步暂时不可用。';
    } finally {
      busy = false;
      controls();
    }
  }

  async function send(text, id, action) {
    if (sending || !text.trim()) return false;
    sending = true;
    controls();
    try {
      await ctx.invoke('send', [{ id, text, action }]);
      status.textContent = '等待 MaiBot 接收';
      return true;
    } catch (error) {
      status.textContent = error.message;
      return false;
    } finally {
      sending = false;
      controls();
    }
  }

  channel.addEventListener('change', () => {
    selected = channel.value;
    history = [];
    view = null;
    show(false);
    void refresh();
  }, { signal: ctx.signal });
  older.addEventListener('click', () => void refresh(true), { signal: ctx.signal });
  input.addEventListener('input', () => { draftId = null; }, { signal: ctx.signal });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const text = input.value;
    draftId ??= crypto.randomUUID();
    if (await send(text, draftId)) {
      input.value = '';
      draftId = null;
      void refresh();
    }
  }, { signal: ctx.signal });
  void refresh();
  ctx.interval(() => void refresh(), 1400);
}

export default { panels: { chat: { mount } } };
