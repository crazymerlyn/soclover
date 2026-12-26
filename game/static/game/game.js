(() => {
  'use strict';

  const root = document.getElementById('gameRoot');
  if (!root) return;

  const ROOM_CODE = root.dataset.roomCode;
  const MY_ID = Number(root.dataset.myId);
  let isHost = root.dataset.isHost === 'true';
  let myRejoinToken = root.dataset.rejoinToken || '';

  const POSITIONS = ['nw', 'ne', 'sw', 'se'];
  const DIR_INDEX = { n: 0, e: 1, s: 2, w: 3 };
  const ACTIVE_DIRS_BY_POS = {
    nw: new Set(['n', 'w']),
    ne: new Set(['n', 'e']),
    sw: new Set(['s', 'w']),
    se: new Set(['s', 'e']),
  };

  let lastState = null;
  let lastEtag = null;
  let inFlightPoll = false;
  let pollTimer = null;
  let pollIntervalMs = 2000;

  let renderedViewKey = '';
  let navigating = false;
  let currentCloverKey = '';
  let localDraftBoard = { nw: null, ne: null, sw: null, se: null };
  let compDraftBoard = { nw: null, ne: null, sw: null, se: null };
  let poolRotations = {}; // card_idx -> 0..3
  let undoStack = [];
  let localBoardVersion = -1;
  let localAttempt = 1;
  let selectedCardIdx = null;
  let selectedSlotPos = null;
  let hoveredPos = null;
  let focusedEdge = null;
  let focusedSlotPos = 'nw';
  let peekSolution = false;
  let attemptFeedback = '';
  let pendingOpsCount = 0;
  let opQueue = Promise.resolve();
  let dragPayload = null;
  let touchDrag = null;
  let lastSpinEffect = null;
  let pulsedPositions = new Set();
  let confettiShownKey = '';
  let timerPlayedForDeadline = null;
  let timerInterval = null;

  function getCsrfToken() {
    if (typeof CSRF_TOKEN === 'string' && CSRF_TOKEN) return CSRF_TOKEN;
    const match = document.cookie.match('(^|;) ?csrftoken=([^;]*)');
    return match ? match[2] : '';
  }

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  async function copyToClipboard(text, btn, resetLabel) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
    }
    if (btn) {
      btn.textContent = '✅ Copied!';
      setTimeout(() => { btn.textContent = resetLabel; }, 2000);
    }
  }

  document.getElementById('copyMyRejoinBtn')?.addEventListener('click', e => {
    if (!myRejoinToken) return;
    const url = `${window.location.origin}/room/${ROOM_CODE}/rejoin/${myRejoinToken}/`;
    copyToClipboard(url, e.currentTarget, '🔑 Rejoin Link');
  });

  document.getElementById('leaveRoomBtn')?.addEventListener('click', async () => {
    if (!confirm('Leave this room?')) return;
    await apiPost(`/api/${ROOM_CODE}/leave/`, {});
    window.location.href = '/';
  });

  async function apiPost(path, body) {
    const resp = await fetch(path, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken(),
      },
      body: JSON.stringify(body || {}),
    });
    const ct = resp.headers.get('content-type') || '';
    const data = ct.includes('json') ? await resp.json() : { error: 'Unexpected server response.' };
    if (!resp.ok && !data.error) {
      data.error = `Request failed (${resp.status})`;
    }
    data._status = resp.status;
    return data;
  }

  // ─────────── Rotation & Word Helpers ─────────────────────────────────────
  function getRotation(entry) {
    if (!entry) return 0;
    if (entry.rotation !== undefined && entry.rotation !== null) {
      return ((Number(entry.rotation) % 4) + 4) % 4;
    }
    return entry.flipped ? 2 : 0;
  }

  function cardWord(cardEntry, direction, rotation) {
    if (!cardEntry || !Array.isArray(cardEntry.words)) return '?';
    const idx = ((DIR_INDEX[direction] - rotation) % 4 + 4) % 4;
    return cardEntry.words[idx];
  }

  function getCardByIdx(cards, idx) {
    return (cards || []).find(c => c.idx === idx) || null;
  }

  function derivedEdge(cards, board, pos1, dir1, pos2, dir2) {
    const s1 = board[pos1];
    const s2 = board[pos2];
    const w1 = s1 ? cardWord(getCardByIdx(cards, s1.idx), dir1, getRotation(s1)) : '?';
    const w2 = s2 ? cardWord(getCardByIdx(cards, s2.idx), dir2, getRotation(s2)) : '?';
    return [w1, w2];
  }

  function cloneBoard(board) {
    const out = {};
    for (const pos of POSITIONS) {
      const s = board && board[pos];
      out[pos] = s ? { ...s } : null;
    }
    return out;
  }

  function pushUndo(board) {
    undoStack.push(cloneBoard(board));
    if (undoStack.length > 20) undoStack.shift();
  }

  function normalizeStem(word) {
    const clean = String(word || '').trim().toUpperCase().replace(/[^A-Z]/g, '');
    if (clean.length <= 3) return clean;
    if (clean.endsWith('IES') && clean.length > 4) return clean.slice(0, -3) + 'Y';
    if (/(CHES|SHES|XES|ZES|SES|OES)$/.test(clean) && clean.length >= 5) return clean.slice(0, -2);
    if (clean.endsWith('S') && !clean.endsWith('SS') && clean.length > 4) return clean.slice(0, -1);
    if (clean.endsWith('ING') && clean.length > 6) return clean.slice(0, -3);
    if (clean.endsWith('ED') && clean.length > 5) return clean.slice(0, -2);
    return clean;
  }

  function clueConflictsWithCards(clue, cardWordsList) {
    const raw = String(clue || '').trim().toUpperCase();
    const alpha = raw.replace(/[^A-Z]/g, '');
    const cStem = normalizeStem(raw);
    for (const cw of cardWordsList) {
      const cwUpper = String(cw).trim().toUpperCase();
      const cwAlpha = cwUpper.replace(/[^A-Z]/g, '');
      if (raw === cwUpper || (alpha && alpha === cwAlpha)) return cwUpper;
      const cwStem = normalizeStem(cwUpper);
      if (cStem.length >= 4 && cwStem.length >= 4 && cStem === cwStem) return cwUpper;
    }
    return null;
  }

  function launchConfetti() {
    const existing = document.querySelector('.confetti-layer');
    if (existing) existing.remove();
    const layer = document.createElement('div');
    layer.className = 'confetti-layer';
    const colors = ['#1f6f3e', '#22c55e', '#f59e0b', '#3b82f6', '#ef4444', '#a855f7'];
    for (let i = 0; i < 48; i++) {
      const piece = document.createElement('div');
      piece.className = 'confetti-piece';
      piece.style.left = `${(i * 2.1 + (i % 5) * 1.7) % 100}%`;
      piece.style.background = colors[i % colors.length];
      piece.style.animationDelay = `${(i % 10) * 0.06}s`;
      layer.appendChild(piece);
    }
    document.body.appendChild(layer);
    setTimeout(() => layer.remove(), 3200);
  }

  function renderCardFace(words, rotation, opts = {}) {
    const pos = opts.pos || null;
    const activeSet = pos ? ACTIVE_DIRS_BY_POS[pos] : null;
    const rot = rotation || 0;
    const wordHtml = ['n', 'e', 's', 'w'].map(dir => {
      const w = cardWord({ words }, dir, rot);
      const activeCls = activeSet && activeSet.has(dir) ? 'cw-active' : '';
      return `<div class="cw cw-${dir} ${activeCls}" title="${escapeHtml(w)}">${escapeHtml(w)}</div>`;
    }).join('');

    const classes = ['clover-card'];
    if (opts.locked) classes.push('is-locked');
    else if (opts.wrong) classes.push('is-wrong');
    if (opts.interactive) classes.push('interactive');
    if (opts.slotSelected) classes.push('slot-selected');
    if (opts.spinClass) classes.push(opts.spinClass);
    if (opts.pulse) classes.push('slot-pulse');
    if (opts.extraClass) classes.push(opts.extraClass);

    const centerInner = opts.centerHtml || '<div class="card-hole"></div>';
    return `<div class="${classes.join(' ')}" ${opts.attrs || ''}>
      ${wordHtml}
      <div class="card-center">${centerInner}</div>
    </div>`;
  }

  // ─────────── Polling with ETag / 304 ─────────────────────────────────────
  async function poll(force = false) {
    if (inFlightPoll || navigating) return;
    inFlightPoll = true;
    try {
      const headers = {};
      if (!force && lastEtag) headers['If-None-Match'] = lastEtag;
      const resp = await fetch(`/api/${ROOM_CODE}/state/`, { headers });
      if (navigating || resp.status === 304) return;
      if (resp.status === 403 || resp.status === 404) {
        navigating = true;
        if (pollTimer) clearInterval(pollTimer);
        window.location.href = '/';
        return;
      }
      const ct = resp.headers.get('content-type') || '';
      if (!ct.includes('json')) return;
      const etag = resp.headers.get('ETag');
      if (etag) lastEtag = etag;
      const state = await resp.json();
      if (state.phase === 'lobby') {
        navigating = true;
        if (pollTimer) clearInterval(pollTimer);
        window.location.href = `/room/${ROOM_CODE}/lobby/`;
        return;
      }
      lastState = state;
      render(state);
    } catch (e) {
      console.error('Poll error:', e);
    } finally {
      inFlightPoll = false;
    }
  }

  function schedulePolling(ms) {
    if (pollTimer && pollIntervalMs === ms) return;
    if (pollTimer) clearInterval(pollTimer);
    pollIntervalMs = ms;
    pollTimer = setInterval(() => poll(false), pollIntervalMs);
  }

  // ─────────── Writing Countdown Timer ─────────────────────────────────────
  function updateTimerDisplay(state) {
    const pill = document.getElementById('timerPill');
    if (!pill) return;
    if (state.phase !== 'writing' || !state.writing_deadline_ts) {
      pill.style.display = 'none';
      if (timerInterval) { clearInterval(timerInterval); timerInterval = null; }
      return;
    }
    const tick = () => {
      const nowSec = Math.floor(Date.now() / 1000);
      const rem = Math.max(0, state.writing_deadline_ts - nowSec);
      const mins = Math.floor(rem / 60);
      const secs = String(rem % 60).padStart(2, '0');
      pill.style.display = 'inline-block';
      pill.classList.remove('timer-warn', 'timer-expired');
      if (rem === 0) {
        pill.textContent = '⏱ 0:00';
        pill.classList.add('timer-expired');
        if (timerPlayedForDeadline !== state.writing_deadline_ts) {
          timerPlayedForDeadline = state.writing_deadline_ts;
          window.SoCloverAudio?.playTimerDone();
        }
      } else {
        pill.textContent = `⏱ ${mins}:${secs}`;
        if (rem <= 30) pill.classList.add('timer-warn');
      }
    };
    tick();
    if (!timerInterval) timerInterval = setInterval(tick, 1000);
  }

  // ─────────── Main Render ─────────────────────────────────────────────────
  function render(state) {
    isHost = Boolean(state.is_host);
    if (state.my_rejoin_token) myRejoinToken = state.my_rejoin_token;
    const me = (state.players || []).find(p => p.id === MY_ID);
    const isComp = state.game_mode === 'competitive';

    document.getElementById('topRoomLabel').textContent = `Room ${state.room_code} · Round ${state.round_number || 1}`;
    document.getElementById('playerNameLabel').textContent = me ? `${me.name}${isHost ? ' (Host)' : ''}` : '';

    if (isComp) {
      document.getElementById('scoreCardTitle').textContent = 'My Score';
      document.getElementById('teamScoreVal').textContent = `${me ? me.score : 0} pts`;
    } else {
      document.getElementById('scoreCardTitle').textContent = 'Team Score';
      document.getElementById('teamScoreVal').textContent = `${state.team_score ?? 0} / ${state.max_team_score ?? 0}`;
    }

    const modeTag = isComp ? 'Competitive' : 'Co-op';
    const decoyText = state.decoy_count === 0 ? '0 decoys' : (state.decoy_count === 1 ? '1 decoy' : `${state.decoy_count} decoys`);
    document.getElementById('roundMeta').textContent = `Round ${state.round_number || 1} · ${modeTag} · ${decoyText}`;

    updateTimerDisplay(state);
    renderPlayerList(state);
    renderActivityBox(state);

    if (state.error) {
      document.getElementById('mainArea').innerHTML = `<div class="section-box"><h3>Error</h3><p>${escapeHtml(state.error)}</p></div>`;
      return;
    }

    schedulePolling(state.phase === 'guessing' && !isComp ? 1500 : 2000);

    switch (state.phase) {
      case 'writing':
        renderWriting(state);
        break;
      case 'guessing':
        renderGuessing(state);
        break;
      case 'scoring':
        renderScoring(state);
        break;
      case 'finished':
        renderFinished(state);
        break;
    }
  }

  function renderPlayerList(state) {
    const activeOwnerId = state.guessing ? state.guessing.owner_id : null;
    const isComp = state.game_mode === 'competitive';
    const readySet = new Set(state.guessing?.ready_voters || []);

    document.getElementById('playerList').innerHTML = (state.players || []).map(p => {
      let dotCls = '';
      if (state.phase === 'writing') {
        dotCls = p.clues_submitted ? 'done' : '';
      } else if (state.phase === 'guessing' || state.phase === 'scoring') {
        if (p.id === activeOwnerId) dotCls = 'active';
        else if (isComp ? p.guess_submitted : (p.clover_resolved || readySet.has(p.id))) dotCls = 'done';
      } else if (state.phase === 'finished') {
        dotCls = 'done';
      }

      const isMe = p.id === MY_ID;
      const canKick = isHost && !isMe && !p.is_bot;
      const canTransfer = isHost && !isMe && !p.is_bot;
      const canShareRejoin = isHost && !isMe && !p.is_bot && p.rejoin_token;
      const scoreBadge = isComp
        ? (p.is_bot ? '' : `<span style="margin-left:4px;font-size:0.75rem;color:var(--clover-dark);font-weight:800;">${p.score}pt</span>`)
        : (p.clover_resolved ? `<span style="margin-left:4px;font-size:0.75rem;color:var(--clover-dark);font-weight:800;">${p.clover_score}/6</span>` : '');

      return `<div class="player-row">
        <span class="sp-dot ${dotCls}"></span>
        <span style="font-weight:${isMe ? '700' : '500'};">
          ${escapeHtml(p.name)}${isMe ? ' (you)' : ''}${p.is_host ? ' 👑' : ''}${p.is_visitor ? ' 👁' : ''}${p.id === activeOwnerId ? ' 🍀' : ''}
        </span>
        ${scoreBadge}
        <div style="margin-left:auto;display:flex;align-items:center;gap:2px;">
          ${canTransfer ? `<button type="button" class="icon-mini-btn" data-transfer-id="${p.id}" data-transfer-name="${escapeHtml(p.name)}" title="Make ${escapeHtml(p.name)} host">👑</button>` : ''}
          ${canShareRejoin ? `<button type="button" class="icon-mini-btn" data-rejoin-token="${escapeHtml(p.rejoin_token)}" title="Copy rejoin link for ${escapeHtml(p.name)}">🔗</button>` : ''}
          ${canKick ? `<button type="button" class="kick-btn" data-kick-id="${p.id}" data-kick-name="${escapeHtml(p.name)}" title="Kick player">✕</button>` : ''}
        </div>
      </div>`;
    }).join('');

    document.querySelectorAll('#playerList [data-transfer-id]').forEach(btn => {
      btn.addEventListener('click', () => transferHost(Number(btn.dataset.transferId), btn.dataset.transferName));
    });
    document.querySelectorAll('#playerList [data-rejoin-token]').forEach(btn => {
      btn.addEventListener('click', () => {
        const url = `${window.location.origin}/room/${ROOM_CODE}/rejoin/${btn.dataset.rejoinToken}/`;
        copyToClipboard(url, btn, '🔗');
      });
    });
    document.querySelectorAll('#playerList [data-kick-id]').forEach(btn => {
      btn.addEventListener('click', () => kickPlayer(Number(btn.dataset.kickId), btn.dataset.kickName));
    });
  }

  function renderActivityBox(state) {
    const box = document.getElementById('activityBox');
    if (!box) return;
    if (state.phase !== 'guessing' || state.game_mode !== 'coop' || !state.guessing) {
      box.innerHTML = '';
      return;
    }
    const items = (state.guessing.activity_log || []).slice(-4).reverse();
    if (!items.length) {
      box.innerHTML = '';
      return;
    }
    box.innerHTML = `
      <div class="sidebar-section">
        <h4>Live Activity</h4>
        <ul class="activity-list">
          ${items.map(it => `<li class="activity-item"><strong>${escapeHtml(it.by)}</strong> ${escapeHtml(it.text)}</li>`).join('')}
        </ul>
      </div>
    `;
  }

  // ─────────── Writing Phase ───────────────────────────────────────────────
  function draftStorageKey(roundNum) {
    return `soclover_draft_${ROOM_CODE}_${roundNum}_${MY_ID}`;
  }

  function renderWriting(state) {
    const w = state.writing;
    if (!w) return;
    document.getElementById('phaseLabel').textContent = '✏️ Writing Clues';

    if (w.error) {
      renderedViewKey = '';
      document.getElementById('sidebarExtra').innerHTML = '';
      document.getElementById('mainArea').innerHTML = `<div class="section-box"><h3>Error</h3><p>${escapeHtml(w.error)}</p></div>`;
      return;
    }

    document.getElementById('sidebarExtra').innerHTML = `
      <div class="sidebar-section">
        <h4>Clues Progress</h4>
        <div style="font-weight:800;font-size:1.15rem;color:var(--clover-dark);">${w.done_count} / ${w.total_writers} submitted</div>
      </div>
    `;

    const viewKey = `writing:${Boolean(w.visitor)}:${Boolean(w.submitted)}:${state.round_number}`;
    if (renderedViewKey === viewKey) return;
    renderedViewKey = viewKey;

    if (w.visitor) {
      document.getElementById('mainArea').innerHTML = `
        <div class="section-box" style="text-align:center;padding:36px 20px;">
          <div style="font-size:2.2rem;margin-bottom:8px;">👁</div>
          <h3>Joined as Visitor</h3>
          <p style="color:var(--muted);">Players are writing clues right now (${w.done_count}/${w.total_writers} done).<br>You'll join the guessing team as soon as clues are ready!</p>
        </div>`;
      return;
    }

    const arr = w.arrangement;
    const edges = w.edges;
    const clues = { ...(w.clues || {}) };
    const sub = Boolean(w.submitted);
    const key = draftStorageKey(state.round_number || 1);

    if (!sub) {
      try {
        const saved = JSON.parse(localStorage.getItem(key) || 'null');
        if (saved && typeof saved === 'object') {
          for (const k of ['n', 'e', 's', 'w']) {
            if (!clues[k] && saved[k]) clues[k] = saved[k];
          }
        }
      } catch {}
    }

    const cardWordsList = [];
    for (const pos of POSITIONS) {
      for (const word of (arr[pos]?.words || [])) {
        cardWordsList.push(String(word).toUpperCase());
      }
    }

    const clueLeafHtml = (edgeKey, label) => {
      const pair = edges[edgeKey] ? `${escapeHtml(edges[edgeKey][0])} · ${escapeHtml(edges[edgeKey][1])}` : '? · ?';
      const val = clues[edgeKey] || '';
      return `<div class="clue-leaf clue-${edgeKey}" id="leaf_${edgeKey}">
        <div class="clue-edge-label">${label}</div>
        <div class="clue-words-pair">${pair}</div>
        <input id="clue_${edgeKey}" class="clue-input" type="text" maxlength="30"
               placeholder="1 word…" value="${escapeHtml(val)}" ${sub ? 'disabled' : ''}>
        <div class="clue-warn" id="warn_${edgeKey}"></div>
      </div>`;
    };

    const cardHtml = pos => `<div class="board-slot" data-slot="${pos}">${renderCardFace(arr[pos].words, getRotation(arr[pos]), { pos })}</div>`;

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <h3>Write Your 4 Clues 🍀</h3>
        <p style="color:var(--muted);font-size:0.9rem;margin-bottom:12px;">
          Write <strong>one single-word clue</strong> for each edge linking the two highlighted words. Cannot match any card word or its plural/stem.
        </p>

        <div class="clover-board">
          ${clueLeafHtml('n', 'North')}
          ${clueLeafHtml('w', '◀ West')}
          <div class="clover-mat">${cardHtml('nw')}${cardHtml('ne')}${cardHtml('sw')}${cardHtml('se')}</div>
          ${clueLeafHtml('e', 'East ▶')}
          ${clueLeafHtml('s', 'South')}
        </div>

        ${!sub ? `
          <div style="text-align:center;margin-top:16px;">
            <button type="button" id="submitCluesBtn" class="btn btn-green">Submit Clues ✔</button>
          </div>
        ` : `
          <div class="msg-success" style="text-align:center;display:flex;align-items:center;justify-content:center;gap:12px;flex-wrap:wrap;">
            <span>✅ Clues submitted! Waiting for the remaining players…</span>
            <button type="button" id="editCluesBtn" class="btn btn-outline btn-sm">✏️ Edit Clues</button>
          </div>
        `}
      </div>
    `;

    if (!sub) {
      const saveDraft = () => {
        try {
          localStorage.setItem(key, JSON.stringify({
            n: document.getElementById('clue_n')?.value || '',
            e: document.getElementById('clue_e')?.value || '',
            s: document.getElementById('clue_s')?.value || '',
            w: document.getElementById('clue_w')?.value || '',
          }));
        } catch {}
      };

      const validateClues = () => {
        let allFilled = true;
        let hasError = false;
        for (const k of ['n', 'e', 's', 'w']) {
          const inp = document.getElementById(`clue_${k}`);
          const leaf = document.getElementById(`leaf_${k}`);
          const warn = document.getElementById(`warn_${k}`);
          const val = (inp.value || '').trim();
          let msg = '';
          if (!val) allFilled = false;
          else if (/\s/.test(val)) msg = 'One word only (no spaces)';
          else {
            const conflict = clueConflictsWithCards(val, cardWordsList);
            if (conflict) msg = `Too close to "${conflict}"`;
          }
          leaf.classList.toggle('has-error', Boolean(msg));
          warn.textContent = msg;
          if (msg) hasError = true;
        }
        const btn = document.getElementById('submitCluesBtn');
        if (btn) btn.disabled = !allFilled || hasError;
      };

      for (const k of ['n', 'e', 's', 'w']) {
        document.getElementById(`clue_${k}`).addEventListener('input', () => {
          saveDraft();
          validateClues();
        });
      }
      document.getElementById('submitCluesBtn').addEventListener('click', () => submitClues(key));
      validateClues();
    } else {
      document.getElementById('editCluesBtn')?.addEventListener('click', unsubmitClues);
    }
  }

  async function submitClues(storageKey) {
    const getVal = id => (document.getElementById(id)?.value || '').trim();
    const clues = { n: getVal('clue_n'), e: getVal('clue_e'), s: getVal('clue_s'), w: getVal('clue_w') };
    const btn = document.getElementById('submitCluesBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Submitting…'; }

    const d = await apiPost(`/api/${ROOM_CODE}/submit-clues/`, clues);
    if (d.success) {
      window.SoCloverAudio?.playSuccess();
      try { localStorage.removeItem(storageKey); } catch {}
      renderedViewKey = '';
      poll(true);
    } else {
      alert(d.error || 'Could not submit clues.');
      if (btn) { btn.disabled = false; btn.textContent = 'Submit Clues ✔'; }
    }
  }

  async function unsubmitClues() {
    const btn = document.getElementById('editCluesBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Opening…'; }
    const d = await apiPost(`/api/${ROOM_CODE}/unsubmit-clues/`, {});
    if (d.success) {
      renderedViewKey = '';
      poll(true);
    } else {
      alert(d.error || 'Could not reopen clues.');
      poll(true);
    }
  }

  // ─────────── Guessing Phase ──────────────────────────────────────────────
  function renderGuessing(state) {
    const g = state.guessing;
    if (!g) return;
    if (g.error) {
      document.getElementById('mainArea').innerHTML = `<div class="section-box"><h3>Error</h3><p>${escapeHtml(g.error)}</p></div>`;
      return;
    }

    const isComp = state.game_mode === 'competitive';
    document.getElementById('phaseLabel').textContent =
      `🔍 Solving ${g.owner_name}'s Clover (${g.clover_index + 1}/${g.total_clovers})`;

    document.getElementById('sidebarExtra').innerHTML = isComp
      ? `<div class="sidebar-section">
           <h4>Current Turn</h4>
           <div style="font-weight:800;color:var(--clover-dark);">${escapeHtml(g.owner_name)}'s Clover</div>
           <div style="font-size:0.84rem;color:var(--muted);margin-top:4px;">Submitted: ${g.submitted_count || 0} / ${g.total_guessers || 0}</div>
         </div>`
      : `<div class="sidebar-section">
           <h4>Current Turn</h4>
           <div style="font-weight:800;color:var(--clover-dark);">${escapeHtml(g.owner_name)}'s Clover</div>
           <div style="font-size:0.84rem;color:var(--muted);margin-top:4px;">
             Clover ${g.clover_index + 1} of ${g.total_clovers} · Attempt ${g.attempt} of 2
           </div>
         </div>`;

    const cloverKey = `${state.round_number}:${g.owner_id}:${g.clover_index}`;
    const turnChanged = currentCloverKey !== cloverKey;
    if (turnChanged) {
      currentCloverKey = cloverKey;
      selectedCardIdx = null;
      selectedSlotPos = null;
      hoveredPos = null;
      focusedEdge = null;
      focusedSlotPos = 'nw';
      peekSolution = false;
      attemptFeedback = '';
      poolRotations = {};
      undoStack = [];
      pulsedPositions = new Set();
      lastSpinEffect = null;
      localBoardVersion = -1;
      localAttempt = g.attempt;
      localDraftBoard = cloneBoard(g.draft_board);
      compDraftBoard = g.my_guess?.arrangement ? cloneBoard(g.my_guess.arrangement) : { nw: null, ne: null, sw: null, se: null };
    }

    const viewKey = `guessing:${state.game_mode}:${cloverKey}:${g.is_spectator}:${Boolean(g.my_guess?.submitted)}`;
    const modeChanged = renderedViewKey !== viewKey;
    renderedViewKey = viewKey;

    if (isComp) {
      if (g.is_spectator) renderSpectatorView(g, true);
      else if (g.my_guess && g.my_guess.submitted) renderCompetitiveWaiting(g);
      else renderGuesserView(g, true);
      return;
    }

    if (pendingOpsCount === 0) {
      if (g.attempt === 2 && localAttempt === 1) {
        const first = (g.attempt_history || [])[0];
        const lockedCount = first ? (first.correct_positions || []).length : 0;
        attemptFeedback = `Attempt 1 checked: ${lockedCount}/4 cards locked in! Wrong cards returned to the pool for Attempt 2.`;
        undoStack = [];
        window.SoCloverAudio?.playPartial();
      }
      if (turnChanged || modeChanged || g.board_version !== localBoardVersion || g.attempt !== localAttempt) {
        if (!turnChanged && g.board_version !== localBoardVersion) {
          pulsedPositions = new Set();
          for (const pos of POSITIONS) {
            if (JSON.stringify(localDraftBoard[pos]) !== JSON.stringify(g.draft_board?.[pos])) {
              pulsedPositions.add(pos);
            }
          }
        }
        localDraftBoard = cloneBoard(g.draft_board);
        localBoardVersion = g.board_version;
        localAttempt = g.attempt;
        selectedSlotPos = null;
      }
    }

    if (g.is_spectator) renderSpectatorView(g, false);
    else renderGuesserView(g, false);
  }

  function renderCompetitiveWaiting(g) {
    document.getElementById('mainArea').innerHTML = `
      <div class="section-box" style="text-align:center;padding:34px 20px;">
        <div style="font-size:2rem;margin-bottom:8px;">✅</div>
        <h3>Guess Submitted! (${g.my_guess.score}/4)</h3>
        <p style="color:var(--muted);margin-top:6px;">
          Waiting for the remaining players (${g.submitted_count} / ${g.total_guessers} done)…
        </p>
      </div>
    `;
  }

  function renderSpectatorView(g, isComp) {
    const cards = g.cards || [];
    const clues = g.clues || {};
    const board = isComp ? { nw: null, ne: null, sw: null, se: null } : localDraftBoard;
    const placedIds = new Set(POSITIONS.map(p => board[p]?.idx).filter(x => x !== undefined));

    const edgeWords = {
      n: derivedEdge(cards, board, 'nw', 'n', 'ne', 'n'),
      e: derivedEdge(cards, board, 'ne', 'e', 'se', 'e'),
      s: derivedEdge(cards, board, 'sw', 's', 'se', 's'),
      w: derivedEdge(cards, board, 'nw', 'w', 'sw', 'w'),
    };

    const leafHtml = (edge, label) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-edge-label">${label}</div>
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(edgeWords[edge][0])} · ${escapeHtml(edgeWords[edge][1])}</div>
      </div>`;

    const slotHtml = pos => {
      const slot = board[pos];
      if (!slot) {
        return `<div class="board-slot" data-slot="${pos}"><div class="drop-slot" style="cursor:default;">${isComp ? pos.toUpperCase() : 'Empty'}</div></div>`;
      }
      const card = getCardByIdx(cards, slot.idx);
      const centerHtml = slot.locked
        ? `<span class="lock-pill">✓ Locked</span>`
        : `${slot.by ? `<span class="by-tag">${escapeHtml(slot.by)}</span>` : '<div class="card-hole"></div>'}`;
      return `<div class="board-slot" data-slot="${pos}">${renderCardFace(card ? card.words : ['?', '?', '?', '?'], getRotation(slot), {
        pos,
        locked: slot.locked,
        pulse: pulsedPositions.has(pos),
        centerHtml,
      })}</div>`;
    };

    let solutionHtml = '';
    if (peekSolution && g.owner_solution) {
      const sol = g.owner_solution;
      const solEdges = sol.edges || {};
      const solArr = sol.arrangement || {};
      const solLeaf = (edge, label) => `
        <div class="clue-leaf clue-${edge}">
          <div class="clue-edge-label">${label}</div>
          <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
          <div class="clue-words-pair">${escapeHtml(solEdges[edge]?.[0] || '?')} · ${escapeHtml(solEdges[edge]?.[1] || '?')}</div>
        </div>`;
      const solSlot = pos => {
        const c = solArr[pos];
        return `<div class="board-slot" data-slot="${pos}">${renderCardFace(c ? c.words : ['?', '?', '?', '?'], getRotation(c), { pos, locked: true })}</div>`;
      };
      solutionHtml = `
        <div style="margin-top:14px;">
          <div class="clover-board compact">
            ${solLeaf('n', 'North')}${solLeaf('w', '◀ West')}
            <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
            ${solLeaf('e', 'East ▶')}${solLeaf('s', 'South')}
          </div>
        </div>`;
    }

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <div class="spectator-banner">
          🤫 <strong>It's your clover!</strong> Stay silent while ${isComp ? `players guess (${g.submitted_count}/${g.total_guessers} submitted)` : `your teammates solve it live (Attempt ${g.attempt} of 2)`}.
        </div>

        <div class="clover-board">
          ${leafHtml('n', 'North')}
          ${leafHtml('w', '◀ West')}
          <div class="clover-mat">${slotHtml('nw')}${slotHtml('ne')}${slotHtml('sw')}${slotHtml('se')}</div>
          ${leafHtml('e', 'East ▶')}
          ${leafHtml('s', 'South')}
        </div>

        <div class="card-pool">
          ${cards.map(c => {
            const isPlaced = placedIds.has(c.idx);
            return `<div class="pool-card ${isPlaced ? 'placed' : ''}" style="cursor:default;">
              <div class="cw cw-n">${escapeHtml(c.words[0])}</div>
              <div class="cw cw-e">${escapeHtml(c.words[1])}</div>
              <div class="cw cw-s">${escapeHtml(c.words[2])}</div>
              <div class="cw cw-w">${escapeHtml(c.words[3])}</div>
              <div class="card-center"><div class="card-hole"></div></div>
            </div>`;
          }).join('')}
        </div>

        <div style="text-align:center;margin-top:12px;">
          <button type="button" id="togglePeekBtn" class="btn btn-outline btn-sm">
            ${peekSolution ? '🙈 Hide My Solution' : '👀 Peek at My Secret Solution'}
          </button>
          ${solutionHtml}
        </div>
      </div>
    `;

    pulsedPositions = new Set();
    document.getElementById('togglePeekBtn').addEventListener('click', () => {
      peekSolution = !peekSolution;
      renderSpectatorView(g, isComp);
    });
  }

  function renderGuesserView(g, isComp) {
    const cards = g.cards || [];
    const clues = g.clues || {};
    const board = isComp ? compDraftBoard : localDraftBoard;
    const placedIds = new Set(POSITIONS.map(p => board[p]?.idx).filter(x => x !== undefined));
    const allFilled = POSITIONS.every(p => Boolean(board[p]));
    const hasUnlocked = POSITIONS.some(p => board[p] && !board[p].locked);

    const readyVoters = g.ready_voters || [];
    const eligibleCount = g.eligible_guesser_count || 1;
    const useConsensus = !isComp && eligibleCount >= 2;
    const iAmReady = readyVoters.includes(MY_ID);

    const edgeWords = {
      n: derivedEdge(cards, board, 'nw', 'n', 'ne', 'n'),
      e: derivedEdge(cards, board, 'ne', 'e', 'se', 'e'),
      s: derivedEdge(cards, board, 'sw', 's', 'se', 's'),
      w: derivedEdge(cards, board, 'nw', 'w', 'sw', 'w'),
    };

    const leafHtml = (edge, label) => `
      <div class="clue-leaf interactive-clue clue-${edge} ${focusedEdge === edge ? 'focused' : ''}" data-focus-leaf="${edge}" tabindex="0" title="Click to spotlight ${label} clue">
        <div class="clue-edge-label">${label}</div>
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(edgeWords[edge][0])} · ${escapeHtml(edgeWords[edge][1])}</div>
      </div>`;

    const slotHtml = pos => {
      const slot = board[pos];
      if (!slot) {
        const hint = selectedCardIdx !== null ? 'Tap to place' : (selectedSlotPos ? 'Tap to move' : 'Tap or drop');
        return `<div class="board-slot" data-slot="${pos}">
          <div class="drop-slot" data-drop-slot="${pos}" tabindex="0">
            <span>${pos.toUpperCase()}</span>
            <span style="font-weight:500;font-size:0.65rem;">${hint}</span>
          </div>
        </div>`;
      }
      const card = getCardByIdx(cards, slot.idx);
      const isSelSlot = selectedSlotPos === pos;
      const spinCls = lastSpinEffect && lastSpinEffect.pos === pos
        ? (lastSpinEffect.dir >= 0 ? 'spin-cw' : 'spin-ccw')
        : '';
      const centerHtml = slot.locked
        ? `<span class="lock-pill">✓ Locked</span>`
        : `<div class="card-actions">
             <button type="button" class="mini-btn" data-rot="${pos}" data-delta="-1" title="Rotate 90° CCW">↺</button>
             <button type="button" class="mini-btn" data-rot="${pos}" data-delta="1" title="Rotate 90° CW (R)">↻</button>
             <button type="button" class="mini-btn danger" data-remove="${pos}" title="Remove to pool">✕</button>
           </div>
           ${!isComp && slot.by ? `<span class="by-tag">${escapeHtml(slot.by)}</span>` : ''}`;

      return `<div class="board-slot" data-slot="${pos}">
        ${renderCardFace(card ? card.words : ['?', '?', '?', '?'], getRotation(slot), {
          pos,
          locked: slot.locked,
          interactive: !slot.locked,
          slotSelected: isSelSlot,
          spinClass: spinCls,
          pulse: pulsedPositions.has(pos),
          attrs: `data-card-slot="${pos}" tabindex="0" ${slot.locked ? '' : 'draggable="true"'}`,
          centerHtml,
        })}
      </div>`;
    };

    const attemptText = isComp
      ? `Competitive Mode — Place all 4 cards privately (${g.submitted_count || 0}/${g.total_guessers || 0} submitted)`
      : (g.attempt === 1
        ? 'Attempt 1 of 2 — Solve all 4 cards & rotations for the full 6 pts!'
        : 'Attempt 2 of 2 — Locked cards are right! Fix the remaining slots (1 pt each).');

    let submitControlsHtml = '';
    if (useConsensus) {
      submitControlsHtml = `
        <button type="button" id="toggleReadyBtn" class="btn ${iAmReady ? 'btn-gold' : 'btn-green'}" ${allFilled ? '' : 'disabled'}>
          ${iAmReady ? `✓ Ready (${readyVoters.length}/${eligibleCount}) — Click to Unready` : `✓ Ready to Submit (${readyVoters.length}/${eligibleCount})`}
        </button>
        <button type="button" id="submitGuessBtn" class="btn btn-outline btn-sm" ${allFilled ? '' : 'disabled'}>
          Force Submit
        </button>
      `;
    } else {
      submitControlsHtml = `
        <button type="button" id="submitGuessBtn" class="btn btn-green" ${allFilled ? '' : 'disabled'}>
          ${isComp ? 'Submit Guess ✔' : (g.attempt === 1 ? 'Submit Attempt 1 ✔' : 'Submit Final Guess ✔')}
        </button>
      `;
    }

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <div class="attempt-banner ${!isComp && g.attempt === 2 ? 'attempt-2' : ''}">
          <span>${attemptText}</span>
          <span>${g.is_solo ? 'Solo Mode' : (isComp ? 'Private Board' : 'Shared Team Board')}</span>
        </div>

        ${attemptFeedback ? `<div class="msg-error" style="background:var(--clue-bg);border-color:var(--clue-border);color:var(--clue-ink);">${escapeHtml(attemptFeedback)}</div>` : ''}

        <p style="font-size:0.84rem;color:var(--muted);margin-bottom:8px;">
          Click a clue to spotlight its edge. Pre-rotate cards in the pool (<code>↻</code>) or use <code>1-6</code>, Arrows, <code>R</code>, <code>Ctrl+Z</code>.
        </p>

        <div class="card-pool" id="cardPool">
          ${cards.map((c, idxNum) => {
            const isPlaced = placedIds.has(c.idx);
            const isSel = !isPlaced && selectedCardIdx === c.idx;
            const rot = poolRotations[c.idx] || 0;
            return `<div class="pool-card ${isPlaced ? 'placed' : ''} ${isSel ? 'selected' : ''}"
                         data-pool-idx="${c.idx}"
                         tabindex="${isPlaced ? '-1' : '0'}"
                         title="Card ${idxNum + 1}"
                         ${isPlaced ? '' : 'draggable="true"'}>
              <div class="cw cw-n">${escapeHtml(cardWord(c, 'n', rot))}</div>
              <div class="cw cw-e">${escapeHtml(cardWord(c, 'e', rot))}</div>
              <div class="cw cw-s">${escapeHtml(cardWord(c, 's', rot))}</div>
              <div class="cw cw-w">${escapeHtml(cardWord(c, 'w', rot))}</div>
              <div class="card-center"><div class="card-hole"></div></div>
              ${isPlaced ? '' : `<button type="button" class="pool-rot-btn" data-pool-rot="${c.idx}" title="Rotate card 90° in pool">↻</button>`}
            </div>`;
          }).join('')}
        </div>

        <div class="clover-board" id="cloverBoard" ${focusedEdge ? `data-focus-edge="${focusedEdge}"` : ''}>
          ${leafHtml('n', 'North')}
          ${leafHtml('w', '◀ West')}
          <div class="clover-mat">${slotHtml('nw')}${slotHtml('ne')}${slotHtml('sw')}${slotHtml('se')}</div>
          ${leafHtml('e', 'East ▶')}
          ${leafHtml('s', 'South')}
        </div>

        <div style="display:flex;justify-content:center;gap:10px;flex-wrap:wrap;margin-top:14px;">
          <button type="button" id="undoBtn" class="btn btn-ghost btn-sm" ${undoStack.length ? '' : 'disabled'}>↶ Undo</button>
          <button type="button" id="clearBoardBtn" class="btn btn-ghost btn-sm" ${hasUnlocked ? '' : 'disabled'}>Clear Unlocked</button>
          ${submitControlsHtml}
        </div>
      </div>
    `;

    lastSpinEffect = null;
    pulsedPositions = new Set();
    wireGuesserEvents(g, isComp, useConsensus);
  }

  function wireGuesserEvents(g, isComp, useConsensus) {
    const board = isComp ? compDraftBoard : localDraftBoard;

    // Clue Spotlight click
    document.querySelectorAll('[data-focus-leaf]').forEach(el => {
      const edge = el.dataset.focusLeaf;
      el.addEventListener('click', () => {
        focusedEdge = focusedEdge === edge ? null : edge;
        const boardEl = document.getElementById('cloverBoard');
        document.querySelectorAll('[data-focus-leaf]').forEach(l => l.classList.toggle('focused', l.dataset.focusLeaf === focusedEdge));
        if (boardEl) {
          if (focusedEdge) boardEl.dataset.focusEdge = focusedEdge;
          else delete boardEl.dataset.focusEdge;
        }
      });
    });

    // Pool card rotate button
    document.querySelectorAll('[data-pool-rot]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        const idx = Number(btn.dataset.poolRot);
        poolRotations[idx] = ((poolRotations[idx] || 0) + 1) % 4;
        window.SoCloverAudio?.playRotate();
        renderGuesserView(g, isComp);
      });
    });

    // Pool card click & drag
    document.querySelectorAll('[data-pool-idx]').forEach(el => {
      const idx = Number(el.dataset.poolIdx);
      if (el.classList.contains('placed')) return;
      el.addEventListener('click', () => {
        selectedSlotPos = null;
        selectedCardIdx = selectedCardIdx === idx ? null : idx;
        renderGuesserView(g, isComp);
      });
      el.addEventListener('dragstart', e => {
        dragPayload = { type: 'pool', idx };
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', String(idx));
      });
      attachTouchDnD(el, { type: 'pool', idx }, g, isComp);
    });

    const poolEl = document.getElementById('cardPool');
    if (poolEl) {
      poolEl.addEventListener('dragover', e => {
        if (dragPayload && dragPayload.type === 'slot') e.preventDefault();
      });
      poolEl.addEventListener('drop', e => {
        e.preventDefault();
        if (dragPayload && dragPayload.type === 'slot') {
          const fromPos = dragPayload.pos;
          dragPayload = null;
          removeCard(fromPos, g, isComp);
        }
      });
    }

    document.querySelectorAll('[data-drop-slot]').forEach(el => {
      const pos = el.dataset.dropSlot;
      el.addEventListener('click', () => {
        focusedSlotPos = pos;
        if (selectedCardIdx !== null) {
          placeCard(pos, selectedCardIdx, g, isComp);
        } else if (selectedSlotPos && selectedSlotPos !== pos) {
          const from = selectedSlotPos;
          selectedSlotPos = null;
          swapCards(from, pos, g, isComp);
        }
      });
      el.addEventListener('dragover', e => {
        e.preventDefault();
        el.classList.add('drag-over');
      });
      el.addEventListener('dragleave', () => el.classList.remove('drag-over'));
      el.addEventListener('drop', e => {
        e.preventDefault();
        el.classList.remove('drag-over');
        handleDropOnSlot(pos, g, isComp);
      });
    });

    document.querySelectorAll('[data-card-slot]').forEach(el => {
      const pos = el.dataset.cardSlot;
      el.addEventListener('mouseenter', () => { hoveredPos = pos; });
      el.addEventListener('mouseleave', () => { if (hoveredPos === pos) hoveredPos = null; });
      el.addEventListener('click', e => {
        if (e.target.closest('button')) return;
        focusedSlotPos = pos;
        const slot = board[pos];
        if (!slot || slot.locked) return;
        if (selectedCardIdx !== null && selectedCardIdx !== slot.idx) {
          placeCard(pos, selectedCardIdx, g, isComp);
        } else if (selectedSlotPos && selectedSlotPos !== pos) {
          const from = selectedSlotPos;
          selectedSlotPos = null;
          swapCards(from, pos, g, isComp);
        } else {
          selectedSlotPos = selectedSlotPos === pos ? null : pos;
          renderGuesserView(g, isComp);
        }
      });
      if (el.getAttribute('draggable') === 'true') {
        el.addEventListener('dragstart', e => {
          dragPayload = { type: 'slot', pos };
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', pos);
        });
        el.addEventListener('dragover', e => {
          e.preventDefault();
          el.classList.add('drag-over');
        });
        el.addEventListener('dragleave', () => el.classList.remove('drag-over'));
        el.addEventListener('drop', e => {
          e.preventDefault();
          el.classList.remove('drag-over');
          handleDropOnSlot(pos, g, isComp);
        });
        attachTouchDnD(el, { type: 'slot', pos }, g, isComp);
      }
    });

    document.querySelectorAll('[data-rot]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        rotateCard(btn.dataset.rot, Number(btn.dataset.delta), g, isComp);
      });
    });
    document.querySelectorAll('[data-remove]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        removeCard(btn.dataset.remove, g, isComp);
      });
    });

    document.getElementById('undoBtn')?.addEventListener('click', () => undoMove(g, isComp));
    document.getElementById('clearBoardBtn')?.addEventListener('click', () => clearUnlocked(g, isComp));
    document.getElementById('toggleReadyBtn')?.addEventListener('click', () => toggleReady(g));
    document.getElementById('submitGuessBtn')?.addEventListener('click', () => {
      if (useConsensus && !confirm('Submit the team board right now without waiting for all Ready votes?')) return;
      submitGuess(g, isComp);
    });
  }

  function attachTouchDnD(el, payload, g, isComp) {
    el.addEventListener('pointerdown', e => {
      if (e.pointerType !== 'touch') return;
      if (e.target.closest('button')) return;
      touchDrag = {
        payload,
        startX: e.clientX,
        startY: e.clientY,
        active: false,
        ghost: null,
        sourceEl: el,
      };
    });

    el.addEventListener('pointermove', e => {
      if (!touchDrag || touchDrag.sourceEl !== el) return;
      const dx = e.clientX - touchDrag.startX;
      const dy = e.clientY - touchDrag.startY;
      if (!touchDrag.active && Math.hypot(dx, dy) > 10) {
        touchDrag.active = true;
        const ghost = el.cloneNode(true);
        ghost.classList.add('touch-ghost');
        document.body.appendChild(ghost);
        touchDrag.ghost = ghost;
      }
      if (touchDrag.active && touchDrag.ghost) {
        e.preventDefault();
        touchDrag.ghost.style.left = `${e.clientX}px`;
        touchDrag.ghost.style.top = `${e.clientY}px`;
      }
    });

    const cleanupTouch = e => {
      if (!touchDrag || touchDrag.sourceEl !== el) return;
      const wasActive = touchDrag.active;
      const tdPayload = touchDrag.payload;
      if (touchDrag.ghost) touchDrag.ghost.remove();
      touchDrag = null;
      if (!wasActive) return;

      const target = document.elementFromPoint(e.clientX, e.clientY);
      const slotEl = target?.closest('[data-slot]');
      if (slotEl) {
        const targetPos = slotEl.dataset.slot;
        const board = isComp ? compDraftBoard : localDraftBoard;
        if (!board[targetPos]?.locked) {
          if (tdPayload.type === 'pool') placeCard(targetPos, tdPayload.idx, g, isComp);
          else if (tdPayload.type === 'slot' && tdPayload.pos !== targetPos) swapCards(tdPayload.pos, targetPos, g, isComp);
        }
        return;
      }
      if (tdPayload.type === 'slot' && target?.closest('#cardPool')) {
        removeCard(tdPayload.pos, g, isComp);
      }
    };

    el.addEventListener('pointerup', cleanupTouch);
    el.addEventListener('pointercancel', cleanupTouch);
  }

  function handleDropOnSlot(targetPos, g, isComp) {
    if (!dragPayload) return;
    const payload = dragPayload;
    dragPayload = null;
    const board = isComp ? compDraftBoard : localDraftBoard;
    if (board[targetPos]?.locked) return;

    if (payload.type === 'pool') {
      placeCard(targetPos, payload.idx, g, isComp);
    } else if (payload.type === 'slot' && payload.pos !== targetPos) {
      swapCards(payload.pos, targetPos, g, isComp);
    }
  }

  function enqueueBoardOp(payload, g) {
    pendingOpsCount += 1;
    opQueue = opQueue.then(async () => {
      try {
        const res = await apiPost(`/api/${ROOM_CODE}/update-board/`, {
          ...payload,
          clover_index: g.clover_index,
        });
        if (res.success) {
          localDraftBoard = cloneBoard(res.draft_board);
          localBoardVersion = res.board_version;
          lastEtag = null;
        } else {
          poll(true);
        }
      } catch (err) {
        console.error('Board update error:', err);
        poll(true);
      } finally {
        pendingOpsCount = Math.max(0, pendingOpsCount - 1);
        if (lastState && lastState.phase === 'guessing' && !lastState.guessing?.is_spectator) {
          renderGuesserView(lastState.guessing, lastState.game_mode === 'competitive');
        }
      }
    });
  }

  function placeCard(pos, idx, g, isComp) {
    const board = isComp ? compDraftBoard : localDraftBoard;
    if (board[pos]?.locked) return;
    pushUndo(board);
    let rot = poolRotations[idx] || 0;
    for (const k of POSITIONS) {
      if (board[k] && board[k].idx === idx) {
        if (board[k].locked) { undoStack.pop(); return; }
        rot = getRotation(board[k]);
        board[k] = null;
      }
    }
    board[pos] = { idx, rotation: rot, locked: false, by: 'you' };
    selectedCardIdx = null;
    selectedSlotPos = null;
    focusedSlotPos = pos;
    window.SoCloverAudio?.playPlace();
    renderGuesserView(g, isComp);
    if (!isComp) enqueueBoardOp({ action: 'place', pos, idx, rotation: rot }, g);
  }

  function rotateCard(pos, delta, g, isComp) {
    const board = isComp ? compDraftBoard : localDraftBoard;
    const slot = board[pos];
    if (!slot || slot.locked) return;
    pushUndo(board);
    slot.rotation = ((getRotation(slot) + delta) % 4 + 4) % 4;
    slot.by = 'you';
    lastSpinEffect = { pos, dir: delta };
    window.SoCloverAudio?.playRotate();
    renderGuesserView(g, isComp);
    if (!isComp) enqueueBoardOp({ action: 'rotate', pos, delta }, g);
  }

  function removeCard(pos, g, isComp) {
    const board = isComp ? compDraftBoard : localDraftBoard;
    const slot = board[pos];
    if (!slot || slot.locked) return;
    pushUndo(board);
    board[pos] = null;
    if (selectedSlotPos === pos) selectedSlotPos = null;
    renderGuesserView(g, isComp);
    if (!isComp) enqueueBoardOp({ action: 'remove', pos }, g);
  }

  function swapCards(fromPos, toPos, g, isComp) {
    const board = isComp ? compDraftBoard : localDraftBoard;
    if (board[fromPos]?.locked || board[toPos]?.locked) return;
    pushUndo(board);
    const tmp = board[fromPos];
    board[fromPos] = board[toPos];
    board[toPos] = tmp;
    selectedSlotPos = null;
    focusedSlotPos = toPos;
    window.SoCloverAudio?.playPlace();
    renderGuesserView(g, isComp);
    if (!isComp) enqueueBoardOp({ action: 'swap', from_pos: fromPos, to_pos: toPos }, g);
  }

  function clearUnlocked(g, isComp) {
    const board = isComp ? compDraftBoard : localDraftBoard;
    pushUndo(board);
    for (const pos of POSITIONS) {
      if (board[pos] && !board[pos].locked) board[pos] = null;
    }
    selectedCardIdx = null;
    selectedSlotPos = null;
    renderGuesserView(g, isComp);
    if (!isComp) enqueueBoardOp({ action: 'clear' }, g);
  }

  function undoMove(g, isComp) {
    if (!undoStack.length) return;
    const prev = undoStack.pop();
    const board = isComp ? compDraftBoard : localDraftBoard;
    for (const pos of POSITIONS) {
      if (board[pos]?.locked) continue;
      board[pos] = prev[pos] ? { ...prev[pos], locked: false } : null;
    }
    selectedSlotPos = null;
    renderGuesserView(g, isComp);
    if (!isComp) enqueueBoardOp({ action: 'restore', board: cloneBoard(board) }, g);
  }

  async function toggleReady(g) {
    const btn = document.getElementById('toggleReadyBtn');
    if (btn) btn.disabled = true;
    await opQueue;
    const res = await apiPost(`/api/${ROOM_CODE}/toggle-ready/`, {
      clover_index: g.clover_index,
    });
    if (res.success && res.auto_submitted) {
      if (res.score === 6) window.SoCloverAudio?.playSuccess();
      else window.SoCloverAudio?.playPartial();
      if (!res.resolved) {
        const lockedCount = (res.correct_positions || []).length;
        attemptFeedback = `Attempt 1: ${lockedCount}/4 cards locked in! Wrong cards returned to the pool.`;
        undoStack = [];
      } else {
        attemptFeedback = '';
      }
      poll(true);
    } else if (res.success) {
      poll(true);
    } else {
      alert(res.error || 'Could not toggle ready.');
      poll(true);
    }
  }

  async function submitGuess(g, isComp) {
    const btn = document.getElementById('submitGuessBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Checking…'; }

    if (!isComp) await opQueue;

    const board = isComp ? compDraftBoard : localDraftBoard;
    const arrangement = {};
    for (const pos of POSITIONS) {
      const s = board[pos];
      if (!s) {
        if (btn) {
          btn.disabled = false;
          btn.textContent = isComp ? 'Submit Guess ✔' : (g.attempt === 1 ? 'Submit Attempt 1 ✔' : 'Submit Final Guess ✔');
        }
        return;
      }
      arrangement[pos] = { idx: s.idx, rotation: getRotation(s) };
    }

    const res = await apiPost(`/api/${ROOM_CODE}/submit-guess/`, {
      clover_index: g.clover_index,
      arrangement,
    });

    if (res.success) {
      if (res.competitive) {
        if (res.score === 4) window.SoCloverAudio?.playSuccess();
        else window.SoCloverAudio?.playPartial();
        poll(true);
        return;
      }
      localDraftBoard = cloneBoard(res.draft_board);
      localBoardVersion = res.board_version;
      localAttempt = res.next_attempt;
      selectedCardIdx = null;
      selectedSlotPos = null;
      undoStack = [];
      if (!res.resolved) {
        const lockedCount = (res.correct_positions || []).length;
        attemptFeedback = `Attempt 1: ${lockedCount}/4 cards locked in! Wrong cards returned to the pool.`;
        window.SoCloverAudio?.playPartial();
      } else {
        attemptFeedback = '';
        if (res.score === 6) window.SoCloverAudio?.playSuccess();
        else window.SoCloverAudio?.playPartial();
      }
      poll(true);
    } else {
      alert(res.error || 'Could not submit guess.');
      poll(true);
    }
  }

  // Full keyboard navigation
  document.addEventListener('keydown', e => {
    if (!lastState || lastState.phase !== 'guessing') return;
    const g = lastState.guessing;
    if (!g || g.is_spectator) return;
    const isComp = lastState.game_mode === 'competitive';
    if (isComp && g.my_guess?.submitted) return;
    if (['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return;

    const board = isComp ? compDraftBoard : localDraftBoard;
    const cards = g.cards || [];

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      undoMove(g, isComp);
      return;
    }
    if (e.key === 'Escape') {
      selectedCardIdx = null;
      selectedSlotPos = null;
      focusedEdge = null;
      renderGuesserView(g, isComp);
      return;
    }
    if (e.key >= '1' && e.key <= '6') {
      const card = cards[Number(e.key) - 1];
      const placedIds = new Set(POSITIONS.map(p => board[p]?.idx).filter(x => x !== undefined));
      if (card && !placedIds.has(card.idx)) {
        selectedSlotPos = null;
        selectedCardIdx = selectedCardIdx === card.idx ? null : card.idx;
        renderGuesserView(g, isComp);
      }
      return;
    }
    if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.key)) {
      const map = {
        nw: { ArrowRight: 'ne', ArrowDown: 'sw' },
        ne: { ArrowLeft: 'nw', ArrowDown: 'se' },
        sw: { ArrowRight: 'se', ArrowUp: 'nw' },
        se: { ArrowLeft: 'sw', ArrowUp: 'ne' },
      };
      const nextPos = map[focusedSlotPos]?.[e.key];
      if (nextPos) {
        e.preventDefault();
        focusedSlotPos = nextPos;
        document.querySelector(`[data-slot="${nextPos}"] [tabindex]`)?.focus();
      }
      return;
    }
    if (e.key === 'r' || e.key === 'R') {
      if (selectedCardIdx !== null) {
        const delta = e.shiftKey ? 3 : 1;
        poolRotations[selectedCardIdx] = ((poolRotations[selectedCardIdx] || 0) + delta) % 4;
        window.SoCloverAudio?.playRotate();
        renderGuesserView(g, isComp);
        return;
      }
      const targetPos = (selectedSlotPos && board[selectedSlotPos] && !board[selectedSlotPos].locked ? selectedSlotPos : null)
        || (hoveredPos && board[hoveredPos] && !board[hoveredPos].locked ? hoveredPos : null)
        || (board[focusedSlotPos] && !board[focusedSlotPos].locked ? focusedSlotPos : null)
        || POSITIONS.find(p => board[p] && !board[p].locked);
      if (targetPos) {
        rotateCard(targetPos, e.shiftKey ? -1 : 1, g, isComp);
      }
      return;
    }
    if (e.key === 'Delete' || e.key === 'Backspace') {
      const target = selectedSlotPos || hoveredPos || focusedSlotPos;
      if (target && board[target] && !board[target].locked) {
        e.preventDefault();
        removeCard(target, g, isComp);
      }
    }
  });

  // ─────────── Scoring Phase ───────────────────────────────────────────────
  function renderScoring(state) {
    const g = state.guessing;
    const sc = state.scoring;
    if (!g || !sc) return;

    const isComp = state.game_mode === 'competitive';
    document.getElementById('phaseLabel').textContent = `📊 Results — ${g.owner_name}'s Clover`;
    document.getElementById('sidebarExtra').innerHTML = `
      <div class="sidebar-section">
        <h4>Clover Progress</h4>
        <div style="font-weight:800;color:var(--clover-dark);">${g.clover_index + 1} of ${g.total_clovers} complete</div>
      </div>
    `;

    const viewKey = `scoring:${state.game_mode}:${state.round_number}:${g.owner_id}:${g.clover_index}:${sc.clover_score}:${isHost}`;
    if (renderedViewKey === viewKey) return;
    renderedViewKey = viewKey;

    const cards = g.cards || [];
    const clues = g.clues || {};
    const finalBoard = sc.final_board || {};
    const correctArr = sc.correct_arrangement || {};
    const correctEdges = sc.correct_edges || {};
    const correctSet = new Set(sc.correct_positions || []);

    const solLeaf = (edge, label) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-edge-label">${label}</div>
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(correctEdges[edge]?.[0] || '?')} · ${escapeHtml(correctEdges[edge]?.[1] || '?')}</div>
      </div>`;

    const solSlot = pos => {
      const c = correctArr[pos];
      return `<div class="board-slot" data-slot="${pos}">${renderCardFace(c ? c.words : ['?', '?', '?', '?'], getRotation(c), { pos, locked: true })}</div>`;
    };

    if (isComp) {
      const compRows = (sc.competitive_guesses || []).map(cg => `
        <div class="clover-summary-row" style="margin-bottom:8px;">
          <div class="clover-summary-head">
            <strong>${escapeHtml(cg.guesser_name)}${cg.guesser_id === MY_ID ? ' (you)' : ''}</strong>
            <strong style="color:var(--clover-dark);font-size:1.1rem;">${cg.score} / 4</strong>
          </div>
        </div>
      `).join('');

      document.getElementById('mainArea').innerHTML = `
        <div class="section-box">
          <h3>${escapeHtml(g.owner_name)}'s Clover Results</h3>
          <div class="compare-grid">
            <div class="compare-col">
              <h4>Correct Solution</h4>
              <div class="clover-board compact">
                ${solLeaf('n', 'North')}${solLeaf('w', '◀ West')}
                <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
                ${solLeaf('e', 'East ▶')}${solLeaf('s', 'South')}
              </div>
            </div>
            <div class="compare-col">
              <h4>Player Scores</h4>
              ${compRows || '<p class="msg-waiting">No guesses submitted.</p>'}
            </div>
          </div>
          ${isHost ? `
            <div style="text-align:center;margin-top:16px;">
              <button type="button" id="nextCloverBtn" class="btn btn-gold">
                ${g.clover_index + 1 < g.total_clovers ? 'Next Clover →' : '🏆 Show Final Standings'}
              </button>
            </div>
          ` : `<div class="msg-waiting">Waiting for host to continue…</div>`}
        </div>
      `;
      document.getElementById('nextCloverBtn')?.addEventListener('click', nextClover);
      return;
    }

    const celKey = `${state.round_number}:${g.owner_id}:${g.clover_index}`;
    if (sc.clover_score === 6 && confettiShownKey !== celKey) {
      confettiShownKey = celKey;
      launchConfetti();
      window.SoCloverAudio?.playSuccess();
    }

    let headline = `Scored ${sc.clover_score} / 6`;
    let bannerCls = 'msg-success';
    if (sc.clover_score === 6) headline = '6 / 6 — Perfect 1st Try! 🍀✨';
    else if (sc.clover_score === 4 && sc.attempts_used === 2) headline = '4 / 6 — Solved on 2nd Try! 🌟';
    else if (sc.clover_score === 0) {
      headline = '0 / 6 — Tough Clover!';
      bannerCls = 'msg-error';
    }

    const teamEdges = {
      n: derivedEdge(cards, finalBoard, 'nw', 'n', 'ne', 'n'),
      e: derivedEdge(cards, finalBoard, 'ne', 'e', 'se', 'e'),
      s: derivedEdge(cards, finalBoard, 'sw', 's', 'se', 's'),
      w: derivedEdge(cards, finalBoard, 'nw', 'w', 'sw', 'w'),
    };
    const teamLeaf = (edge, label) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-edge-label">${label}</div>
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(teamEdges[edge][0])} · ${escapeHtml(teamEdges[edge][1])}</div>
      </div>`;
    const teamSlot = pos => {
      const slot = finalBoard[pos];
      if (!slot) return `<div class="board-slot" data-slot="${pos}"><div class="drop-slot">Empty</div></div>`;
      const card = getCardByIdx(cards, slot.idx);
      const isOk = correctSet.has(pos);
      return `<div class="board-slot" data-slot="${pos}">
        ${renderCardFace(card ? card.words : ['?', '?', '?', '?'], getRotation(slot), {
          pos,
          locked: isOk,
          wrong: !isOk,
          centerHtml: isOk ? `<span class="lock-pill">✓</span>` : `<span class="wrong-pill">✗</span>`,
        })}
      </div>`;
    };

    const history = sc.attempt_history || [];
    const attemptSummary = history.map(h =>
      `<div style="font-size:0.86rem;color:var(--muted);margin-top:4px;">
        Attempt ${h.attempt} (submitted by <strong>${escapeHtml(h.submitted_by)}</strong>): ${(h.correct_positions || []).length}/4 exact
      </div>`
    ).join('');

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <h3>${escapeHtml(g.owner_name)}'s Clover Results</h3>
        <div class="${bannerCls}" style="text-align:center;font-size:1.15rem;">${headline}</div>
        ${attemptSummary}

        <div class="compare-grid">
          <div class="compare-col">
            <h4>Team's Final Placement</h4>
            <div class="clover-board compact">
              ${teamLeaf('n', 'North')}${teamLeaf('w', '◀ West')}
              <div class="clover-mat">${teamSlot('nw')}${teamSlot('ne')}${teamSlot('sw')}${teamSlot('se')}</div>
              ${teamLeaf('e', 'East ▶')}${teamLeaf('s', 'South')}
            </div>
          </div>

          <div class="compare-col">
            <h4>Correct Solution</h4>
            <div class="clover-board compact">
              ${solLeaf('n', 'North')}${solLeaf('w', '◀ West')}
              <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
              ${solLeaf('e', 'East ▶')}${solLeaf('s', 'South')}
            </div>
          </div>
        </div>

        ${isHost ? `
          <div style="text-align:center;margin-top:16px;">
            <button type="button" id="nextCloverBtn" class="btn btn-gold">
              ${g.clover_index + 1 < g.total_clovers ? 'Next Clover →' : '🏆 Show Final Team Score'}
            </button>
          </div>
        ` : `<div class="msg-waiting">Waiting for host to continue…</div>`}
      </div>
    `;

    document.getElementById('nextCloverBtn')?.addEventListener('click', nextClover);
  }

  async function nextClover() {
    const btn = document.getElementById('nextCloverBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Advancing…'; }
    const d = await apiPost(`/api/${ROOM_CODE}/next-clover/`, {});
    if (d.success) {
      renderedViewKey = '';
      poll(true);
    } else {
      alert(d.error || 'Could not advance.');
      if (btn) btn.disabled = false;
    }
  }

  // ─────────── Finished Phase & Session Stats ──────────────────────────────
  function buildShareSummary(state) {
    const f = state.finished;
    if (state.game_mode === 'competitive') {
      const lines = [
        `🍀 So Clover Competitive — Room ${state.room_code} (Round ${state.round_number || 1})`,
        ...(f.leaderboard || []).map((p, i) => `#${i + 1} ${p.name}: ${p.score} pts`),
        `Play at ${window.location.origin}/`,
      ];
      return lines.join('\n');
    }
    const rank = f.rank || { emoji: '🍀', title: 'Team Complete', percent: 0 };
    const lines = [
      `🍀 So Clover Co-op — Room ${state.room_code} (Round ${state.round_number || 1})`,
      `${rank.emoji} ${rank.title}: ${f.team_score}/${f.max_team_score} (${rank.percent}%)`,
      ...(f.clovers || []).map(c => {
        const badge = c.perfect_first_try ? '🍀 6/6' : (c.score === 4 ? '🌟 4/6' : `🌿 ${c.score}/6`);
        return `• ${c.owner_name}: ${badge}`;
      }),
      `Play at ${window.location.origin}/`,
    ];
    return lines.join('\n');
  }

  function renderFinished(state) {
    const f = state.finished;
    if (!f) return;
    const isComp = state.game_mode === 'competitive';
    document.getElementById('phaseLabel').textContent = isComp ? '🏆 Final Standings' : '🏆 Final Team Score';
    document.getElementById('sidebarExtra').innerHTML = '';

    const viewKey = `finished:${state.game_mode}:${state.round_number}:${f.team_score}:${isHost}`;
    if (renderedViewKey === viewKey) return;
    renderedViewKey = viewKey;

    const rank = f.rank || { emoji: '🍀', title: 'Team Complete', description: '', percent: 0 };

    const cloverRows = (f.clovers || []).map(c => {
      const clues = c.clues || {};
      const arr = c.correct_arrangement || {};
      const edges = c.correct_edges || {};
      const solLeaf = (edge, label) => `
        <div class="clue-leaf clue-${edge}">
          <div class="clue-edge-label">${label}</div>
          <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
          <div class="clue-words-pair">${escapeHtml(edges[edge]?.[0] || '?')} · ${escapeHtml(edges[edge]?.[1] || '?')}</div>
        </div>`;
      const solSlot = pos => {
        const entry = arr[pos];
        return `<div class="board-slot" data-slot="${pos}">${renderCardFace(entry ? entry.words : ['?', '?', '?', '?'], getRotation(entry), { pos, locked: true })}</div>`;
      };

      return `
        <div class="clover-summary-row">
          <div class="clover-summary-head">
            <div>
              <strong>${escapeHtml(c.owner_name)}</strong>
              <span style="font-size:0.82rem;color:var(--muted);margin-left:6px;">
                ${['n', 'e', 's', 'w'].map(k => escapeHtml(clues[k] || '?')).join(' · ')}
              </span>
            </div>
            ${isComp ? '' : `
              <div style="display:flex;align-items:center;gap:8px;">
                <span class="badge ${c.perfect_first_try ? 'you' : ''}">${c.perfect_first_try ? '1st Try ★' : `${c.attempts_used || 1} Tries`}</span>
                <strong style="color:var(--clover-dark);font-size:1.1rem;">${c.score} / 6</strong>
              </div>
            `}
          </div>
          <details style="margin-top:8px;">
            <summary style="cursor:pointer;font-size:0.8rem;color:var(--clover-dark);font-weight:700;">View solution board</summary>
            <div class="clover-board compact" style="margin-top:10px;">
              ${solLeaf('n', 'North')}${solLeaf('w', '◀ West')}
              <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
              ${solLeaf('e', 'East ▶')}${solLeaf('s', 'South')}
            </div>
          </details>
        </div>
      `;
    }).join('');

    const stats = state.session_stats;
    const sessionHtml = stats && stats.rounds_played >= 2 ? `
      <div style="margin:14px 0;">
        <h4 style="font-size:0.82rem;text-transform:uppercase;color:var(--muted);margin-bottom:6px;">Session Highlights</h4>
        <div class="session-bar">
          <div class="session-stat"><strong>${stats.rounds_played}</strong><span>Rounds</span></div>
          <div class="session-stat"><strong>${stats.best_percent}%</strong><span>Best %</span></div>
          <div class="session-stat"><strong>${stats.best_score}</strong><span>High Score</span></div>
          <div class="session-stat"><strong>${stats.total_perfect_clovers}</strong><span>Perfect 6/6s</span></div>
        </div>
      </div>
    ` : '';

    const heroHtml = isComp
      ? `<div class="rank-hero">
           <div class="rank-emoji">🏆</div>
           <div class="rank-title">Final Leaderboard</div>
           <div style="margin-top:12px;text-align:left;max-width:340px;margin-left:auto;margin-right:auto;">
             ${(f.leaderboard || []).map((p, i) => `
               <div class="clover-summary-row" style="margin-bottom:6px;padding:8px 12px;">
                 <div class="clover-summary-head">
                   <span><strong>#${i + 1}</strong> ${escapeHtml(p.name)}${p.id === MY_ID ? ' (you)' : ''}</span>
                   <strong style="color:var(--clover-dark);">${p.score} pts</strong>
                 </div>
               </div>
             `).join('')}
           </div>
         </div>`
      : `<div class="rank-hero">
           <div class="rank-emoji">${escapeHtml(rank.emoji)}</div>
           <div class="rank-title">${escapeHtml(rank.title)}</div>
           <div class="rank-score">${f.team_score} / ${f.max_team_score} pts (${rank.percent}%)</div>
           <div class="progress-track"><div class="progress-fill" style="width:${Math.min(100, Math.max(0, rank.percent))}%"></div></div>
           <p style="color:var(--muted);font-size:0.92rem;">${escapeHtml(rank.description)}</p>
         </div>`;

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        ${heroHtml}
        ${sessionHtml}

        <h3 style="margin-bottom:10px;">Clover Breakdown</h3>
        ${cloverRows}

        <div style="display:flex;justify-content:center;gap:12px;flex-wrap:wrap;margin-top:20px;">
          <button type="button" id="copyResultsBtn" class="btn btn-outline">📋 Copy Results</button>
          ${isHost ? `<button type="button" id="playAgainBtn" class="btn btn-gold">🔄 Play Again (Same Room)</button>` : `<span class="msg-waiting" style="padding:8px;">Waiting for host to start another round…</span>`}
          <a href="/" class="btn btn-ghost">🏠 New Room</a>
        </div>
      </div>
    `;

    document.getElementById('copyResultsBtn')?.addEventListener('click', e => {
      copyToClipboard(buildShareSummary(state), e.currentTarget, '📋 Copy Results');
    });
    document.getElementById('playAgainBtn')?.addEventListener('click', playAgain);
  }

  async function playAgain() {
    const btn = document.getElementById('playAgainBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Resetting…'; }
    const d = await apiPost(`/api/${ROOM_CODE}/play-again/`, {});
    if (d.success) {
      navigating = true;
      if (pollTimer) clearInterval(pollTimer);
      window.location.href = `/room/${ROOM_CODE}/lobby/`;
    } else {
      alert(d.error || 'Could not start a new round.');
      if (btn) { btn.disabled = false; btn.textContent = '🔄 Play Again (Same Room)'; }
    }
  }

  async function transferHost(id, name) {
    if (!confirm(`Transfer host crown to ${name}?`)) return;
    const d = await apiPost(`/api/${ROOM_CODE}/transfer-host/${id}/`, {});
    if (d.success) poll(true);
    else alert(d.error || 'Could not transfer host.');
  }

  async function kickPlayer(id, name) {
    if (!confirm(`Kick ${name} from the room?`)) return;
    const d = await apiPost(`/api/${ROOM_CODE}/kick/${id}/`, {});
    if (d.success) poll(true);
    else alert(d.error || 'Could not kick player.');
  }

  poll(true);
  schedulePolling(2000);
})();
