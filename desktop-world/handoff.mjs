const PET = 'desktop-pet';
const CONSOLE = 'console';

async function localApi(port, path, body) {
  const options = { signal: AbortSignal.timeout(1500), redirect: 'error' };
  if (body !== undefined) Object.assign(options, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const response = await fetch('http://127.0.0.1:' + port + path, options);
  if (!response.ok) throw new Error('Coopanion 控制接口返回 ' + response.status);
  return response.json();
}

export class NativeHandoff {
  constructor(port, state, save, latestCursor) {
    this.port = port;
    this.state = state;
    this.save = save;
    this.latestCursor = latestCursor;
  }

  async take() {
    const [status, { worlds }] = await Promise.all([
      localApi(this.port, '/api/status'),
      localApi(this.port, '/api/worlds'),
    ]);
    if (!this.state.native) {
      if (status.loop.phase.state !== 'idle') return false;
      this.state.native = {
        wasPaused: status.loop.paused,
        petVisible: worlds.find((world) => world.id === PET)?.visible === true,
        petEnabled: worlds.find((world) => world.id === PET)?.status === 'active',
        consoleEnabled: worlds.find((world) => world.id === CONSOLE)?.status === 'active',
      };
      this.state.nativeAfter = this.latestCursor();
      await this.save();
    }
    if (!status.loop.paused) await localApi(this.port, '/api/run/pause', {});
    if (worlds.find((world) => world.id === PET)?.visible) {
      await localApi(this.port, '/api/worlds/visibility', { id: PET, visible: false });
    }
    if (worlds.find((world) => world.id === CONSOLE)?.status === 'active') {
      await localApi(this.port, '/api/worlds/activation', { id: CONSOLE, enabled: false });
    }
    return true;
  }

  async parkStock() {
    const { worlds } = await localApi(this.port, '/api/worlds');
    const active = worlds.find((world) => world.id === PET)?.status === 'active';
    if (this.state.native.petEnabled === undefined) {
      this.state.native.petEnabled = active;
      await this.save();
    }
    if (active) await localApi(this.port, '/api/worlds/activation', { id: PET, enabled: false });
  }

  async release() {
    const previous = this.state.native;
    if (!previous) return;
    if (previous.petEnabled) await localApi(this.port, '/api/worlds/activation', { id: PET, enabled: true });
    if (previous.petVisible) await localApi(this.port, '/api/worlds/visibility', { id: PET, visible: true });
    if (previous.consoleEnabled) await localApi(this.port, '/api/worlds/activation', { id: CONSOLE, enabled: true });
    if (!previous.wasPaused) await localApi(this.port, '/api/run/resume', {});
    this.state.native = null;
    await this.save();
  }
}
