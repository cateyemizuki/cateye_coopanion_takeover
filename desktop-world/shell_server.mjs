import { randomBytes, timingSafeEqual } from 'node:crypto';
import { createServer } from 'node:http';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { dirname, extname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const UI_DIR = join(dirname(fileURLToPath(import.meta.url)), 'shell_ui');
const COOKIE_NAME = 'maibot_takeover_shell';
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.json': 'application/json; charset=utf-8',
};

function parseCookies(header) {
  const out = {};
  if (!header) return out;
  for (const part of String(header).split(';')) {
    const idx = part.indexOf('=');
    if (idx <= 0) continue;
    out[part.slice(0, idx).trim()] = decodeURIComponent(part.slice(idx + 1).trim());
  }
  return out;
}

function safeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  const ab = Buffer.from(a);
  const bb = Buffer.from(b);
  return ab.length === bb.length && timingSafeEqual(ab, bb);
}

async function readJsonBody(req, limit = 128 * 1024) {
  const chunks = [];
  let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > limit) throw new Error('请求体过大');
    chunks.push(chunk);
  }
  if (!chunks.length) return {};
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function sendJson(res, status, data) {
  const body = JSON.stringify(data);
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
  });
  res.end(body);
}

export class ShellServer {
  constructor(world) {
    this.world = world;
    this.token = randomBytes(32).toString('hex');
    this.server = null;
    this.port = 0;
  }

  async start() {
    if (this.server) return this.port;
    this.server = createServer((req, res) => {
      void this.handle(req, res).catch((err) => {
        if (!res.headersSent) sendJson(res, 500, { ok: false, error: err?.message || '内部错误' });
      });
    });
    await new Promise((resolve, reject) => {
      this.server.once('error', reject);
      this.server.listen(0, '127.0.0.1', () => {
        const addr = this.server.address();
        this.port = typeof addr === 'object' && addr ? addr.port : 0;
        resolve();
      });
    });
    return this.port;
  }

  async stop() {
    const s = this.server;
    this.server = null;
    this.port = 0;
    if (!s) return;
    await new Promise((resolve) => s.close(() => resolve()));
  }

  entryUrl(tab = 'chat') {
    if (!this.port) return '';
    const hash = tab ? '#' + encodeURIComponent(tab) : '';
    return `http://127.0.0.1:${this.port}/?token=${this.token}${hash}`;
  }

  isAuthed(req, url) {
    const q = url.searchParams.get('token');
    if (q && safeEqual(q, this.token)) return true;
    const cookies = parseCookies(req.headers.cookie);
    if (cookies[COOKIE_NAME] && safeEqual(cookies[COOKIE_NAME], this.token)) return true;
    const auth = String(req.headers.authorization || '');
    if (auth.startsWith('Bearer ') && safeEqual(auth.slice(7).trim(), this.token)) return true;
    return false;
  }

  async handle(req, res) {
    const url = new URL(req.url || '/', `http://127.0.0.1:${this.port || 80}`);
    const path = url.pathname;

    // Initial entry with ?token=... sets HttpOnly cookie and strips token from URL bar
    if (req.method === 'GET' && path === '/' && url.searchParams.has('token')) {
      if (!safeEqual(url.searchParams.get('token') || '', this.token)) {
        res.writeHead(403, { 'content-type': 'text/plain; charset=utf-8' }).end('Forbidden');
        return;
      }
      res.writeHead(200, {
        'content-type': 'text/html; charset=utf-8',
        'cache-control': 'no-store',
        'set-cookie': `${COOKIE_NAME}=${this.token}; HttpOnly; SameSite=Strict; Path=/`,
      });
      res.end(await readFile(join(UI_DIR, 'index.html')));
      return;
    }

    if (!this.isAuthed(req, url)) {
      res.writeHead(403, { 'content-type': 'text/plain; charset=utf-8' }).end('Forbidden');
      return;
    }

    // Companion avatar icon
    if (req.method === 'GET' && path === '/api/avatar') {
      const avatarPath = join(this.world.context.botDir, 'avatar.png');
      if (!existsSync(avatarPath)) {
        res.writeHead(404).end();
        return;
      }
      res.writeHead(200, { 'content-type': 'image/png', 'cache-control': 'no-cache' });
      res.end(await readFile(avatarPath));
      return;
    }

    // API routes
    if (req.method === 'GET' && path === '/api/overview') {
      const health = this.world.renderer.health();
      sendJson(res, 200, {
        ok: true,
        mode: this.world.mode,
        online: this.world.online,
        paired: Boolean(this.world.paired),
        target: this.world.target,
        error: this.world.error,
        health,
        dressUrl: this.world.renderer.dressUrl(),
        theme: this.world.renderer.theme(),
        shell: this.world.shellLauncher.status(),
        displayName: await this.world.readDisplayName(),
      });
      return;
    }

    if (req.method === 'GET' && path === '/api/history') {
      const session = url.searchParams.get('session') || '';
      const beforeRaw = url.searchParams.get('before');
      const before = beforeRaw ? Number(beforeRaw) : undefined;
      sendJson(res, 200, this.world.history(session, Number.isSafeInteger(before) ? before : undefined));
      return;
    }

    if (req.method === 'POST' && path === '/api/send') {
      const body = await readJsonBody(req);
      const out = await this.world.enqueue(body);
      sendJson(res, 200, { ok: true, ...out });
      return;
    }

    if (req.method === 'GET' && path === '/api/media') {
      const cursor = Number(url.searchParams.get('cursor'));
      const part = Number(url.searchParams.get('part'));
      const bin = await this.world.media(cursor, part);
      const buf = Buffer.from(bin.$binary.base64, 'base64');
      res.writeHead(200, {
        'content-type': bin.$binary.mime,
        'content-length': String(buf.length),
        'cache-control': 'private, max-age=300',
      });
      res.end(buf);
      return;
    }

    if (req.method === 'POST' && path === '/api/open-native-coo') {
      const body = await readJsonBody(req);
      const route = typeof body?.path === 'string' ? body.path : '';
      this.world.openNativeCoo(route);
      sendJson(res, 200, { ok: true });
      return;
    }

    if (req.method === 'POST' && path === '/api/toggle-pet-window') {
      const result = await this.world.renderer.toggleWindow();
      sendJson(res, 200, result);
      return;
    }

    // Static assets in shell_ui/
    if (req.method === 'GET') {
      const rel = path === '/' ? 'index.html' : path.replace(/^\/+/, '');
      if (rel.includes('..') || rel.includes('\\')) {
        res.writeHead(403).end();
        return;
      }
      const full = join(UI_DIR, rel);
      if (!existsSync(full)) {
        res.writeHead(404).end();
        return;
      }
      const type = MIME[extname(full)] || 'application/octet-stream';
      res.writeHead(200, { 'content-type': type, 'cache-control': 'no-store' });
      res.end(await readFile(full));
      return;
    }

    res.writeHead(405).end();
  }
}
