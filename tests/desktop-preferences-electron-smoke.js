'use strict';

// Run with node. Each pass starts the real Electron entry with the same disposable profile.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

if (!process.versions.electron) {
  const root = fs.mkdtempSync(path.join(process.argv[2] || os.tmpdir(), 'mineradio-preferences-'));
  try {
    fs.writeFileSync(path.join(root, 'cache-settings.json'), JSON.stringify({ rootPath: path.join(root, 'cache') }));
    for (const phase of ['enable', 'restore', 'disabled']) {
      const result = spawnSync(require('electron'), [__filename, phase], {
        timeout: 45000, windowsHide: true, encoding: 'utf8',
        env: {
          ...process.env, MINERADIO_RUNTIME_NAME: path.basename(root), MINERADIO_NO_DESKTOP_SHORTCUT: '1',
          MINERADIO_STARTUP_QA_USER_DATA: root, MINERADIO_STARTUP_QA_HIDDEN: '1',
          MINERADIO_DISABLE_SYSTEM_MEMORY_PURGE: '1', MINERADIO_STARTUP_QA_EXIT_MS: '0',
        },
      });
      if (result.error) throw result.error;
      assert.ok(result.status === 0 && result.stdout.includes('PASS ' + phase), result.stdout + result.stderr);
      const saved = JSON.parse(fs.readFileSync(path.join(root, 'current-fx-autosave.json'), 'utf8'));
      assert.equal(saved.desktopLyrics, phase === 'enable');
      console.log('PASS ' + phase);
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true, maxRetries: 5, retryDelay: 250 });
  }
} else {
  const { app, BrowserWindow, session } = require('electron');
  const phase = process.argv[2];
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const overlays = () => BrowserWindow.getAllWindows().filter(w => w.webContents.getURL().endsWith('/desktop-lyrics.html'));
  async function waitFor(predicate) {
    for (let n = 0; n < 100; n++) {
      if (await predicate()) return;
      await sleep(50);
    }
    const windows = BrowserWindow.getAllWindows().map(w => [w.webContents.getURL(), w.isVisible(), w.webContents.isLoading()]);
    throw new Error('Timed out waiting for ' + predicate + ': ' + JSON.stringify(windows));
  }
  async function check(win) {
    const run = code => win.webContents.executeJavaScript(code);
    await waitFor(() => run(`!!document.getElementById('fx-console-home-listen-body')`));
    const state = () => run(`({
      selected: [...document.querySelectorAll('#fx-console-home-listen-body input:checked')].map(el => el.value),
      enabled: document.getElementById('desktop-lyrics-toggle-btn').getAttribute('aria-pressed'),
      consoleEnabled: document.getElementById('t-desktopLyrics').classList.contains('on')
    })`);
    const on = { selected: ['ncbl'], enabled: 'true', consoleEnabled: true };
    const off = { selected: ['ncbl'], enabled: 'false', consoleEnabled: false };
    if (phase === 'enable') {
      assert.deepEqual(await state(), { ...off, selected: ['weblog'] });
      assert.equal(await run(`document.getElementById('fx-console-home-listen-head').parentNode.previousElementSibling.dataset.fxConsoleGroup`), 'reset');
      await run(`document.querySelector('#netease-listen-card [value="ncbl"]').click();
        document.getElementById('desktop-lyrics-toggle-btn').click()`);
      assert.deepEqual(await state(), on);
      await waitFor(() => overlays().length === 1 && overlays()[0].isVisible());
      await run(`desktopWindow.setCloseBehavior('tray')`);
      win.close();
      app.emit('second-instance');
      await sleep(1000);
      assert.ok(win.isVisible() && !win.isMinimized(), 'a delayed tray hide must not undo a reopen');
    } else if (phase === 'restore') {
      assert.deepEqual(await state(), on);
      await waitFor(() => overlays().length === 1 && overlays()[0].isVisible());
      await overlays()[0].webContents.executeJavaScript('document.getElementById("closeLyricsBtn").click()').catch(() => {});
      await waitFor(async () => !overlays().length && (await state()).enabled === 'false');
      assert.deepEqual(await state(), off);
    } else {
      assert.deepEqual(await state(), off);
      assert.equal(overlays().length, 0);
      await run(`document.getElementById('t-desktopLyrics').click(); document.getElementById('desktop-lyrics-toggle-btn').click()`);
      await waitFor(() => !overlays().length);
      assert.deepEqual(await state(), off);
    }
    console.log('PASS ' + phase);
    app.quit();
  }
  app.once('ready', () => {
    session.defaultSession.webRequest.onBeforeRequest({ urls: ['http://*/*', 'https://*/*'] }, (request, callback) => {
      callback({ cancel: new URL(request.url).hostname !== '127.0.0.1' });
    });
  });
  app.once('browser-window-created', (_, win) => {
    win.webContents.on('console-message', details => {
      if (details.level === 'error' || /DesktopLyrics|desktop lyrics|FxAutosave/.test(details.message)) {
        console.error(details.message, details.lineNumber);
      }
    });
    win.webContents.on('did-finish-load', () => {
      if (!win.webContents.getURL().startsWith('http://127.0.0.1:')) return;
      check(win).catch(err => { console.error(err); app.exit(1); });
    });
    app.on('browser-window-created', (_, overlay) => overlay.once('show', () => overlay.setOpacity(0)));
  });
  require('../desktop/main');
}
