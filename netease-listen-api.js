'use strict';

const { execFile } = require('node:child_process');
const path = require('node:path');

function submitNeteaseListen(report, cookie, deviceStateFile) {
  const packaged = process.platform === 'win32' && process.versions.electron && !process.defaultApp;
  const program = packaged
    ? path.join(process.resourcesPath, 'mineradio-listen', 'mineradio-listen.exe')
    : process.env.MINERADIO_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
  const args = packaged ? [] : ['-B', '-X', 'utf8', path.join(__dirname, 'main.py')];
  const source = report.context.playlistId || report.context.sourceId || report.context.id;
  const input = {
    mode: report.mode, action: report.action, songId: report.songId, cookie,
    playlistId: /^\d{1,24}$/.test(String(source)) ? String(source) : '0',
    listenMs: report.listenMs, durationMs: report.durationMs, end: report.end,
  };
  if (report.mode === 'ncbl') {
    input.deviceStateFile = deviceStateFile;
    input.offsetSeconds = report.offsetSeconds;
    input.playlistId = [report.context.playlistId, report.context.sourceId, report.context.id, report.song.albumId]
      .map(String).find(id => /^[1-9]\d{0,23}$/.test(id)) || '0';
    const fee = Number(report.song.fee);
    input.fee = Number.isInteger(fee) && fee >= 0 && fee <= 255 ? fee : 0;
  }

  return new Promise((resolve, reject) => {
    const timeout = report.mode === 'ncbl' ? 20000 : 12000;
    const worker = execFile(program, args, { windowsHide: true, timeout, maxBuffer: 8192 }, (err, stdout) => {
      if (err) return reject(new Error(err.killed ? 'NETEASE_WORKER_TIMEOUT' : 'NETEASE_WORKER_UNAVAILABLE'));
      try {
        resolve(JSON.parse(stdout));
      } catch (_) {
        reject(new Error('NETEASE_WORKER_RESPONSE'));
      }
    });
    // Only the private pipe carries account state, never argv or the environment.
    worker.stdin.on('error', () => reject(new Error('NETEASE_WORKER_PIPE')));
    worker.stdin.end(JSON.stringify(input));
  });
}

module.exports = { submitNeteaseListen };
