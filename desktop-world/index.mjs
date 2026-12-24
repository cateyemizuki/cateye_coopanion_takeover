import { randomUUID, timingSafeEqual } from 'node:crypto';
import { mkdir, readFile, writeFile, rename } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { ActivityWatcher } from './activity_watcher.mjs';
import { NativeHandoff } from './handoff.mjs';
import { NativeRenderer } from './native_renderer.mjs';
import { ShellLauncher, SHELL_SHA256 } from './shell_launcher.mjs';
import { ShellServer } from './shell_server.mjs';

const ID = 'cateye-coopanion-takeover';
const PROMPT = fileURLToPath(new URL('./ENV_PROMPT.md', import.meta.url));
const NATIVE_INPUTS = new Set(['desktop-pet.message', 'desktop-pet.speech', 'desktop-pet.answer']);
const ACCESS_KEY = 'COOPANION_TAKEOVER_ACCESS_TOKEN';
const MAX_PENDING = 64;
const TOUCH_QUIET_MS = 1000;
const TOUCH_TTL_MS = 30000;
const TOUCH_VERBS = { poke: '被戳', pet: '被摸', drop: '被拎起又放下', throw: '被拎起后抛出', crash: '落地时撞' };
const TOUCH_PREFIX = '【来自 Coo（Coopanion）·桌宠交互】';
const DEFAULTS = {
  enabled: false,
  localPort: 8770,
  consolePort: 17788,
  autoOpenShell: true,
  activityEnabled: true,
  activityIgnoreProcesses: [],
  shellRepo: 'cateyemizuki/cateye_coopanion_takeover',
  shellSha256: SHELL_SHA256,
  shellReleaseBaseUrl: '',
};

function touchText({ counts }) {
  const actions = Object.entries(counts).map(([kind, n]) => {
    const unit = kind === 'poke' || kind === 'pet' ? '下' : '次';
    return TOUCH_VERBS[kind] + '了' + (n === 1 ? '一' : n) + unit;
  });
  if (counts.drop || counts.throw) actions.push('对方已松手');
  return TOUCH_PREFIX + '你' + actions.join('，') + '。';
}

function iso(value) {
  const time = typeof value === 'number' || /^\d+(?:\.\d+)?$/.test(String(value))
    ? new Date(Number(value) * 1000) : new Date(value);
  return Number.isFinite(time.valueOf()) ? time.toISOString() : new Date().toISOString();
}

function readable(segments) {
  return (segments ?? []).map((part) => {
    if (part.type === 'text') return String(part.data ?? '');
    if (part.type === 'reply') return '〔引用〕' + String(part.data?.target_message_content ?? '');
    if (part.type === 'forward') return '〔转发〕' + (Array.isArray(part.data)
      ? part.data.map((row) => readable(row.content)).join('\n') : '');
    return '〔' + (part.type || '片段') + '〕';
  }).join('');
}

function listMedia(segments) {
  const parts = [];
  function collect(value) {
    if (Array.isArray(value)) value.forEach(collect);
    else if (value && typeof value === 'object') {
      if (value.media && (!value.media.expires || value.media.expires * 1000 > Date.now())) parts.push(value.media);
      collect(value.content);
      if (Array.isArray(value.data)) collect(value.data);
    }
  }
  collect(segments);
  return parts;
}

function mediaType(header) {
  if (header[0] === 0x89 && header.subarray(1, 4).toString() === 'PNG') return 'image/png';
  if (header[0] === 0xff && header[1] === 0xd8) return 'image/jpeg';
  if (header.subarray(0, 3).toString() === 'GIF') return 'image/gif';
  if (header.subarray(8, 12).toString() === 'WEBP') return 'image/webp';
  if (header.subarray(8, 12).toString() === 'WAVE') return 'audio/wav';
  return 'application/octet-stream';
}

class TakeoverWorld {
  id = ID;
  mode = 'unknown';
  online = false;
  nativeReady = false;
  target = '';
  busy = false;
  error = '';
  lastEnvHash = '';
  needEnvResend = true;
  autoOpenedShell = false;
  lastActivityAt = Date.now();
  lastThinking = false;
  saveChain = Promise.resolve();

  constructor(context) {
    this.context = context;
    this.path = join(context.dataDir, 'coopanion-takeover-state.json');
  }

  async start(host) {
    this.host = host;
    this.renderer = new NativeRenderer(
      this.context,
      host,
      (touch) => this.noteTouch(touch),
      (tab) => this.openShell(tab),
    );
    this.shellLauncher = new ShellLauncher(this.context, host);
    this.shellServer = new ShellServer(this);
    this.activityWatcher = new ActivityWatcher(this.context, host);
    this.activityWatcher.start();
    this.abort = new AbortController();
    await mkdir(this.context.dataDir, { recursive: true });
    try {
      this.state = JSON.parse(await readFile(this.path, 'utf-8'));
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      this.state = { instance: randomUUID(), epoch: '', after: 0, nativeAfter: 0, pending: [], native: null, rooms: {} };
    }
    this.mode = this.state.mode || 'unknown';
    const newest = this.host.store.range({ source: ID, limit: 1 })[0];
    if (newest?.meta?.epoch === this.state.epoch) {
      this.state.after = Math.max(this.state.after, newest.meta.row.seq);
      this.rememberRoom(newest.meta.row);
    }
    this.handoff = new NativeHandoff(this.context.cfg.consolePort, this.state,
      () => this.save(), () => this.host.store.latestCursor());

    await this.shellServer.start();
    if (process.platform === 'win32' && this.context.cfg.autoOpenShell !== false && this.mode !== 'disabled') {
      this.autoOpenedShell = true;
      void this.openShell('chat').catch((err) => {
        this.host.log.warn('启动独立桌面壳失败，可稍后在扩展面板手动打开', { error: err?.message });
      });
    }
    this.schedule(0);
  }

  async stop() {
    clearTimeout(this.timer);
    this.abort?.abort();
    await this.work;
    this.activityWatcher?.stop();
    await this.shellLauncher?.stop();
    await this.shellServer?.stop();
    await this.renderer.stop();
    await this.saveChain;
  }

  async readDisplayName() {
    try {
      const cfg = JSON.parse(await readFile(join(this.context.botDir, 'config.json'), 'utf8'));
      return String(cfg.displayName || '桌宠');
    } catch {
      return '桌宠';
    }
  }

  openNativeCoo(path = '') {
    process.send?.({ type: 'companion:open', path: typeof path === 'string' ? path : '' });
  }

  async openShell(tab = 'chat') {
    if (!this.shellServer?.port) await this.shellServer.start();
    const displayName = await this.readDisplayName();
    const url = this.shellServer.entryUrl(tab);
    return this.shellLauncher.open(url, {
      dark: this.renderer?.theme() === 'dark',
      title: `MaiBot · ${displayName}陪伴台`,
    });
  }

  save() {
    const contents = JSON.stringify(this.state);
    const persist = async () => {
      if (contents === this.saved) return;
      const temp = this.path + '.tmp';
      await writeFile(temp, contents);
      await rename(temp, this.path);
      this.saved = contents;
    };
    const next = this.saveChain.then(persist, persist);
    this.saveChain = next;
    return next;
  }

  nextPollDelay() {
    if (this.lastThinking || this.state.pending.length > 0) return 1000;
    const idleSec = this.activityWatcher?.snapshotValue?.idle_sec ?? 0;
    const quietMs = Date.now() - this.lastActivityAt;
    if (quietMs < 30000) return 1000;
    if (quietMs < 300000 && idleSec < 180) return 2500;
    return 5000;
  }

  bumpActivity(wakeMs = 0) {
    this.lastActivityAt = Date.now();
    if (wakeMs > 0 && this.timer && this.nextPoll > Date.now() + wakeMs) {
      this.schedule(wakeMs);
    }
  }

  schedule(delay) {
    if (this.abort.signal.aborted) return;
    clearTimeout(this.timer);
    for (const item of this.state.pending) {
      if (!item.touch || item.touch.held || item.text) continue;
      const left = item.touch.at + TOUCH_QUIET_MS - Date.now();
      if (left > 0) delay = Math.min(delay, left);
    }
    this.nextPoll = Date.now() + delay;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.work = this.tick()
        .then((more) => this.schedule(more ? 0 : this.nextPollDelay()))
        .catch((error) => {
          this.error = error.message;
          this.online = false;
          this.nativeReady = false;
          this.lastThinking = false;
          this.renderer.setThinking(false);
          this.schedule(2500);
        });
    }, delay);
  }

  async call(op, args) {
    try {
      const response = await fetch('http://127.0.0.1:' + this.context.cfg.localPort + '/v1/' + op, {
        method: 'POST', redirect: 'error',
        signal: AbortSignal.any([this.abort.signal, AbortSignal.timeout(11500)]),
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + this.context.secret(ACCESS_KEY) },
        body: JSON.stringify(args),
      });
      return response.ok ? await response.json() : { ok: false, error: 'http_' + response.status };
    } catch {
      return { ok: false, error: 'transport_unavailable' };
    }
  }

  async tick() {
    if (this.mode !== 'disabled' && !this.nativeReady) this.nativeReady = await this.handoff.take();
    const isReady = this.mode === 'active' && this.nativeReady && this.renderer.ready();
    const env = isReady ? await this.renderer.environmentContext() : null;
    const pollArgs = { epoch: this.state.epoch, after: this.state.after, ready: isReady };
    let sentEnv = false;
    if (env) {
      pollArgs.env_hash = env.hash;
      if (this.needEnvResend || this.lastEnvHash !== env.hash) {
        pollArgs.env = env;
        sentEnv = true;
      }
    }
    if (isReady && this.activityWatcher) {
      const activity = this.activityWatcher.pollPayload();
      if (activity) pollArgs.activity = activity;
    }
    const page = await this.call('poll', pollArgs);
    this.online = page.ok === true;
    if (!this.online) {
      this.renderer.setThinking(false);
      if (this.mode === 'active' && this.nativeReady) await this.captureNativeInput();
      return false;
    }
    if (page.need_env === true) {
      this.needEnvResend = true;
    } else if (sentEnv && env) {
      this.lastEnvHash = env.hash;
      this.needEnvResend = false;
    }
    this.mode = page.mode;
    this.state.mode = page.mode;
    // A gesture belongs to the current desktop session. Never replay it after a handoff.
    this.state.pending = this.state.pending.filter((item) => !item.touch ||
      (page.mode === 'active' && page.paired && item.touch.target === page.target &&
       Date.now() - item.touch.at < TOUCH_TTL_MS));
    if (page.mode === 'disabled') {
      this.paired = false;
      this.target = '';
      this.autoOpenedShell = false;
      await this.renderer.stop();
      await this.handoff.release();
      this.nativeReady = false;
      this.lastEnvHash = '';
      this.needEnvResend = true;
      this.error = '';
      await this.save();
      return false;
    }
    this.nativeReady = await this.handoff.take();
    if (this.nativeReady && page.paired) {
      await this.renderer.prepare();
      await this.handoff.parkStock();
      this.renderer.openWindow();
      if (!this.autoOpenedShell && process.platform === 'win32' && this.context.cfg.autoOpenShell !== false) {
        this.autoOpenedShell = true;
        void this.openShell('chat').catch(() => {});
      }
    }
    this.target = page.target;
    this.paired = page.paired === true;
    this.lastThinking = Boolean(isReady && this.paired && page.thinking === true);
    this.renderer.setThinking(this.lastThinking);
    if (this.lastThinking || page.rows.length > 0) this.lastActivityAt = Date.now();
    if (isReady && this.paired) await this.renderer.syncSleep(page.sleep ?? 'unknown');
    if (page.epoch !== this.state.epoch) {
      this.state.epoch = page.epoch;
      this.state.after = 0;
      this.state.rooms = {};
    }
    for (const row of page.rows) {
      if (row.seq <= this.state.after) continue;
      await this.host.pushEvent({ source: ID, senderKey: page.epoch + ':' + row.session, type: 'coopanion.takeover.record',
        ts: iso(row.timestamp), origin: 'internal', text: row.text || readable(row.segments),
        meta: { epoch: page.epoch, row } }, { deliver: false });
      this.rememberRoom(row);
      this.state.after = row.seq;
    }
    await this.save();
    if (this.nativeReady) await this.captureNativeInput();
    if (this.nativeReady && this.paired) await this.deliverOne(isReady);
    return page.more;
  }

  async captureNativeInput() {
    const until = Math.min(this.host.store.latestCursor(), this.state.nativeAfter + 250);
    if (until <= this.state.nativeAfter) return;
    const events = this.host.store.range({ source: 'desktop-pet', fromCursor: this.state.nativeAfter + 1, toCursor: until });
    for (const e of events) {
      if (!NATIVE_INPUTS.has(e.type) || e.meta?.dismissed) continue;
      if (this.state.pending.length >= MAX_PENDING) {
        await this.save();
        return;
      }
      const id = 'native:' + this.state.instance + ':' + e.cursor;
      if (this.state.pending.some((row) => row.id === id)) continue;
      const text = typeof e.meta?.text === 'string' ? e.meta.text : e.type === 'desktop-pet.answer' ? e.text : '';
      const media = (e.blobs ?? []).map((blob) => {
        const content = this.host.blob(blob.handle);
        if (!content || !/^(image|audio)\//.test(content.mime) || content.bytes.length > 1_450_000) return null;
        return { type: content.mime.startsWith('image/') ? 'image' : 'voice',
          base64: Buffer.from(content.bytes).toString('base64') };
      });
      if (media.length > 4 || media.includes(null)) {
        this.error = '原生消息含无法转发的附件，原文仍在桌宠记录中。';
      } else if (text || media.length) {
        this.state.pending.push({ id, text, media, action: e.type === 'desktop-pet.answer' ? e.meta?.action : undefined });
      }
      this.state.nativeAfter = e.cursor;
    }
    this.state.nativeAfter = until;
    await this.save();
  }

  noteTouch({ kind, count = 1, crashed }) {
    if (this.mode !== 'active' || !this.paired || !this.nativeReady) return;
    if (kind !== 'grab' && !Object.hasOwn(TOUCH_VERBS, kind)) return;
    const at = Date.now();
    let item = this.state.pending.find((row) => row.touch && !row.text &&
      row.touch.target === this.target && at - row.touch.at < TOUCH_TTL_MS);
    if (!item) {
      if (this.state.pending.length >= MAX_PENDING) return;
      item = { id: 'touch:' + randomUUID(), media: [], touch: { target: this.target, counts: {} } };
      this.state.pending.push(item);
    }
    const batch = item.touch;
    batch.at = at;
    // Drag, pointer cancellation and cross-display release all end in a drop or throw.
    // Never report grab on its own, no matter how long the pointer stays down.
    batch.held = kind === 'grab';
    if (kind !== 'grab') batch.counts[kind] = (batch.counts[kind] || 0) + count;
    if (crashed) batch.counts.crash = (batch.counts.crash || 0) + 1;
    this.lastActivityAt = at;
    if (!batch.held && this.timer && this.nextPoll > at + TOUCH_QUIET_MS) this.schedule(TOUCH_QUIET_MS);
  }

  async deliverOne(ready) {
    const next = this.state.pending.find((item) => !item.refused &&
      (!item.touch || (ready && !item.touch.held && Date.now() - item.touch.at >= TOUCH_QUIET_MS)));
    if (!next) return;
    if (next.touch && !next.text) {
      // Freeze before the first send: a retry must use identical text with the same input_id.
      next.text = touchText(next.touch);
      await this.save();
    }
    const result = await this.call('input', { input_id: next.id, text: next.text, media: next.media, action: next.action,
      touch: next.touch && { counts: next.touch.counts, at: next.touch.at } });
    if (result.ok) {
      this.state.pending.splice(this.state.pending.indexOf(next), 1);
      this.error = '';
    } else if (['host_rejected', 'invalid_input_id', 'input_id_conflict', 'invalid_content',
      'unsupported_media', 'empty_input', 'invalid_answer', 'delivery_uncertain'].includes(result.error)) {
      next.refused = result.error;
      this.error = 'MaiBot 未确认这条桌面输入，已保留在待发送记录中。';
    } else {
      return;
    }
    await this.save();
  }

  rememberRoom(row) {
    const saved = this.state.rooms[row.session];
    this.state.rooms[row.session] = row.label || saved || row.session;
  }

  history(session, before) {
    const active = typeof session === 'string' &&
      (Object.hasOwn(this.state.rooms, session) || session === this.target) ? session : this.target;
    const query = { source: ID, senderKey: this.state.epoch + ':' + active, limit: 61 };
    if (Number.isSafeInteger(before) && before > 0) query.toCursor = before - 1;
    const records = this.state.epoch && this.target ? this.host.store.range(query) : [];
    const messages = records.slice(-60).map((entry) => {
      const row = entry.meta.row;
      const touch = row.origin === 'desktop' && row.direction === 'incoming' && entry.text.startsWith(TOUCH_PREFIX);
      return { seq: row.seq, cursor: entry.cursor, id: row.id, direction: row.direction, origin: row.origin,
        timestamp: entry.ts, text: touch ? entry.text.slice(TOUCH_PREFIX.length).split('（', 1)[0] : entry.text,
        action: touch ? 'touch' : row.action, options: row.options,
        media: listMedia(row.segments) };
    });
    return { mode: this.mode, online: this.online, paired: Boolean(this.paired), active, target: this.target,
      epoch: this.state.epoch, question: this.renderer.question?.action ?? null,
      conversations: Object.entries(this.target ? this.state.rooms : {}).map(([id, label]) => ({ id, label })),
      messages, more: records.length > 60, pending: this.state.pending.length, error: this.error };
  }

  async media(cursor, part) {
    if (!Number.isSafeInteger(cursor) || !Number.isSafeInteger(part)) throw new Error('无效的附件。');
    const entry = this.host.store.get(cursor);
    const row = entry?.meta?.row;
    if (entry?.source !== ID || entry.meta.epoch !== this.state.epoch) throw new Error('附件已失效。');
    const item = listMedia(row.segments).find((media) => media.part === part);
    if (!item || item.size > 32 * 1024 * 1024) throw new Error('附件不可用或体积超限。');
    const chunks = [];
    let offset = 0;
    while (offset < item.size) {
      const result = await this.call('media', { epoch: this.state.epoch, seq: row.seq, part, offset });
      if (!result.ok || result.size !== item.size || result.offset !== offset || !result.data) {
        throw new Error('附件暂时读不到。');
      }
      chunks.push(result.data);
      offset += result.data.length;
    }
    const base64 = chunks.join('');
    if (base64.length !== item.size) throw new Error('附件不完整。');
    return { $binary: { mime: mediaType(Buffer.from(base64.slice(0, 32), 'base64')), base64 } };
  }

  async enqueue(input) {
    if (this.mode !== 'active' || !this.nativeReady) throw new Error('MaiBot 接管尚未确认。');
    if (typeof input?.id !== 'string' || !/^[\w-]{16,80}$/.test(input.id) ||
        typeof input.text !== 'string' || !input.text.trim() || input.text.length > 8000) {
      throw new Error('请输入 1 至 8000 字。');
    }
    if (input.action) {
      if (!this.online || !this.paired || this.state.pending.length >= MAX_PENDING) throw new Error('暂时无法提交选项。');
      this.renderer.answer(input.action, input.text);
      return { queued: true };
    }
    const id = 'panel:' + this.state.instance + ':' + input.id;
    if (!this.state.pending.some((item) => item.id === id)) {
      if (this.state.pending.length >= MAX_PENDING) throw new Error('待发送队列已满。');
      this.state.pending.push({ id, text: input.text, media: [], action: input.action });
      await this.save();
    }
    this.bumpActivity(150);
    return { queued: true };
  }

  nativeTool(request) {
    const secret = String(this.context.secret(ACCESS_KEY) || '');
    const actual = typeof request?.access === 'string' ? request.access : '';
    if (!secret || Buffer.byteLength(actual) !== Buffer.byteLength(secret) ||
        !timingSafeEqual(Buffer.from(actual), Buffer.from(secret))) {
      throw new Error('原生桌宠调用未授权。');
    }
    if (this.mode !== 'active' || !this.nativeReady || !this.online || !this.paired) {
      return {ok: false, error: '接管链路未就绪。'};
    }
    this.bumpActivity(250);
    return this.renderer.run(request);
  }

  tools() { return []; }

  envPromptVars() {
    return { 'coopanion.takeover.mode': this.mode === 'disabled' ? 'MaiBot 已明确停用接管，本机按原有方式处理对话。'
      : '桌面输入交给 MaiBot 决策，桌面只转发与展示同步结果。不要在本机生成 QQ 或桌面回复。' };
  }

  webUi() {
    return {
      panels: [{ id: 'chat', title: '接管会话' }],
      lamps: [{ label: 'MaiBot 接管', state: this.online ? 'online' : 'offline' }],
      invoke: async (panel, method, args) => {
        if (panel !== 'chat') throw new Error('无此面板。');
        if (method === 'history') return this.history(args[0], args[1]);
        if (method === 'send') return this.enqueue(args[0]);
        if (method === 'media') return this.media(args[0], args[1]);
        if (method === 'native-tool') return this.nativeTool(args[0]);
        if (method === 'native-health') return this.renderer.health();
        if (method === 'open-shell') return this.openShell(args[0] || 'chat');
        if (method === 'shell-status') return this.shellLauncher.status();
        if (method === 'open-native-coo') { this.openNativeCoo(args[0] || ''); return { ok: true }; }
        throw new Error('无此操作。');
      },
      promptDocs: [{
        key: 'worlds.' + ID + '.envPrompt', role: 'envPrompt', path: PROMPT, title: '接管规则',
        vars: [{ name: 'coopanion.takeover.mode', description: '当前接管状态' }],
      }],
    };
  }
}

export default {
  id: ID, label: 'MaiBot 接管', defaults: () => ({ ...DEFAULTS }),
  describe: {
    tools: [],
    events: [{ type: 'coopanion.takeover.record', description: { zh: '同步 MaiBot 会话记录（仅存储，不触发本机模型）。', en: 'Mirrors MaiBot conversation records without triggering the local model.' } }]
  },
  preflight(context) {
    if (!context.secret(ACCESS_KEY)) throw new Error('请设置 COOPANION_TAKEOVER_ACCESS_TOKEN。');
  },
  create: (context) => new TakeoverWorld(context),
};
