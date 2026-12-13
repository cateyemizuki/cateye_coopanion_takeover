import { createRequire } from 'node:module';
import { basename, join } from 'node:path';

const POLL_MS = 5000;
const RETURN_GRACE_MS = 20000;
const ENDED_EVENT_TTL_MS = 90000;
const MIN_ENDED_GAME_SEC = 900;

const DEFAULT_IGNORE = new Set([
  '',
  'explorer.exe',
  'shellexperiencehost.exe',
  'startmenuexperiencehost.exe',
  'searchhost.exe',
  'searchapp.exe',
  'lockapp.exe',
  'logonui.exe',
  'consent.exe',
  'credentialuibroker.exe',
  'applicationframehost.exe',
  'textinputhost.exe',
  'dwm.exe',
  'coopanion.exe',
  'takeovershell.exe',
  '1password.exe',
  'keepass.exe',
  'keepassxc.exe',
  'bitwarden.exe',
  'enpass.exe',
  'lastpass.exe',
]);

const PRIVATE_TITLE_RE = /\b(inprivate|incognito|private browsing|password|passkey|vault)\b|无痕|隐私模式|隐私浏览|密码管理器|支付密码|收银台/i;
const SENSITIVE_TOKEN_RE = /https?:\/\/\S+|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[a-f0-9]{24,}\b/gi;

const KNOWN_GAMES = new Map([
  ['yuanshen.exe', '原神'],
  ['genshinimpact.exe', '原神'],
  ['starrail.exe', '崩坏：星穹铁道'],
  ['zenlesszonezero.exe', '绝区零'],
  ['client-win64-shipping.exe', '鸣潮'],
  ['narakabladepoint.exe', '永劫无间'],
  ['league of legends.exe', '英雄联盟'],
  ['leagueclientux.exe', '英雄联盟'],
  ['valorant-win64-shipping.exe', '无畏契约'],
  ['cs2.exe', 'Counter-Strike 2'],
  ['dota2.exe', 'Dota 2'],
  ['r5apex.exe', 'Apex Legends'],
  ['r5apex_dx12.exe', 'Apex Legends'],
  ['tslgame.exe', 'PUBG'],
  ['eldenring.exe', '艾尔登法环'],
  ['b1-win64-shipping.exe', '黑神话：悟空'],
  ['cyberpunk2077.exe', '赛博朋克 2077'],
  ['bg3.exe', '博德之门 3'],
  ['bg3_dx11.exe', '博德之门 3'],
  ['monsterhunterwilds.exe', '怪物猎人：荒野'],
  ['monsterhunterworld.exe', '怪物猎人：世界'],
  ['monsterhunterrise.exe', '怪物猎人：崛起'],
  ['sekiro.exe', '只狼'],
  ['palworld-win64-shipping.exe', '幻兽帕鲁'],
  ['stardew valley.exe', '星露谷物语'],
  ['terraria.exe', '泰拉瑞亚'],
  ['hollow_knight.exe', '空洞骑士'],
  ['celeste.exe', '蔚蓝'],
  ['hades.exe', '黑帝斯'],
  ['hades2.exe', '黑帝斯 II'],
  ['isaac-ng.exe', '以撒的结合'],
  ['slaythespire.exe', '杀戮尖塔'],
  ['balatro.exe', '小丑牌'],
  ['minecraft.windows.exe', 'Minecraft'],
  ['javaw.exe', 'Minecraft'],
  ['overwatch.exe', '守望先锋'],
  ['wow.exe', '魔兽世界'],
  ['ffxiv_dx11.exe', '最终幻想 14'],
  ['deltaforceclient-win64-shipping.exe', '三角洲行动'],
  ['uagame.exe', '暗区突围：无限'],
  ['calabiyau-win64-shipping.exe', '卡拉彼丘'],
  ['arknights.exe', '明日方舟'],
  ['endfield.exe', '明日方舟：终末地'],
  ['steam.exe', 'Steam'],
  ['epicgameslauncher.exe', 'Epic Games'],
  ['wegame.exe', 'WeGame'],
]);

const KNOWN_DEV = new Map([
  ['code.exe', 'VS Code'],
  ['cursor.exe', 'Cursor'],
  ['windsurf.exe', 'Windsurf'],
  ['antigravity.exe', 'Antigravity'],
  ['devenv.exe', 'Visual Studio'],
  ['rider64.exe', 'Rider'],
  ['pycharm64.exe', 'PyCharm'],
  ['idea64.exe', 'IntelliJ IDEA'],
  ['webstorm64.exe', 'WebStorm'],
  ['goland64.exe', 'GoLand'],
  ['clion64.exe', 'CLion'],
  ['windowsterminal.exe', '终端'],
  ['powershell.exe', 'PowerShell'],
  ['pwsh.exe', 'PowerShell'],
  ['cmd.exe', '命令提示符'],
  ['blender.exe', 'Blender'],
  ['photoshop.exe', 'Photoshop'],
  ['afterfx.exe', 'After Effects'],
  ['premiere pro.exe', 'Premiere Pro'],
  ['obs64.exe', 'OBS Studio'],
  ['unity.exe', 'Unity'],
  ['unrealeditor.exe', 'Unreal Engine'],
]);

const KNOWN_BROWSER = new Set([
  'chrome.exe',
  'msedge.exe',
  'firefox.exe',
  'brave.exe',
  'vivaldi.exe',
  'opera.exe',
  'arc.exe',
  '360chrome.exe',
]);

const KNOWN_MEDIA = new Map([
  ['potplayermini64.exe', 'PotPlayer'],
  ['potplayermini.exe', 'PotPlayer'],
  ['vlc.exe', 'VLC'],
  ['mpv.exe', 'mpv'],
  ['cloudmusic.exe', '网易云音乐'],
  ['qqmusic.exe', 'QQ 音乐'],
  ['spotify.exe', 'Spotify'],
  ['bilibili.exe', '哔哩哔哩'],
]);

const KNOWN_CHAT = new Map([
  ['qq.exe', 'QQ'],
  ['wechat.exe', '微信'],
  ['weixin.exe', '微信'],
  ['discord.exe', 'Discord'],
  ['telegram.exe', 'Telegram'],
  ['slack.exe', 'Slack'],
]);

const MEDIA_TITLE_RE = /bilibili|哔哩哔哩|youtube|twitch|虎牙|斗鱼|爱奇艺|腾讯视频|优酷|netflix|番剧|直播/i;
const GAME_EXE_HINT_RE = /(-win64-shipping|game|launcher|client)\b/i;

function loadKoffi(repoRoot) {
  if (process.platform !== 'win32') return null;
  const bases = [
    repoRoot && join(repoRoot, 'package.json'),
    repoRoot && join(repoRoot, 'node_modules', 'cortico-world-desktop-pet', 'package.json'),
    import.meta.url,
  ].filter(Boolean);
  for (const base of bases) {
    try {
      const req = createRequire(base);
      return req('koffi');
    } catch {
      // Try next resolution base.
    }
  }
  return null;
}

function createWin32Reader(koffi) {
  const PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;
  const MONITOR_DEFAULTTONEAREST = 2;
  const user32 = koffi.load('user32.dll');
  const kernel32 = koffi.load('kernel32.dll');

  const GetForegroundWindow = user32.func('intptr_t __stdcall GetForegroundWindow()');
  const GetWindowTextW = user32.func('int __stdcall GetWindowTextW(intptr_t hwnd, void *buf, int maxCount)');
  const GetWindowThreadProcessId = user32.func('uint32_t __stdcall GetWindowThreadProcessId(intptr_t hwnd, void *pid)');
  const GetWindowRect = user32.func('int __stdcall GetWindowRect(intptr_t hwnd, void *rect)');
  const MonitorFromWindow = user32.func('intptr_t __stdcall MonitorFromWindow(intptr_t hwnd, uint32_t flags)');
  const GetMonitorInfoW = user32.func('int __stdcall GetMonitorInfoW(intptr_t hmon, void *info)');
  const GetLastInputInfo = user32.func('int __stdcall GetLastInputInfo(void *lii)');

  const OpenProcess = kernel32.func('intptr_t __stdcall OpenProcess(uint32_t access, int inherit, uint32_t pid)');
  const QueryFullProcessImageNameW = kernel32.func(
    'int __stdcall QueryFullProcessImageNameW(intptr_t handle, uint32_t flags, void *buf, void *size)',
  );
  const CloseHandle = kernel32.func('int __stdcall CloseHandle(intptr_t handle)');
  const GetTickCount = kernel32.func('uint32_t __stdcall GetTickCount()');

  const titleBuf = Buffer.alloc(512);
  const pathBuf = Buffer.alloc(1024);
  const pidBuf = Buffer.alloc(4);
  const sizeBuf = Buffer.alloc(4);
  const rectBuf = Buffer.alloc(16);
  const monBuf = Buffer.alloc(40);
  const liiBuf = Buffer.alloc(8);

  return () => {
    liiBuf.writeUInt32LE(8, 0);
    let idleSec = 0;
    if (GetLastInputInfo(liiBuf)) {
      const tick = GetTickCount() >>> 0;
      const last = liiBuf.readUInt32LE(4) >>> 0;
      idleSec = Math.max(0, Math.floor(((tick - last) >>> 0) / 1000));
    }

    const hwnd = GetForegroundWindow();
    if (!hwnd) return { process: '', title: '', fullscreen: false, idleSec };

    const titleLen = GetWindowTextW(hwnd, titleBuf, 255);
    const title = titleLen > 0 ? titleBuf.subarray(0, titleLen * 2).toString('utf16le').replace(/\0.*$/, '').trim() : '';

    pidBuf.writeUInt32LE(0, 0);
    GetWindowThreadProcessId(hwnd, pidBuf);
    const pid = pidBuf.readUInt32LE(0);
    let procName = '';
    if (pid > 0) {
      const handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
      if (handle) {
        try {
          sizeBuf.writeUInt32LE(511, 0);
          if (QueryFullProcessImageNameW(handle, 0, pathBuf, sizeBuf)) {
            const chars = sizeBuf.readUInt32LE(0);
            if (chars > 0) {
              const full = pathBuf.subarray(0, chars * 2).toString('utf16le');
              procName = basename(full).toLowerCase();
            }
          }
        } finally {
          CloseHandle(handle);
        }
      }
    }

    let fullscreen = false;
    if (GetWindowRect(hwnd, rectBuf)) {
      const hmon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
      if (hmon) {
        monBuf.writeUInt32LE(40, 0);
        if (GetMonitorInfoW(hmon, monBuf)) {
          const wl = rectBuf.readInt32LE(0), wt = rectBuf.readInt32LE(4);
          const wr = rectBuf.readInt32LE(8), wb = rectBuf.readInt32LE(12);
          const ml = monBuf.readInt32LE(4), mt = monBuf.readInt32LE(8);
          const mr = monBuf.readInt32LE(12), mb = monBuf.readInt32LE(16);
          fullscreen = (wr - wl) >= (mr - ml) - 8 && (wb - wt) >= (mb - mt) - 8;
        }
      }
    }

    return { process: procName, title, fullscreen, idleSec };
  };
}

function sanitizeTitle(rawTitle) {
  return String(rawTitle || '')
    .replace(SENSITIVE_TOKEN_RE, '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 80);
}

function browserLabel(title) {
  if (!title) return '浏览器';
  const cleaned = title
    .replace(/\s*[-–—|]\s*(Google Chrome|Microsoft Edge|Mozilla Firefox|Brave|Vivaldi|Opera|Arc).*$/i, '')
    .trim();
  return (cleaned || title).slice(0, 48);
}

function classify(proc, title, fullscreen) {
  if (KNOWN_GAMES.has(proc)) {
    const label = KNOWN_GAMES.get(proc);
    if (proc === 'steam.exe' || proc === 'epicgameslauncher.exe' || proc === 'wegame.exe') {
      return { category: 'other', label };
    }
    return { category: 'game', label };
  }
  if (KNOWN_DEV.has(proc)) {
    return { category: 'dev', label: KNOWN_DEV.get(proc) };
  }
  if (KNOWN_MEDIA.has(proc)) {
    return { category: 'media', label: KNOWN_MEDIA.get(proc) };
  }
  if (KNOWN_CHAT.has(proc)) {
    return { category: 'chat', label: KNOWN_CHAT.get(proc) };
  }
  if (KNOWN_BROWSER.has(proc)) {
    const isMedia = MEDIA_TITLE_RE.test(title);
    return { category: isMedia ? 'media' : 'browser', label: browserLabel(title) };
  }
  if (fullscreen && proc && !proc.startsWith('windows')) {
    return { category: 'game', label: title.slice(0, 40) || proc.replace(/\.exe$/i, '') };
  }
  if (GAME_EXE_HINT_RE.test(proc) && !KNOWN_DEV.has(proc)) {
    return { category: 'game', label: title.slice(0, 40) || proc.replace(/\.exe$/i, '') };
  }
  const stem = proc.replace(/\.exe$/i, '');
  return { category: 'other', label: (title.split(/\s[-–—|]\s/).pop() || stem || '应用').slice(0, 40) };
}

export class ActivityWatcher {
  constructor(context, host) {
    this.context = context;
    this.host = host;
    this.timer = null;
    this.reader = null;
    this.current = null;
    this.lastSentKey = '';
    this.lastSentAt = 0;
    this.recentEvent = null;
    this.pausedGame = null;
    this.snapshotValue = null;
  }

  start() {
    if (this.context.cfg?.activityEnabled === false || process.platform !== 'win32') return;
    const koffi = loadKoffi(this.context.repoRoot);
    if (!koffi) {
      this.host?.log?.debug?.('桌面活动感知未启用：未能加载 koffi');
      return;
    }
    try {
      this.reader = createWin32Reader(koffi);
    } catch (error) {
      this.host?.log?.warn?.('桌面活动感知初始化失败，已降级关闭', { error: error?.message });
      return;
    }
    this.sample();
    this.timer = setInterval(() => this.sample(), POLL_MS);
    this.timer.unref?.();
  }

  stop() {
    clearInterval(this.timer);
    this.timer = null;
    this.reader = null;
  }

  ignoreSet() {
    const extra = Array.isArray(this.context.cfg?.activityIgnoreProcesses)
      ? this.context.cfg.activityIgnoreProcesses
      : [];
    const set = new Set(DEFAULT_IGNORE);
    for (const item of extra) {
      if (typeof item === 'string' && item.trim()) set.add(item.trim().toLowerCase());
    }
    return set;
  }

  sample() {
    if (!this.reader) return;
    let raw;
    try {
      raw = this.reader();
    } catch {
      return;
    }
    const now = Date.now();
    const proc = String(raw.process || '').toLowerCase();
    const ignore = this.ignoreSet();
    if (ignore.has(proc) || PRIVATE_TITLE_RE.test(raw.title || '')) {
      this.maybeEmitPausedGameEnd(now);
      this.snapshotValue = { private: true, idle_sec: raw.idleSec };
      return;
    }

    const title = sanitizeTitle(raw.title);
    const { category, label } = classify(proc, title, Boolean(raw.fullscreen));
    const appKey = `${proc}:${category === 'browser' || category === 'media' ? label : proc}`;

    if (this.current && this.current.appKey === appKey) {
      this.current.title = title;
      this.current.fullscreen = Boolean(raw.fullscreen);
      this.current.idleSec = raw.idleSec;
      this.current.lastSeen = now;
    } else if (this.pausedGame && this.pausedGame.appKey === appKey && now - this.pausedGame.pausedAt <= RETURN_GRACE_MS) {
      // Returned to the same game after a brief Alt-Tab; preserve session continuity.
      this.current = { ...this.pausedGame, title, fullscreen: Boolean(raw.fullscreen), idleSec: raw.idleSec, lastSeen: now };
      this.pausedGame = null;
    } else {
      if (this.current && this.current.category === 'game') {
        this.pausedGame = { ...this.current, pausedAt: now };
      } else {
        this.maybeEmitPausedGameEnd(now);
      }
      this.current = {
        appKey,
        sessionKey: `${proc}:${now}`,
        process: proc,
        label,
        title,
        category,
        fullscreen: Boolean(raw.fullscreen),
        idleSec: raw.idleSec,
        startedAt: now,
        lastSeen: now,
      };
    }

    if (this.pausedGame && this.current.appKey !== this.pausedGame.appKey) {
      this.maybeEmitPausedGameEnd(now);
    }

    const durationSec = Math.max(0, Math.floor((now - this.current.startedAt) / 1000));
    const activeEvent = this.recentEvent && now - this.recentEvent.at < ENDED_EVENT_TTL_MS
      ? this.recentEvent.payload
      : null;

    this.snapshotValue = {
      private: false,
      process: this.current.process,
      label: this.current.label,
      title: this.current.title,
      category: this.current.category,
      fullscreen: this.current.fullscreen,
      idle_sec: this.current.idleSec,
      duration_sec: durationSec,
      session_key: this.current.sessionKey,
      ...(activeEvent ? { recent_event: activeEvent } : {}),
    };
  }

  maybeEmitPausedGameEnd(now) {
    if (!this.pausedGame) return;
    if (now - this.pausedGame.pausedAt < RETURN_GRACE_MS) return;
    const dur = Math.floor((this.pausedGame.pausedAt - this.pausedGame.startedAt) / 1000);
    if (dur >= MIN_ENDED_GAME_SEC) {
      this.recentEvent = {
        at: now,
        payload: {
          kind: 'ended',
          key: this.pausedGame.sessionKey,
          label: this.pausedGame.label,
          category: 'game',
          duration_sec: dur,
        },
      };
    }
    this.pausedGame = null;
  }

  pollPayload() {
    if (!this.snapshotValue) return null;
    const now = Date.now();
    const key = JSON.stringify([
      this.snapshotValue.private,
      this.snapshotValue.process,
      this.snapshotValue.label,
      this.snapshotValue.category,
      this.snapshotValue.recent_event?.key || '',
    ]);
    if (key !== this.lastSentKey || now - this.lastSentAt >= 15000) {
      this.lastSentKey = key;
      this.lastSentAt = now;
      return this.snapshotValue;
    }
    return null;
  }
}
