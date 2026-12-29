var HOME_LISTEN_ROLLUP_V2_KEY = 'mineradio-listen-rollup-v2';
var HOME_LISTEN_PENDING_REPORTS_KEY = 'mineradio-listen-pending-reports-v1';
var NETEASE_LISTEN_MODE_KEY = 'mineradio-netease-listen-mode';
var neteaseListenMode = readNeteaseListenMode();
var listenSessionSerial = 0;
var listenReportFlushTimer = 0;
var listenReportInFlight = false;

function readNeteaseListenMode() {
  try { return localStorage.getItem(NETEASE_LISTEN_MODE_KEY) === 'ncbl' ? 'ncbl' : 'weblog'; }
  catch (e) { return 'weblog'; }
}
function bindNeteaseListenModeControls() {
  document.querySelectorAll('#netease-listen-card input[name="netease-listen-mode"]').forEach(function (radio) {
    radio.checked = radio.value === neteaseListenMode;
    radio.addEventListener('change', function () {
      if (!radio.checked) return;
      neteaseListenMode = radio.value === 'ncbl' ? 'ncbl' : 'weblog';
      try { localStorage.setItem(NETEASE_LISTEN_MODE_KEY, neteaseListenMode); }
      catch (e) { showToast('无法保存上报方式，本次运行有效'); }
    });
  });
}
function showNeteaseListenReceipt(payload, result) {
  if (!payload.mode || payload.action !== 'play' || typeof document === 'undefined') return;
  var line = document.getElementById('netease-listen-status');
  if (!line) return;
  var status = '未收到接收确认';
  if (result.accountDurationSync === 'submitted_unverified') {
    status = '已接收' + (result.reportedSeconds ? ' ' + result.reportedSeconds + ' 秒' : '') + '，入账以网易云统计为准';
  } else if (result.reason === 'NETEASE_LOGIN_REQUIRED' || result.error === 'NETEASE_LOGIN_REQUIRED') {
    status = '未上报，请检查网易云登录状态';
  } else if (result.retryable) status = '已加入待发送队列';
  else if (result.accountDurationSync === 'delivery_unknown') status = '接收结果未知，避免重复提交';
  else if (result.reason === 'LISTEN_DAILY_LIMIT') status = '已到达当日上限';
  line.textContent = (payload.mode === 'ncbl' ? '桌面端' : '网页端') + ' · ' + status;
}

function emptyListenRollupV2() {
  return { version: 2, totalListenMs: 0, sessions: 0, daily: {}, updatedAt: 0 };
}
function loadListenRollupV2() {
  try {
    var raw = localStorage.getItem(HOME_LISTEN_ROLLUP_V2_KEY);
    if (!raw) return emptyListenRollupV2();
    var data = JSON.parse(raw);
    return {
      version: 2,
      totalListenMs: Math.max(0, Number(data.totalListenMs) || 0),
      sessions: Math.max(0, Number(data.sessions) || 0),
      daily: data.daily && typeof data.daily === 'object' ? data.daily : {},
      updatedAt: Number(data.updatedAt) || 0,
    };
  } catch (e) {
    return emptyListenRollupV2();
  }
}
function listenDayKey(timestamp) {
  var date = new Date(timestamp || Date.now());
  var year = date.getFullYear();
  var month = String(date.getMonth() + 1).padStart(2, '0');
  var day = String(date.getDate()).padStart(2, '0');
  return year + '-' + month + '-' + day;
}
function recordListenRollupV2(record) {
  try {
    var state = loadListenRollupV2();
    var listenMs = Math.max(0, Math.round(Number(record && record.listenMs) || 0));
    var dayKey = listenDayKey(record && record.playedAt);
    var day = state.daily[dayKey] && typeof state.daily[dayKey] === 'object'
      ? state.daily[dayKey]
      : { listenMs: 0, sessions: 0, completed: 0 };
    state.totalListenMs += listenMs;
    state.sessions += 1;
    day.listenMs = Math.max(0, Number(day.listenMs) || 0) + listenMs;
    day.sessions = Math.max(0, Number(day.sessions) || 0) + 1;
    day.completed = Math.max(0, Number(day.completed) || 0) + (record && record.completed ? 1 : 0);
    state.daily[dayKey] = day;
    state.updatedAt = Date.now();
    localStorage.setItem(HOME_LISTEN_ROLLUP_V2_KEY, JSON.stringify(state));
  } catch (e) { }
}
function createListenSessionId() {
  try {
    var cryptoApi = typeof crypto !== 'undefined' ? crypto : null;
    if (cryptoApi && typeof cryptoApi.randomUUID === 'function') return cryptoApi.randomUUID();
    if (cryptoApi && typeof cryptoApi.getRandomValues === 'function') {
      var bytes = new Uint8Array(16);
      cryptoApi.getRandomValues(bytes);
      bytes[6] = (bytes[6] & 15) | 64;
      bytes[8] = (bytes[8] & 63) | 128;
      var hex = Array.prototype.map.call(bytes, function (byte) {
        return byte.toString(16).padStart(2, '0');
      }).join('');
      return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
    }
  } catch (e) { }
  listenSessionSerial += 1;
  return 'mr-' + Date.now().toString(36) + '-' + listenSessionSerial.toString(36) + '-' + Math.random().toString(36).slice(2, 12);
}
function listenSnapshotDurationMs(snapshot) {
  if (snapshot && snapshot.durationMs > 0) return Math.round(snapshot.durationMs);
  var rawDuration = Math.max(0, Number(snapshot && snapshot.duration) || 0);
  if (!rawDuration) return 0;
  return Math.round(rawDuration > 10000 ? rawDuration : rawDuration * 1000);
}
function listenReportProvider(snapshot) {
  var provider = String(
    (snapshot && (snapshot.provider || snapshot.sourceKey || snapshot.resolvedPlaybackProvider)) || ''
  ).trim().toLowerCase();
  if (provider === 'song' || provider === 'music') provider = 'netease';
  if (/^(netease|qq|kugou|qishui|spotify)$/.test(provider) && typeof normalizePlaybackProvider === 'function') {
    provider = normalizePlaybackProvider(provider);
  }
  return provider;
}
function isNeteaseListenSession(session) {
  var provider = listenReportProvider(session && session.song);
  return provider === 'netease' || provider === 'cloud';
}
function loadPendingListenReports() {
  try {
    var raw = localStorage.getItem(HOME_LISTEN_PENDING_REPORTS_KEY);
    if (!raw) return [];
    var parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter(function (item) {
      return item && typeof item === 'object' && item.sessionId;
    }).slice(0, 40) : [];
  } catch (e) {
    return [];
  }
}
function savePendingListenReports(list) {
  try {
    localStorage.setItem(HOME_LISTEN_PENDING_REPORTS_KEY, JSON.stringify((Array.isArray(list) ? list : []).slice(-40)));
  } catch (e) { }
}
function listenReportKey(item) {
  if (item.action === 'startplay') return String(item.sessionId) + ':startplay';
  return String(item.sessionId) + (item.offsetSeconds ? ':at:' + item.offsetSeconds : '');
}
function enqueueListenReport(payload) {
  if (!payload || !payload.sessionId) return false;
  var key = listenReportKey(payload);
  var list = loadPendingListenReports().filter(function (item) {
    return listenReportKey(item) !== key;
  });
  list.push(payload);
  savePendingListenReports(list);
  return true;
}
function removePendingListenReport(key) {
  var list = loadPendingListenReports().filter(function (item) {
    return listenReportKey(item) !== key;
  });
  savePendingListenReports(list);
}
function scheduleListenReportFlush(delay) {
  if (listenReportFlushTimer) clearTimeout(listenReportFlushTimer);
  listenReportFlushTimer = setTimeout(function () {
    listenReportFlushTimer = 0;
    flushPendingListenReports();
  }, Math.max(200, Number(delay) || 0));
}
function flushPendingListenReports() {
  // A new track or an online event can arrive while the queue head is still pending.
  if (listenReportInFlight || typeof fetch !== 'function') return;
  if (listenReportFlushTimer) {
    clearTimeout(listenReportFlushTimer);
    listenReportFlushTimer = 0;
  }
  var pending = loadPendingListenReports();
  if (!pending.length) return;
  // A failed upload on the previous channel must not block a newly selected one.
  var now = Date.now();
  var waiting = new Set();
  var payload = pending.find(function (item) {
    if (item.retryAt > now) waiting.add(item.sessionId);
    return !waiting.has(item.sessionId);
  });
  if (!payload) {
    scheduleListenReportFlush(pending[0].retryAt - now);
    return;
  }
  var key = listenReportKey(payload);
  var body = '';
  try {
    body = JSON.stringify(payload);
  } catch (e) {
    payload.context = null;
    try {
      body = JSON.stringify(payload);
    } catch (serializeError) {
      removePendingListenReport(key);
      scheduleListenReportFlush(60);
      return;
    }
  }
  var controller = typeof AbortController === 'function' ? new AbortController() : null;
  var timeoutId = controller ? setTimeout(function () { controller.abort(); }, payload.mode === 'ncbl' ? 30000 : payload.action ? 20000 : 3500) : null;
  var options = {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body,
    keepalive: true,
  };
  if (controller) options.signal = controller.signal;
  listenReportInFlight = true;
  function failed() {
    listenReportInFlight = false;
    if (timeoutId) clearTimeout(timeoutId);
    if (payload.action === 'startplay' && payload.mode !== 'ncbl') {
      removePendingListenReport(key);
    } else {
      var list = loadPendingListenReports();
      list.forEach(function (item) {
        if (listenReportKey(item) === key) item.retryAt = Date.now() + 12000;
      });
      savePendingListenReports(list);
    }
    scheduleListenReportFlush(80);
  }
  try {
    Promise.resolve(fetch('/api/listen/report', options)).then(function (response) {
      if (timeoutId) clearTimeout(timeoutId);
      if (!response || !response.ok) throw new Error('LISTEN_REPORT_HTTP_' + (response && response.status || 0));
      return response.json().catch(function () { return {}; });
    }).then(function (result) {
      showNeteaseListenReceipt(payload, result || {});
      if (result && result.accepted === false && result.retryable !== false && result.reason !== 'LISTEN_REPORT_NOT_ELIGIBLE' && result.error) {
        throw new Error(result.error);
      }
      removePendingListenReport(key);
      listenReportInFlight = false;
      scheduleListenReportFlush(80);
    }).catch(failed);
  } catch (e) {
    failed();
  }
}
function reportListenSession(record, session, durationMs) {
  if (!record || !session) return;
  var snapshot = session.song || {};
  if (snapshot.trial || snapshot.type === 'local' || snapshot.type === 'podcast' ||
      snapshot.sourceKey === 'local' || snapshot.sourceKey === 'podcast') return;
  var payload = {
    sessionId: session.sessionId || '',
    provider: listenReportProvider(snapshot),
    song: {
      key: snapshot.key || record.key || '',
      id: snapshot.id || '',
      mid: snapshot.mid || '',
      mediaMid: snapshot.mediaMid || '',
      hash: snapshot.hash || '',
      mixSongId: snapshot.mixSongId || '',
      albumId: snapshot.albumId || '',
      fee: snapshot.fee,
      providerSongId: snapshot.providerSongId || '',
      spotifyId: snapshot.spotifyId || '',
      uri: snapshot.uri || '',
      type: snapshot.type || 'song',
      sourceKey: snapshot.sourceKey || '',
      name: snapshot.name || record.name || '未知歌曲',
      artist: snapshot.artist || record.artist || '',
      resolvedPlaybackProvider: snapshot.resolvedPlaybackProvider || '',
    },
    listenMs: record.listenMs,
    durationMs: Math.max(0, Math.round(Number(durationMs) || 0)),
    completed: !!record.completed,
    context: record.context || null,
  };
  if (isNeteaseListenSession(session)) {
    payload.mode = session.mode;
    if (session.accountId) payload.accountId = session.accountId;
    // Only the source IDs are needed; never persist a whole playlist in the retry queue.
    var source = record.context || {};
    payload.context = { playlistId: source.playlistId, sourceId: source.sourceId, id: source.id };
    payload.action = record.action || 'play';
    if (payload.action === 'play') {
      payload.end = record.end || session.end || 'ui';
      if (session.mode === 'ncbl') payload.offsetSeconds = session.reportedSeconds;
    }
  }
  if (!enqueueListenReport(payload)) return;
  flushPendingListenReports();
  return true;
}

function loadListenStatsState() {
  try {
    var raw = localStorage.getItem(HOME_LISTEN_STATS_KEY);
    if (!raw) return { history: [], songs: {}, artists: {}, updatedAt: 0 };
    var data = JSON.parse(raw);
    return {
      history: Array.isArray(data.history) ? data.history.slice(0, 180) : [],
      songs: data.songs && typeof data.songs === 'object' ? data.songs : {},
      artists: data.artists && typeof data.artists === 'object' ? data.artists : {},
      updatedAt: Number(data.updatedAt) || 0,
    };
  } catch (e) {
    return { history: [], songs: {}, artists: {}, updatedAt: 0 };
  }
}
function saveListenStatsState() {
  try {
    listenStatsState.updatedAt = Date.now();
    localStorage.setItem(HOME_LISTEN_STATS_KEY, JSON.stringify(listenStatsState));
  } catch (e) { }
}
function listenSongSnapshot(song) {
  song = song || {};
  return {
    key: queueItemKey(song),
    id: song.id || '',
    mid: song.mid || song.songmid || '',
    mediaMid: song.mediaMid || song.media_mid || '',
    hash: song.hash || song.fileHash || song.audioHash || '',
    mixSongId: song.mixSongId || song.mix_song_id || '',
    albumId: song.albumId || song.album_id || (song.album && song.album.id) || '',
    fee: song.fee,
    providerSongId: song.providerSongId || song.provider_song_id || '',
    spotifyId: song.spotifyId || song.spotify_id || '',
    uri: song.spotifyUri || song.uri || '',
    type: song.localUrl ? 'local' : (song.type || 'song'),
    trial: !!song.trial,
    sourceKey: song.source || song.provider || '',
    name: song.name || song.title || '未知歌曲',
    artist: song.artist || '',
    cover: songCoverSrc(song, 220) || song.cover || '',
    source: songSourceLabel(song),
    provider: song.provider || song.source || song.type || '',
    resolvedPlaybackProvider: song.resolvedPlaybackProvider || song.playbackProvider || song.audioProvider || song.providerResolved || '',
    duration: Number(song.duration) || 0,
    durationMs: Number(song.durationMs || song.dt) || 0,
  };
}
function prepareListenSessionSwitch(nextSong, continuing) {
  if (continuing && listenSession && isNeteaseListenSession(listenSession) &&
      nextSong && queueItemKey(nextSong) === listenSession.key) {
    tickListenSessionSnapshot(listenSession, true);
    // A stream replacement may reset currentTime before restoring the old position.
    listenSession.reloading = true;
    return;
  }
  finalizeListenSession(false, nextSong && nextSong.localUrl ? 'interrupt' : 'ui');
}
function resetListenClock(session, media) {
  session.lastWallAt = Date.now();
  session.lastAudioTime = media && isFinite(media.currentTime) ? media.currentTime : 0;
}
function beginListenSession(song, context) {
  if (!song) return;
  var snap = listenSongSnapshot(song);
  if (!snap.key) return;
  if (listenSession && listenSession.key !== snap.key) finalizeListenSession(false);
  // The progress timer can see the playing element before playAudio() resolves.
  if (listenSession && listenSession.key === snap.key) {
    if (listenSession.reloading) resetListenClock(listenSession, audio);
    listenSession.reloading = false;
    listenSession.song.trial = listenSession.song.trial || snap.trial;
    return;
  }
  if (isNeteaseListenSession({ song: snap }) && (!audio || audio.paused || audio.ended)) return;
  context = context || activeRadioContext || null;
  // Snapshot the originating playlist before switching queues can replace it.
  if (isNeteaseListenSession({ song: snap }) && !(context && context.playlistId) &&
      typeof queueHydrationState !== 'undefined' && queueHydrationState &&
      queueHydrationState.provider === 'netease' && typeof playQueue !== 'undefined' &&
      queueHydrationState.queueRef === playQueue && queueHydrationState.sourceId) {
    context = Object.assign({}, context, { playlistId: queueHydrationState.sourceId });
  }
  listenSession = {
    sessionId: createListenSessionId(),
    key: snap.key,
    song: snap,
    context: context,
    startedAt: Date.now(),
    lastWallAt: Date.now(),
    lastAudioTime: audio && isFinite(audio.currentTime) ? audio.currentTime : 0,
    listenMs: 0,
    maxProgress: 0,
    platformReported: false,
  };
  if (isNeteaseListenSession(listenSession)) {
    // Bind both the channel and account for this play, including pauses and queued retries.
    listenSession.mode = neteaseListenMode;
    listenSession.accountId = typeof loginStatus !== 'undefined' && loginStatus && loginStatus.loggedIn
      ? String(loginStatus.userId || '') : '';
    listenSession.reportedSeconds = 0;
    if (listenSession.mode === 'ncbl') startDesktopListen(listenSession);
    else reportListenSession({ action: 'startplay', listenMs: 0, context: context }, listenSession, 0);
  }
}
function startDesktopListen(session) {
  // The media element can start before it knows the stream duration.
  var durationMs = listenSessionActualDurationMs(session);
  if (!durationMs || session.desktopStarted) return;
  session.desktopStarted = true;
  session.desktopDurationMs = durationMs;
  reportListenSession({ action: 'startplay', listenMs: 0, context: session.context }, session, durationMs);
}
function tickListenSessionSnapshot(session, force) {
  if (!session || session.reloading || !audio || !isFinite(audio.currentTime)) return;
  if (audio.__mineradioQueueItemKey && audio.__mineradioQueueItemKey !== session.key) return;
  if (audio.seeking) return;
  if (audio.paused && !force) return;
  if (session.mode === 'ncbl' && !session.desktopStarted) startDesktopListen(session);
  var now = Date.now();
  var audioTime = isFinite(audio.currentTime) ? audio.currentTime : 0;
  var deltaByAudio = Math.max(0, audioTime - (session.lastAudioTime || 0)) * 1000;
  var deltaByWall = Math.max(0, now - (session.lastWallAt || now));
  // A forced snapshot (pause, switch, exit) must not credit a stalled clock.
  session.listenMs += Math.min(deltaByAudio, deltaByWall, 4200);
  session.lastWallAt = now;
  session.lastAudioTime = audioTime;
  session.maxProgress = Math.max(session.maxProgress || 0, audio.duration ? audioTime / audio.duration : 0);
}
function handleListenSeek(media, eventName) {
  var session = listenSession;
  if (!session || session.reloading || media !== audio) return;
  if (media.__mineradioQueueItemKey && media.__mineradioQueueItemKey !== session.key) return;
  // Native loop rewinds without firing 'ended'. A manual seek also rewinds,
  // but is covered by the progress bar's drag/settle interval.
  var manual = typeof progressDragState !== 'undefined' &&
    (progressDragState.active || progressDragState.previewSettleMedia === media);
  if (eventName === 'seeking' && media.loop && !manual && !media.paused &&
      isNeteaseListenSession(session) && media.duration > 3 && media.currentTime < 0.5 &&
      session.lastAudioTime >= media.duration - 0.75 && session.lastAudioTime <= media.duration) {
    var song = currentCoverSong();
    finalizeListenSession(true, 'playend');
    if (song && queueItemKey(song) === session.key) beginListenSession(song, session.context);
    return;
  }
  resetListenClock(session, media);
}
function updateListenStatsTick(force) {
  if (!audio || audio.seeking || audio.ended || (listenSession && listenSession.reloading)) return;
  if (audio.paused && !force) return;
  var song = currentCoverSong();
  if (!song) return;
  var key = queueItemKey(song);
  if (audio.__mineradioQueueItemKey && audio.__mineradioQueueItemKey !== key) return;
  if (!listenSession || listenSession.key !== key) beginListenSession(song, activeRadioContext);
  if (!listenSession) return;
  tickListenSessionSnapshot(listenSession, force);
}
function listenSessionActualDurationMs(session) {
  if (session && session.desktopDurationMs && (!audio || !isFinite(audio.duration) || audio.duration <= 0 ||
      (audio.__mineradioQueueItemKey && audio.__mineradioQueueItemKey !== session.key))) return session.desktopDurationMs;
  return audio && isFinite(audio.duration) && audio.duration > 0
    ? Math.round(audio.duration * 1000)
    : listenSnapshotDurationMs(session && session.song);
}
function listenSessionEffective(session, completed) {
  // This is the local journal threshold. The platform checks actual listenMs separately.
  if (isNeteaseListenSession(session)) return Math.round(session.listenMs) > 3000;
  return !!(session && (completed || session.listenMs >= 45000 || session.maxProgress >= 0.5 || (!audio || !audio.duration ? session.listenMs >= 30000 : false)));
}
function settleDesktopListen(session, completed, durationMs) {
  // A pause settles only whole seconds. Carry the fractional tail to the next
  // segment and round once on natural completion, never once per pause.
  var measured = Math.min(Math.round(session.listenMs), durationMs, 10800000);
  var delta = measured - session.reportedSeconds * 1000;
  if (delta < (completed ? 1000 : 5000)) return;
  var seconds = completed ? Math.round(delta / 1000) : Math.floor(delta / 1000);
  if (reportListenSession({
    listenMs: delta, completed: !!completed, end: completed ? 'playend' : 'interrupt', context: session.context
  }, session, durationMs)) session.reportedSeconds += seconds;
}
function flushListenSessionPlatformReport(completed) {
  if (!listenSession || listenSession.platformReported) return;
  var session = listenSession;
  if (isNeteaseListenSession(session) && session.mode !== 'ncbl') return;
  tickListenSessionSnapshot(session, true);
  if (session.mode === 'ncbl') return settleDesktopListen(session, completed, listenSessionActualDurationMs(session));
  if (!listenSessionEffective(session, completed)) return;
  session.platformReported = true;
  var snap = session.song || {};
  reportListenSession({
    key: session.key,
    name: snap.name || '未知歌曲',
    artist: snap.artist || '',
    listenMs: Math.round(session.listenMs),
    completed: !!completed,
    context: session.context || null,
  }, session, listenSessionActualDurationMs(session));
}
function finalizeListenSession(completed, reason) {
  if (!listenSession) return;
  var session = listenSession;
  tickListenSessionSnapshot(session, true);
  var actualDurationMs = listenSessionActualDurationMs(session);
  listenSession = null;
  if (session.mode === 'ncbl') {
    settleDesktopListen(session, completed, actualDurationMs);
    session.platformReported = true;
  }
  if (!listenSessionEffective(session, completed)) return;
  var now = Date.now();
  var snap = session.song || {};
  var record = {
    sessionId: session.sessionId || '',
    key: session.key,
    id: snap.id || '',
    mid: snap.mid || '',
    mediaMid: snap.mediaMid || '',
    hash: snap.hash || '',
    mixSongId: snap.mixSongId || '',
    albumId: snap.albumId || '',
    fee: snap.fee,
    providerSongId: snap.providerSongId || '',
    spotifyId: snap.spotifyId || '',
    uri: snap.uri || '',
    type: snap.type || 'song',
    sourceKey: snap.sourceKey || '',
    provider: snap.provider || '',
    resolvedPlaybackProvider: snap.resolvedPlaybackProvider || '',
    name: snap.name || '未知歌曲',
    artist: snap.artist || '',
    cover: snap.cover || '',
    source: snap.source || '',
    playedAt: now,
    listenMs: Math.round(session.listenMs),
    completed: !!completed,
    context: session.context || null,
  };
  listenStatsState.history = [record].concat((listenStatsState.history || []).filter(function (item) { return item && item.key !== record.key; })).slice(0, 180);
  var songStat = listenStatsState.songs[record.key] || { key: record.key, name: record.name, artist: record.artist, cover: record.cover, source: record.source, plays: 0, listenMs: 0, completed: 0, lastPlayedAt: 0 };
  songStat.name = record.name;
  songStat.artist = record.artist;
  songStat.cover = record.cover || songStat.cover || '';
  songStat.source = record.source || songStat.source || '';
  songStat.plays += 1;
  songStat.listenMs += record.listenMs;
  songStat.completed += completed ? 1 : 0;
  songStat.lastPlayedAt = now;
  listenStatsState.songs[record.key] = songStat;
  String(record.artist || '').split(/\s*\/\s*|\s*,\s*|、|&/).forEach(function (name) {
    name = name.trim();
    if (!name) return;
    var artistStat = listenStatsState.artists[name] || { name: name, plays: 0, listenMs: 0, lastPlayedAt: 0 };
    artistStat.plays += 1;
    artistStat.listenMs += record.listenMs;
    artistStat.lastPlayedAt = now;
    listenStatsState.artists[name] = artistStat;
  });
  recordListenRollupV2(record);
  saveListenStatsState();
  if (!session.platformReported && !(reason === 'exit' && isNeteaseListenSession(session))) {
    session.platformReported = true;
    session.end = reason || 'ui';
    reportListenSession(record, session, actualDurationMs);
  }
  if (emptyHomeActive) renderHomeDiscover();
}
function mostPlayedSong() {
  var list = Object.keys(listenStatsState.songs || {}).map(function (key) { return listenStatsState.songs[key]; });
  list.sort(function (a, b) { return (b.plays - a.plays) || (b.listenMs - a.listenMs) || (b.lastPlayedAt - a.lastPlayedAt); });
  return list[0] || null;
}
function topListenArtist() {
  var list = Object.keys(listenStatsState.artists || {}).map(function (key) { return listenStatsState.artists[key]; });
  list.sort(function (a, b) { return (b.plays - a.plays) || (b.listenMs - a.listenMs) || (b.lastPlayedAt - a.lastPlayedAt); });
  return list[0] || null;
}
function homeListenSummary() {
  var recent = (listenStatsState.history || [])[0] || null;
  var topSong = mostPlayedSong();
  var topArtist = topListenArtist();
  var totalPlays = Object.keys(listenStatsState.songs || {}).reduce(function (sum, key) { return sum + ((listenStatsState.songs[key] && listenStatsState.songs[key].plays) || 0); }, 0);
  return { recent: recent, topSong: topSong, topArtist: topArtist, totalPlays: totalPlays };
}
if (typeof window !== 'undefined' && window.addEventListener) {
  window.addEventListener('online', function () { flushPendingListenReports(); });
  window.addEventListener('pagehide', function () { finalizeListenSession(false, 'exit'); });
  window.addEventListener('beforeunload', function () { finalizeListenSession(false, 'exit'); });
  setTimeout(function () { flushPendingListenReports(); }, 1500);
}
