'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
const renderer = read('public/js/modules/05-playback/02-listen-stats.js');
const server = read('server.js');
// Only evaluate the validation functions, never boot the server.
const rules = {};
vm.runInNewContext(server.slice(server.indexOf('function normalizeListenReportProvider('),
  server.indexOf('async function handlePlatformListenReport(')), rules);

const drain = () => new Promise(resolve => setImmediate(resolve));

async function player(duration, extra = {}, queueSource = null, mode = 'weblog') {
  let now = 100000;
  const sent = [];
  const starts = [];
  const store = new Map([['mineradio-netease-listen-mode', mode]]);
  const song = { id: '2043177987', provider: 'netease', ...extra };
  const playQueue = [song];
  const audio = { currentTime: 0, duration, paused: false };
  const ctx = {
    audio, listenSession: null, listenStatsState: { history: [], songs: {}, artists: {} },
    activeRadioContext: null, emptyHomeActive: false, HOME_LISTEN_STATS_KEY: 'stats',
    loginStatus: { loggedIn: true, userId: 42 },
    playQueue, queueHydrationState: { queueRef: playQueue, provider: 'netease', sourceId: queueSource },
    Date: class extends Date { static now() { return now; } },
    queueItemKey: item => item.id, currentCoverSong: () => song,
    songSourceLabel: () => '', songCoverSrc: () => '',
    localStorage: { getItem: key => store.get(key), setItem: (key, value) => store.set(key, value) },
    fetch: async (url, options) => {
      const payload = JSON.parse(options.body);
      (payload.action === 'startplay' ? starts : sent).push(payload);
      return { ok: true, json: async () => ({ accepted: true }) };
    },
    setTimeout: () => 1, clearTimeout: () => {},
  };
  vm.runInNewContext(renderer, ctx);
  ctx.beginListenSession(song, null);
  await drain();
  function play(ms) {
    while (ms > 0) {
      const step = Math.min(ms, 200);
      now += step;
      audio.currentTime += step / 1000;
      ctx.updateListenStatsTick(false);
      ms -= step;
    }
  }
  return { ctx, audio, song, play, sent, starts, wait(ms) { now += ms; } };
}

test('a pause, a stall, a seek and a quality switch keep one measured listen', async () => {
  const { ctx, audio, song, play, sent, starts, wait } = await player(240, {}, '6670809825');
  const sessionId = ctx.listenSession.sessionId;
  ctx.queueHydrationState.sourceId = '123';
  play(46000);
  audio.paused = true;
  ctx.updateListenStatsTick(true);
  ctx.flushListenSessionPlatformReport(false);
  wait(60000);
  audio.currentTime = 150;
  ctx.handleListenSeek(audio, 'seeked');
  audio.paused = false;
  wait(10000);
  ctx.prepareListenSessionSwitch(song, true);
  audio.currentTime = 0;
  ctx.updateListenStatsTick(false);
  audio.currentTime = 150;
  ctx.beginListenSession(song, null);
  assert.equal(sent.length, 0);
  play(4500);
  ctx.finalizeListenSession(false);
  ctx.finalizeListenSession(false);
  ctx.flushPendingListenReports();
  assert.equal(sent.length, 1);
  assert.equal(starts.length, 1);
  assert.equal(starts[0].sessionId, sessionId);
  assert.equal(starts[0].context.playlistId, '6670809825');
  assert.equal(sent[0].context.playlistId, '6670809825');
  assert.equal(sent[0].end, 'ui');
  assert.equal(sent[0].sessionId, sessionId);
  assert.equal(sent[0].listenMs, 50500);
  const report = rules.validateListenReport(sent[0]);
  assert.equal(report.eligible, true);
  assert.equal(report.listenMs, 50500);
});

test('NetEase uses a strict three-second threshold even with unknown duration', async () => {
  for (const [duration, ms, eligible] of [
    [240, 3000, false], [240, 3001, true], [40, 19999, true],
    [6, 4900, true], [NaN, 4500, true],
  ]) {
    const { ctx, sent, starts, play } = await player(duration);
    play(ms);
    ctx.finalizeListenSession(false);
    assert.equal(ctx.listenStatsState.history.length, Number(eligible), `${duration}/${ms}`);
    assert.equal(sent.length, Number(eligible));
    assert.equal(rules.validateListenReport(starts[0]).eligible, true);
    assert.equal(rules.validateListenReport({ ...starts[0], action: 'play', listenMs: ms }).eligible, eligible);
    if (eligible) assert.equal(rules.validateListenReport(sent[0]).eligible, true);
  }
});

test('other providers still enforce duration thresholds and reject startplay', () => {
  for (const [durationMs, threshold] of [[240000, 30000], [40000, 20000], [20000, 16000], [6000, 5000]]) {
    const body = { provider: 'qishui', song: { id: '123' }, sessionId: 'qishui-123', durationMs };
    assert.equal(rules.validateListenReport({ ...body, listenMs: threshold - 1 }).eligible, false);
    assert.equal(rules.validateListenReport({ ...body, listenMs: threshold }).eligible, true);
    assert.equal(rules.validateListenReport({ ...body, listenMs: threshold, action: 'startplay' }).eligible, false);
  }
});

test('manual rewind does not close a play; native repeat creates a new session', async () => {
  const { ctx, audio, sent, starts, play } = await player(60);
  audio.loop = true;
  play(59800);
  ctx.progressDragState = { active: true };
  audio.currentTime = 0;
  ctx.handleListenSeek(audio, 'seeking');
  assert.equal(sent.length, 0);
  ctx.progressDragState.active = false;
  play(59800);
  audio.currentTime = 0;
  ctx.handleListenSeek(audio, 'seeking');
  assert.equal(sent.length, 1);
  assert.equal(sent[0].completed, true);
  assert.notEqual(sent[0].sessionId, ctx.listenSession.sessionId);
  assert.equal(rules.validateListenReport(sent[0]).listenMs, 60000);
  assert.equal(sent[0].end, 'playend');
  await drain();
  ctx.flushPendingListenReports();
  assert.equal(starts.length, 2);
  assert.equal(starts[1].sessionId, ctx.listenSession.sessionId);
});

test('normal end sends measured time and skips local, podcast and trial uploads', async () => {
  for (const extra of [{}, { trial: true }, { type: 'podcast' }, { localUrl: 'blob:local' }]) {
    const { ctx, sent, starts, play } = await player(64.86, extra);
    play(64860);
    ctx.finalizeListenSession(true);
    if (Object.keys(extra).length) assert.equal(sent.length + starts.length, 0);
    else {
      assert.equal(rules.validateListenReport(sent[0]).listenMs, 64860);
      assert.equal(sent[0].end, 'ui');
    }
  }
});

test('closing the player leaves the local record without submitting a track switch', async () => {
  const { ctx, sent, play } = await player(240);
  play(5500);
  ctx.finalizeListenSession(false, 'exit');
  assert.equal(ctx.listenStatsState.history.length, 1);
  assert.equal(sent.length, 0);
});

test('desktop mode carries fractional tails across pauses and locks the channel and account per play', async () => {
  const { ctx, audio, song, play, sent, starts, wait } = await player(21.96, { fee: 8 }, '987', 'ncbl');
  assert.equal(starts[0].durationMs, 21960);
  assert.equal(starts[0].song.fee, 8);
  assert.equal(starts[0].context.playlistId, '987');
  play(4999);
  ctx.flushListenSessionPlatformReport(false);
  assert.equal(sent.length, 0);
  play(901);
  audio.paused = true;
  ctx.flushListenSessionPlatformReport(false);
  ctx.flushListenSessionPlatformReport(false);
  wait(60000);
  ctx.neteaseListenMode = 'weblog';
  ctx.loginStatus.userId = 43;
  audio.paused = false;
  ctx.prepareListenSessionSwitch(song, true);
  ctx.beginListenSession(song, null);
  play(15000);
  ctx.flushListenSessionPlatformReport(false);
  play(1060);
  ctx.finalizeListenSession(true);
  for (let i = 0; i < 3; i++) { await drain(); ctx.flushPendingListenReports(); }
  assert.equal(starts.length, 1);
  assert.deepEqual(sent.map(r => [r.offsetSeconds, r.listenMs, r.end]), [
    [0, 5900, 'interrupt'], [5, 15900, 'interrupt'], [20, 1960, 'playend'],
  ]);
  for (const report of [...starts, ...sent]) {
    assert.equal(report.mode, 'ncbl');
    assert.equal(report.accountId, '42');
    assert.equal(report.sessionId, starts[0].sessionId);
    assert.equal(rules.validateListenReport(report).eligible, true);
  }
  assert.equal(ctx.listenStatsState.history[0].listenMs, 21960);
  ctx.beginListenSession(song, null);
  assert.equal(starts[1].mode, 'weblog');
  assert.equal(starts[1].accountId, '43');
});

test('desktop reporting waits for metadata, excludes seeks and caps the exit segment by duration', async () => {
  const { ctx, audio, starts, sent, play } = await player(NaN, {}, null, 'ncbl');
  assert.equal(starts.length, 0);
  audio.duration = 10;
  play(5200);
  await drain();
  ctx.flushListenSessionPlatformReport(false);
  audio.currentTime = 0;
  ctx.handleListenSeek(audio, 'seeked');
  play(8400);
  ctx.finalizeListenSession(false, 'exit');
  await drain();
  ctx.flushPendingListenReports();
  assert.equal(starts.length, 1);
  assert.deepEqual(sent.map(r => [r.offsetSeconds, r.listenMs]), [[0, 5200], [5, 5000]]);
  assert.equal(rules.validateListenReport({ ...sent[1], listenMs: 99999 }).listenMs, 5000);
  assert.equal(rules.validateListenReport({ ...sent[1], mode: 'both' }).eligible, false);
  assert.equal(rules.validateListenReport({ ...sent[1], offsetSeconds: -1 }).eligible, false);
});

test('desktop receipts survive restart; only a confirmed pre-send failure permits another upload', async () => {
  let disk = '{}';
  const requests = [];
  const outcomes = [{ code: 200 }, { error: 'NETEASE_NCBL_NETWORK_CONNECT_FAILED', retryable: true },
    { code: 200, seconds: 6 }, { error: 'NETEASE_NCBL_NETWORK_AFTER_SEND', retryable: false }];
  function boot() {
    const ctx = {
      fs: { readFileSync: () => disk, mkdirSync() {}, writeFileSync: (_, data) => { disk = data; }, renameSync() {} },
      LISTEN_SYNC_JOURNAL_FILE: 'test/listen-sync-journal.json', LISTEN_SYNC_JOURNAL_LIMIT: 600,
      process: { pid: 1 }, crypto: require('node:crypto'), path, userCookie: 'private-fixture',
      getLoginInfo: async () => ({ loggedIn: true, userId: 42 }),
      submitNeteaseListen: async (r, cookie, device) => {
        requests.push({ mode: r.mode, device });
        return outcomes.shift();
      },
    };
    vm.runInNewContext(server.slice(server.indexOf('function loadListenSyncJournal('),
      server.indexOf('function applySystemCertificateAuthorities(')) + server.slice(
      server.indexOf('function normalizeListenReportProvider('), server.indexOf('function loginEasterEggGateUnlocked(')), ctx);
    return ctx.handlePlatformListenReport;
  }
  const send = boot();
  const start = { mode: 'ncbl', accountId: '42', action: 'startplay', provider: 'netease',
    sessionId: 'desktop-listen-1', song: { id: '123' }, durationMs: 14000 };
  const segment = { ...start, action: 'play', listenMs: 6000, end: 'interrupt' };
  const tail = { ...segment, offsetSeconds: 6, completed: true, end: 'playend', listenMs: 8000 };
  await Promise.all([send(start), send(start)]);
  assert.equal((await send({ ...segment, mode: 'weblog' })).reason, 'LISTEN_SESSION_MISMATCH');
  assert.equal((await send(segment)).retryable, true);
  assert.equal((await send(segment)).reportedSeconds, 6);
  assert.equal((await send(tail)).retryable, false);
  const again = boot();
  assert.equal((await again(segment)).duplicate, true);
  const lost = await again(tail);
  assert.equal(lost.platformSubmitted, false);
  assert.equal(lost.accountDurationSync, 'delivery_unknown');
  assert.equal((await again({ ...start, accountId: '43' })).reason, 'NETEASE_LOGIN_REQUIRED');
  assert.deepEqual(requests.map(r => r.mode), Array(4).fill('ncbl'));
  assert.equal(new Set(requests.map(r => r.device)).size, 1);
  assert.match(requests[0].device, /ncbl-devices/);
  assert.doesNotMatch(disk, /private-fixture/);
  assert.deepEqual(Object.values(JSON.parse(disk).ncblDay.seconds), [14]);
});

test('a failed start in flight cannot erase the matching queued completion', async () => {
  const { ctx, starts, sent } = await player(240);
  const fetch = ctx.fetch;
  ctx.fetch = async () => ({ ok: false, status: 502 });
  ctx.enqueueListenReport(starts[0]);
  ctx.flushPendingListenReports();
  ctx.enqueueListenReport({ ...starts[0], action: 'play', listenMs: 4500 });
  assert.equal(ctx.loadPendingListenReports().length, 2);
  await drain();
  ctx.fetch = fetch;
  ctx.flushPendingListenReports();
  await drain();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].listenMs, 4500);
  assert.equal(ctx.loadPendingListenReports().length, 0);
});

test('the server coalesces retries, separates event receipts and only journals success', async () => {
  const entries = {};
  const requests = [];
  const ctx = {
    userCookie: 'fixture', listenSyncJournal: { entries },
    getLoginInfo: async () => ({ loggedIn: true }),
    listenSyncJournalKey: (provider, account, id) => [provider, account, id].join(':'),
    rememberListenSyncSubmission: (key, result) => { entries[key] = result; },
    submitNeteaseListen: async report => {
      requests.push(report.action);
      return requests.length === 2 ? { error: 'NETEASE_WEBLOG_NETWORK' } : { code: 200 };
    },
  };
  vm.runInNewContext(server.slice(server.indexOf('function normalizeListenReportProvider('),
    server.indexOf('function loginEasterEggGateUnlocked(')), ctx);
  const start = { provider: 'netease', sessionId: 'listen-fixture', song: { id: '123' }, action: 'startplay' };
  const end = { ...start, action: 'play', listenMs: 4500 };
  const send = ctx.handlePlatformListenReport;
  await Promise.all([send(start), send(start)]);
  assert.equal((await send(start)).duplicate, true);
  await assert.rejects(send(end), /NETEASE_WEBLOG_NETWORK/);
  assert.equal((await send(end)).accountDurationSync, 'submitted_unverified');
  assert.equal((await send(end)).duplicate, true);
  assert.deepEqual(requests, ['startplay', 'play', 'play']);
  ctx.userCookie = '';
  assert.equal((await send(start)).reason, 'NETEASE_LOGIN_REQUIRED');
  assert.equal(requests.length, 3);
});
