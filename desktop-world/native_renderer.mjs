import { createHash } from 'node:crypto';
import { readFile, rename, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { delimiter, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const NATIVE_TOOLS = new Set(['pet_say', 'pet_ask', 'pet_act', 'pet_move_to', 'pet_quiet']);

function merge(target, patch) {
  for (const [key, value] of Object.entries(patch ?? {})) {
    if (!Object.hasOwn(target, key)) continue;
    if (value && typeof value === 'object' && !Array.isArray(value) &&
        target[key] && typeof target[key] === 'object' && !Array.isArray(target[key])) {
      merge(target[key], value);
    } else {
      target[key] = value;
    }
  }
  return target;
}

function deepMergeInto(target, patch) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch)) return target;
  for (const [key, value] of Object.entries(patch)) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      if (!target[key] || typeof target[key] !== 'object' || Array.isArray(target[key])) {
        target[key] = {};
      }
      deepMergeInto(target[key], value);
    } else {
      target[key] = value;
    }
  }
  return target;
}

/**
 * Strip takeover-only runtime overrides before persisting desktop-pet preferences back to config.json,
 * so figure/skin/scale/theme/roam/sound changes made inside the takeover shell survive restarts cleanly.
 */
function sanitizePersistPatch(patch) {
  if (!patch || typeof patch !== 'object') return null;
  const clean = structuredClone(patch);
  delete clean.enabled;
  if (clean.window && typeof clean.window === 'object') {
    delete clean.window.enabled;
    if (Object.keys(clean.window).length === 0) delete clean.window;
  }
  if (clean.cua && typeof clean.cua === 'object') {
    delete clean.cua.enabled;
    if (Object.keys(clean.cua).length === 0) delete clean.cua;
  }
  return Object.keys(clean).length > 0 ? clean : null;
}

export class NativeRenderer {
  requests = new Map();
  persistChain = Promise.resolve();

  constructor(context, host, onTouch, onOpenShell) {
    this.context = context;
    this.host = host;
    this.onTouch = onTouch;
    this.onOpenShell = onOpenShell;
    this.cfg = null;
  }

  persistDesktopPetConfig(patch) {
    const clean = sanitizePersistPatch(patch);
    if (!clean) return;
    const configPath = join(this.context.botDir, 'config.json');
    const writeStep = async () => {
      try {
        const raw = await readFile(configPath, 'utf8');
        const doc = JSON.parse(raw);
        doc.worlds ??= {};
        doc.worlds['desktop-pet'] ??= {};
        deepMergeInto(doc.worlds['desktop-pet'], clean);
        const tmp = configPath + '.takeover.tmp';
        await writeFile(tmp, JSON.stringify(doc, null, 2) + '\n', 'utf8');
        await rename(tmp, configPath);
      } catch (error) {
        this.host?.log?.warn?.('写回桌宠装扮配置失败', { error: error?.message });
      }
    };
    this.persistChain = this.persistChain.then(writeStep, writeStep);
  }

  async prepare() {
    if (this.pet) return;
    const require = createRequire(join(this.context.repoRoot, 'package.json'));
    const entry = require.resolve('cortico-world-desktop-pet');
    const { desktopPetDefinition, DESKTOP_PET_DEFAULTS } = await import(pathToFileURL(entry).href);
    const deployment = JSON.parse(await readFile(join(this.context.botDir, 'config.json'), 'utf8'));
    const cfg = merge(structuredClone(DESKTOP_PET_DEFAULTS), deployment.worlds?.['desktop-pet']);
    cfg.enabled = true;
    cfg.window.enabled = false;
    // Keep the native visual renderer and interaction tools. Computer use is outside the takeover.
    cfg.cua.enabled = false;
    this.cfg = cfg;
    const definition = desktopPetDefinition({
      packRoots: () => (process.env.COOPANION_PACK_ROOTS ?? '').split(delimiter).filter(Boolean),
      controls: {
        openChat: () => {
          if (this.onOpenShell) void this.onOpenShell('chat');
          else process.send?.({ type: 'companion:open', path: '#/provider/world%3Acateye-coopanion-takeover/chat' });
        },
        openDress: () => {
          if (this.onOpenShell) void this.onOpenShell('dress');
          else process.send?.({ type: 'companion:open', path: '#/dress' });
        },
        openSettings: () => {
          if (this.onOpenShell) void this.onOpenShell('status');
          else process.send?.({ type: 'companion:open', path: '' });
        },
      },
      onDesktopChange: (shown) => {
        if (!shown) this.held = this.sleepApplied = false;
        process.send?.({ type: 'companion:pet-shown', shown });
      },
      onClickThroughChange: (on) => process.send?.({ type: 'companion:click-through', on }),
      language: () => deployment.language ?? 'zh',
    });
    const pet = definition.create({ ...this.context, cfg, persist: (patch) => {
      merge(cfg, patch);
      if (patch.skin) this.env = null;
      this.persistDesktopPetConfig(patch);
    } });
    // DesktopPetWorld 0.2 drops grab and delays the other touches by 2.5 s.
    // Observe the page gesture once, leaving native history and animation intact.
    const nativeTouch = pet.onTouch?.bind(pet);
    if (nativeTouch) {
      pet.onTouch = (msg) => {
        this.touched(msg.kind);
        if (cfg.touch.enabled) this.onTouch({ kind: msg.kind });
        return nativeTouch(msg);
      };
    }
    try {
      await pet.start({
        ...this.host,
        pushEvent: (event) => {
          // On versions without the page hook, use only the published touch batches.
          if (!nativeTouch && event.type === 'desktop-pet.touch' && event.meta?.touch) {
            this.touched(event.meta.touch.kind);
            this.onTouch(event.meta.touch);
          }
          if (event.type === 'desktop-pet.figure') {
            this.env = null;
            this.sleepApplied = false;
          }
          if (event.type === 'desktop-pet.answer' && this.question && this.question.id === event.meta?.askId) {
            const q = this.question;
            this.question = null;
            if (!event.meta.dismissed) {
              event = { ...event, meta: { ...event.meta, action: q.action,
                text: q.options[event.meta.index] ?? event.meta.text } };
            }
          }
          return this.host.pushEvent(event, { deliver: false });
        },
        pushDeferred() {},
        pushCandidate: undefined,
        cognition: undefined,
      });
    } catch (error) {
      await pet.stop();
      throw error;
    }
    this.pet = pet;
  }

  openWindow() {
    if (!this.opened && this.pet) {
      this.pet.openWindow();
      this.opened = true;
    }
  }

  async toggleWindow() {
    if (!this.pet) return { ok: false, onDesktop: false };
    const state = this.pet.petState?.();
    const invoke = this.pet.webUi?.()?.invoke;
    if (state?.onDesktop) {
      if (invoke) await invoke('pet', 'hideWindow', []);
      return { ok: true, onDesktop: false };
    }
    if (invoke) {
      // Match Coopanion main.cjs showPet(): closeWindow first because openWindow is a no-op while hidden host is still running.
      await invoke('pet', 'closeWindow', []);
      await invoke('pet', 'openWindow', []);
    } else {
      this.pet.openWindow?.();
    }
    this.opened = true;
    return { ok: true, onDesktop: true };
  }

  dressUrl() {
    const state = this.pet?.petState?.();
    const raw = state?.url || (this.cfg?.port ? `http://127.0.0.1:${this.cfg.port}` : '');
    if (!raw) return '';
    try {
      return new URL(raw).origin + '/dress';
    } catch {
      return '';
    }
  }

  theme() {
    return this.cfg?.theme === 'dark' ? 'dark' : 'light';
  }

  ready() {
    const state = this.pet?.petState();
    return Boolean(state?.connected && state?.inWindow && state?.onDesktop);
  }

  health() {
    const state = this.pet?.petState();
    return { ready: this.ready(), window: state?.window?.phase ?? null,
      nativeFigure: state?.skin?.figure ?? null, thinking: !!this.thinking,
      sleep: this.sleepState ?? 'unknown', sleepApplied: !!this.sleepApplied };
  }

  setThinking(on) {
    if (!this.pet || !!this.thinking === on) return;
    this.thinking = on;
    this.pet.onRunPhase({ state: on ? 'model' : 'idle', running: [],
      ...(on && { round: 1 }), enteredAt: new Date().toISOString() });
    if (!on) this.pet.onTurnEnded();
  }

  touched(kind) {
    this.held = kind === 'grab';
    this.sleepAfter = Date.now() + 1800;
    if (kind !== 'pet') this.sleepApplied = false;
  }

  async syncSleep(state) {
    this.sleepState = state;
    if (state === 'unknown' || this.held || this.thinking || !this.ready()) return;
    const sleep = state === 'asleep' || state === 'nap';
    if (sleep === !!this.sleepApplied || Date.now() < this.sleepAfter) return;
    // The figure's lasting sleep is released by stand. Never reset an unrelated pose on an awake poll.
    const act = this.pet.tools().find((tool) => tool.name === 'pet_act');
    if (!act) return;
    const result = await act.handler({ actions: [sleep ? 'sleep' : 'stand'] });
    if (result?.failed) {
      this.sleepAfter = Date.now() + 30000;
      this.host.log.warn('当前桌宠未能同步作息动作', { state });
      return;
    }
    this.sleepApplied = sleep;
  }

  answer(action, text) {
    const q = this.question;
    const index = q?.options.indexOf(text) ?? -1;
    if (!q || action !== q.action || index < 0 || this.pet?.ask?.id !== q.id) {
      throw new Error('这道桌宠提问已结束或选项已失效。');
    }
    this.pet.onAnswer({ askId: q.id, index }, 'chat');
  }

  async environmentContext() {
    if (!this.pet || typeof this.pet.envPromptVars !== 'function') return null;
    if (this.env) return this.env;
    try {
      const vars = await this.pet.envPromptVars();
      const state = this.pet.petState?.();
      const figure = String(state?.skin?.figure || '').trim();
      const body = String(vars?.['pet.body'] || '').trim();
      const vocab = String(vars?.['pet.vocab'] || '').trim();
      const moves = String(vars?.['pet.moves'] || '').trim();
      if (!vocab && !body && !moves) return null;
      const payload = { figure, body, vocab, moves };
      const hash = createHash('sha256').update(JSON.stringify(payload)).digest('hex').slice(0, 16);
      this.env = { hash, ...payload };
      return this.env;
    } catch {
      return null;
    }
  }

  run({id, name, arguments: args}) {
    if (typeof id !== 'string' || !/^native-[a-f0-9]{32}$/.test(id) || !NATIVE_TOOLS.has(name) ||
        !args || typeof args !== 'object' || Array.isArray(args)) {
      return {ok: false, error: '无效的原生桌宠调用。'};
    }
    if (!this.ready()) return {ok: false, error: '原生桌宠窗口尚未就绪。'};
    const key = JSON.stringify([name,args]);
    const previous = this.requests.get(id);
    if (previous) {
      return previous.key === key ? previous.result : {ok: false, error: '桌宠调用 ID 与参数不匹配。'};
    }
    const tool = this.pet.tools().find((candidate) => candidate.name === name);
    if (!tool) return {ok: false, error: '这个原生桌宠工具当前不可用。'};
    const result = this.execute(tool, args, id);
    this.requests.set(id,{key,result});
    if (this.requests.size > 100) this.requests.delete(this.requests.keys().next().value);
    return result;
  }

  async execute(tool, args, id) {
    try {
      this.setThinking(false);
      const result = await tool.handler(args, {callId: id, signal: AbortSignal.timeout(31000)});
      if (!result.failed && tool.name === 'pet_ask' && this.pet.ask) {
        const {id: askId, question, options} = this.pet.ask;
        this.question = { id: askId, action: 'action:' + id, options };
        return {ok: true, text: result.text, ask: {question, options, own: args.allowOwnAnswer !== false}};
      }
      if (this.sleepApplied && !result.failed) {
        this.sleepApplied = false;
        this.sleepAfter = Date.now() + 5000;
      }
      if (typeof result === 'string') return {ok: true, text: result};
      return result.failed ? {ok: false, error: result.text} : {ok: true, text: result.text};
    } catch (error) {
      this.host.log.warn('原生桌宠工具执行异常', {tool: tool.name, error: error.name});
      return {ok: false, error: '本机原生桌宠执行失败。'};
    }
  }

  async stop() {
    const current = this.pet;
    this.setThinking(false);
    this.question = this.env = null;
    this.sleepState = 'unknown';
    this.sleepApplied = this.held = false;
    this.sleepAfter = 0;
    this.pet = undefined;
    this.opened = false;
    this.requests.clear();
    if (current) await current.stop();
    await this.persistChain;
  }
}
