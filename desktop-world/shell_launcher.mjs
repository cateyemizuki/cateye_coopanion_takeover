import { createHash } from 'node:crypto';
import { spawn, execFile } from 'node:child_process';
import { existsSync, realpathSync } from 'node:fs';
import { copyFile, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);
const THIS_FILE = fileURLToPath(import.meta.url);
const HERE = dirname(existsSync(THIS_FILE) ? realpathSync(THIS_FILE) : THIS_FILE);

export const SHELL_VERSION = '0.2.0';
export const SHELL_SHA256 = '3b144a8dd6926b04736c799d1b7a7b960238626c242403bfc36c5bcc7cae0941';
const REQUIRED_FILES = [
  'TakeoverShell.exe',
  'Microsoft.Web.WebView2.Core.dll',
  'Microsoft.Web.WebView2.WinForms.dll',
  'WebView2Loader.dll',
];

function findCoopanionIcon(repoRoot) {
  const candidates = [
    repoRoot && join(repoRoot, 'app', 'icons', 'icon.ico'),
    repoRoot && join(dirname(repoRoot), 'app', 'icons', 'icon.ico'),
    process.env.LOCALAPPDATA && join(process.env.LOCALAPPDATA, 'Programs', 'Coopanion', 'resources', 'app', 'app', 'icons', 'icon.ico'),
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p)) || '';
}

function findDevBuildDir() {
  const candidates = [
    join(HERE, '..', 'shell', 'bin', 'Release', 'net48', 'win-x64'),
    join(HERE, '..', 'shell', 'bin', 'Debug', 'net48', 'win-x64'),
  ];
  return candidates.find((dir) => REQUIRED_FILES.every((f) => existsSync(join(dir, f)))) || '';
}

async function sha256File(filePath) {
  const buf = await readFile(filePath);
  return createHash('sha256').update(buf).digest('hex').toLowerCase();
}

export class ShellLauncher {
  constructor(context, host) {
    this.context = context;
    this.host = host;
    this.child = null;
    this.installing = null;
    this.lastError = '';
    this.source = 'none';
    this.cacheDir = join(context.dataDir, 'shell', 'v' + SHELL_VERSION);
    this.profileDir = join(context.dataDir, 'shell-profile');
  }

  exePath() {
    return join(this.cacheDir, 'TakeoverShell.exe');
  }

  hasCachedBinary() {
    return REQUIRED_FILES.every((f) => existsSync(join(this.cacheDir, f)));
  }

  status() {
    const cfg = this.context.cfg ?? {};
    return {
      platform: process.platform,
      supported: process.platform === 'win32',
      version: SHELL_VERSION,
      cached: this.hasCachedBinary(),
      running: Boolean(this.child && this.child.exitCode === null && !this.child.killed),
      source: this.source,
      cacheDir: this.cacheDir,
      shellRepo: String(cfg.shellRepo || ''),
      autoOpen: cfg.autoOpenShell !== false,
      error: this.lastError,
    };
  }

  async ensureBinary() {
    if (process.platform !== 'win32') {
      throw new Error('独立原生桌面壳目前仅支持 Windows。');
    }
    if (this.installing) return this.installing;
    this.installing = this._ensureBinaryImpl().finally(() => { this.installing = null; });
    return this.installing;
  }

  async _ensureBinaryImpl() {
    const devDir = findDevBuildDir();
    if (devDir) {
      // In local development, refresh cache from the freshly built Release/Debug output if newer or missing.
      const needSync = !this.hasCachedBinary() || (await sha256File(join(devDir, 'TakeoverShell.exe'))) !== (await sha256File(this.exePath()));
      if (needSync) {
        await mkdir(this.cacheDir, { recursive: true });
        for (const f of [...REQUIRED_FILES, 'TakeoverShell.exe.config']) {
          const src = join(devDir, f);
          if (existsSync(src)) await copyFile(src, join(this.cacheDir, f));
        }
      }
      this.source = 'local-build';
      this.lastError = '';
      return this.exePath();
    }

    if (this.hasCachedBinary()) {
      this.source = 'cache';
      this.lastError = '';
      return this.exePath();
    }

    // Plan A: Download verified release archive from GitHub Releases into context.dataDir/shell/v<version>
    const repo = String(this.context.cfg?.shellRepo || '').trim();
    const expectedSha = String(this.context.cfg?.shellSha256 || (repo === 'cateyemizuki/cateye_coopanion_takeover' && !this.context.cfg?.shellReleaseBaseUrl ? SHELL_SHA256 : '')).trim().toLowerCase();
    if (!repo || !/^[\w.-]+\/[\w.-]+$/.test(repo)) {
      const msg = '未找到本地桌面壳，且未配置有效的 GitHub 仓库（shellRepo）用于按需下载。';
      this.lastError = msg;
      throw new Error(msg);
    }

    if (!/^[a-f0-9]{64}$/.test(expectedSha)) {
      throw new Error('下载桌面壳前必须配置有效的 SHA-256 校验值。');
    }

    const tag = 'shell-v' + SHELL_VERSION;
    const baseUrl = String(this.context.cfg?.shellReleaseBaseUrl || '').trim()
      || `https://github.com/${repo}/releases/download/${tag}`;
    const zipUrl = `${baseUrl.replace(/\/+$/, '')}/TakeoverShell-win-x64.zip`;

    await mkdir(this.cacheDir, { recursive: true });
    const tmpZip = join(this.context.dataDir, 'shell', `TakeoverShell-${SHELL_VERSION}.tmp.zip`);
    const tmpStage = join(this.context.dataDir, 'shell', `stage-${SHELL_VERSION}`);
    await rm(tmpZip, { force: true });
    await rm(tmpStage, { recursive: true, force: true });

    try {
      this.host?.log?.info?.('正在按需拉取独立桌面壳', { url: zipUrl });
      const res = await fetch(zipUrl, { redirect: 'follow', signal: AbortSignal.timeout(45000) });
      if (!res.ok) throw new Error(`下载桌面壳失败 (HTTP ${res.status})`);
      const bytes = Buffer.from(await res.arrayBuffer());
      await writeFile(tmpZip, bytes);

      const actualSha = createHash('sha256').update(bytes).digest('hex').toLowerCase();
      if (actualSha !== expectedSha) {
        throw new Error(`桌面壳 SHA-256 校验不匹配（期望 ${expectedSha.slice(0, 12)}…，实际 ${actualSha.slice(0, 12)}…）`);
      }

      await mkdir(tmpStage, { recursive: true });
      await execFileAsync('powershell.exe', [
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
        `Expand-Archive -LiteralPath '${tmpZip.replace(/'/g, "''")}' -DestinationPath '${tmpStage.replace(/'/g, "''")}' -Force`,
      ], { timeout: 30000 });

      for (const f of REQUIRED_FILES) {
        if (!existsSync(join(tmpStage, f))) throw new Error(`桌面壳压缩包缺少必要文件：${f}`);
      }
      for (const f of [...REQUIRED_FILES, 'TakeoverShell.exe.config']) {
        const src = join(tmpStage, f);
        if (existsSync(src)) await copyFile(src, join(this.cacheDir, f));
      }
      this.source = 'github-release';
      this.lastError = '';
      return this.exePath();
    } catch (error) {
      this.lastError = error?.message || String(error);
      throw error;
    } finally {
      await rm(tmpZip, { force: true }).catch(() => {});
      await rm(tmpStage, { recursive: true, force: true }).catch(() => {});
    }
  }

  async open(url, { dark = false, title = 'MaiBot · 桌面陪伴台' } = {}) {
    const exe = await this.ensureBinary();
    await mkdir(this.profileDir, { recursive: true });
    const iconPath = findCoopanionIcon(this.context.repoRoot);

    const args = [
      `--url=${url}`,
      `--title=${title}`,
      `--data-dir=${this.profileDir}`,
      `--instance=cateye-coopanion-takeover-shell`,
      `--parent-pid=${process.pid}`,
    ];
    if (iconPath) args.push(`--icon=${iconPath}`);
    if (dark) args.push('--dark');

    const child = spawn(exe, args, {
      cwd: this.cacheDir,
      detached: true,
      stdio: 'ignore',
      windowsHide: false,
    });
    child.unref();

    // If an existing instance is already running, the newly spawned process signals it via Named Pipe and exits quickly (code 0).
    if (!this.child || this.child.exitCode !== null || this.child.killed) {
      this.child = child;
      child.once('exit', () => {
        if (this.child === child) this.child = null;
      });
    }
    child.on('error', (err) => {
      this.lastError = err.message;
      this.host?.log?.warn?.('独立桌面壳启动异常', { error: err.message });
    });
    return { ok: true, exe, source: this.source };
  }

  async stop() {
    const child = this.child;
    this.child = null;
    if (child && child.exitCode === null && !child.killed) {
      try { child.kill(); } catch { }
    }
  }
}
