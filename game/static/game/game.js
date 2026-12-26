(() => {
  'use strict';

  const root = document.getElementById('gameRoot');
  if (!root) return;

  const ROOM_CODE = root.dataset.roomCode;
  const MY_ID = Number(root.dataset.myId);
  let isHost = root.dataset.isHost === 'true';

  const POSITIONS = ['nw', 'ne', 'sw', 'se'];
  const DIR_INDEX = { n: 0, e: 1, s: 2, w: 3 };
  const ACTIVE_DIRS_BY_POS = {
    nw: new Set(['n', 'w']),
    ne: new Set(['n', 'e']),
    sw: new Set(['s', 'w']),
    se: new Set(['s', 'e']),
  };

  let lastState = null;
  let inFlightPoll = false;
  let pollTimer = null;
  let pollIntervalMs = 2000;

  let renderedViewKey = '';
  let currentCloverKey = '';
  let localDraftBoard = { nw: null, ne: null, sw: null, se: null };
  let localBoardVersion = -1;
  let localAttempt = 1;
  let selectedCardIdx = null;
  let hoveredPos = null;
  let peekSolution = false;
  let attemptFeedback = '';
  let pendingOpsCount = 0;
  let opQueue = Promise.resolve();
  let dragPayload = null;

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

  function renderCardFace(words, rotation, opts = {}) {
    const pos = opts.pos || null;
    const activeSet = pos ? ACTIVE_DIRS_BY_POS[pos] : null;
    const rot = rotation || 0;
    const wordHtml = ['n', 'e', 's', 'w'].map(dir => {
      const w = cardWord({ words }, dir, rot);
      const activeCls = activeSet && activeSet.has(dir) ? 'cw-active' : '';
      return `<div class="cw cw-${dir} ${activeCls}" title="${escapeHtml(w)}">${escapeHtml(w)}</div>`;
    }).join('');

    const statusCls = opts.locked ? 'is-locked' : (opts.wrong ? 'is-wrong' : '');
    const interCls = opts.interactive ? 'interactive' : '';
    const extraCls = opts.extraClass || '';
    const attrs = opts.attrs || '';

    let centerInner = '<div class="card-hole"></div>';
    if (opts.centerHtml) {
      centerInner = opts.centerHtml;
    }

    return `<div class="clover-card ${statusCls} ${interCls} ${extraCls}" ${attrs}>
      ${wordHtml}
      <div class="card-center">${centerInner}</div>
    </div>`;
  }

  // ─────────── Polling ─────────────────────────────────────────────────────
  async function poll() {
    if (inFlightPoll) return;
    inFlightPoll = true;
    try {
      const resp = await fetch(`/api/${ROOM_CODE}/state/`);
      if (resp.status === 403 || resp.status === 404) {
        window.location.href = '/';
        return;
      }
      const ct = resp.headers.get('content-type') || '';
      if (!ct.includes('json')) return;
      const state = await resp.json();
      if (state.phase === 'lobby') {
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
    pollTimer = setInterval(poll, pollIntervalMs);
  }

  // ─────────── Main Render ─────────────────────────────────────────────────
  function render(state) {
    isHost = Boolean(state.is_host);
    const me = (state.players || []).find(p => p.id === MY_ID);
    document.getElementById('topRoomLabel').textContent = `Room ${state.room_code} · Round ${state.round_number || 1}`;
    document.getElementById('playerNameLabel').textContent = me ? `${me.name}${isHost ? ' (Host)' : ''}` : '';
    document.getElementById('teamScoreVal').textContent = `${state.team_score ?? 0} / ${state.max_team_score ?? 0}`;
    const decoyText = state.decoy_count === 0 ? '0 decoys' : (state.decoy_count === 1 ? '1 decoy' : `${state.decoy_count} decoys`);
    document.getElementById('roundMeta').textContent = `Round ${state.round_number || 1} · ${decoyText}`;

    renderPlayerList(state);

    if (state.error) {
      document.getElementById('mainArea').innerHTML = `<div class="section-box"><h3>Error</h3><p>${escapeHtml(state.error)}</p></div>`;
      return;
    }

    schedulePolling(state.phase === 'guessing' ? 1500 : 2000);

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
    document.getElementById('playerList').innerHTML = (state.players || []).map(p => {
      let dotCls = '';
      if (state.phase === 'writing') {
        dotCls = p.clues_submitted ? 'done' : '';
      } else if (state.phase === 'guessing' || state.phase === 'scoring') {
        if (p.id === activeOwnerId) dotCls = 'active';
        else if (p.clover_resolved) dotCls = 'done';
      } else if (state.phase === 'finished') {
        dotCls = 'done';
      }

      const isMe = p.id === MY_ID;
      const canKick = isHost && !isMe;
      const scoreBadge = p.clover_resolved ? `<span style="margin-left:4px;font-size:0.75rem;color:var(--clover);font-weight:800;">${p.clover_score}/6</span>` : '';
      return `<div class="player-row">
        <span class="sp-dot ${dotCls}"></span>
        <span style="font-weight:${isMe ? '700' : '500'};">
          ${escapeHtml(p.name)}${isMe ? ' (you)' : ''}${p.is_host ? ' 👑' : ''}${p.is_visitor ? ' 👁' : ''}${p.id === activeOwnerId ? ' 🍀' : ''}
        </span>
        ${scoreBadge}
        ${canKick ? `<button type="button" class="kick-btn" data-kick-id="${p.id}" data-kick-name="${escapeHtml(p.name)}" title="Kick player">✕</button>` : ''}
      </div>`;
    }).join('');

    document.querySelectorAll('#playerList [data-kick-id]').forEach(btn => {
      btn.addEventListener('click', () => kickPlayer(Number(btn.dataset.kickId), btn.dataset.kickName));
    });
  }

  // ─────────── Writing Phase ───────────────────────────────────────────────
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
    if (renderedViewKey === viewKey) {
      return; // Preserve user's clue inputs while polling!
    }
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
    const clues = w.clues || {};
    const sub = Boolean(w.submitted);

    const forbidden = new Set();
    for (const pos of POSITIONS) {
      for (const word of (arr[pos]?.words || [])) {
        forbidden.add(String(word).toUpperCase());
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

    const cardHtml = (pos) => {
      const c = arr[pos];
      return `<div class="board-slot">${renderCardFace(c.words, getRotation(c), { pos })}</div>`;
    };

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <h3>Write Your 4 Clues 🍀</h3>
        <p style="color:var(--muted);font-size:0.9rem;margin-bottom:12px;">
          Write <strong>one single-word clue</strong> for each edge linking the two highlighted words. You cannot use any word printed on your 4 cards.
        </p>

        <div class="clover-board">
          ${clueLeafHtml('n', 'North')}
          ${clueLeafHtml('w', 'West')}
          <div class="clover-mat">
            ${cardHtml('nw')}
            ${cardHtml('ne')}
            ${cardHtml('sw')}
            ${cardHtml('se')}
          </div>
          ${clueLeafHtml('e', 'East')}
          ${clueLeafHtml('s', 'South')}
        </div>

        ${!sub ? `
          <div style="text-align:center;margin-top:16px;">
            <button type="button" id="submitCluesBtn" class="btn btn-green">Submit Clues ✔</button>
          </div>
        ` : `
          <div class="msg-success" style="text-align:center;">
            ✅ Clues submitted! Waiting for the remaining players…
          </div>
        `}
      </div>
    `;

    if (!sub) {
      const validateClues = () => {
        let allFilled = true;
        let hasError = false;
        for (const k of ['n', 'e', 's', 'w']) {
          const inp = document.getElementById(`clue_${k}`);
          const leaf = document.getElementById(`leaf_${k}`);
          const warn = document.getElementById(`warn_${k}`);
          const val = (inp.value || '').trim();
          let msg = '';
          if (!val) {
            allFilled = false;
          } else if (/\s/.test(val)) {
            msg = 'One word only (no spaces)';
          } else if (forbidden.has(val.toUpperCase())) {
            msg = 'Cannot use a card word';
          }
          leaf.classList.toggle('has-error', Boolean(msg));
          warn.textContent = msg;
          if (msg) hasError = true;
        }
        const btn = document.getElementById('submitCluesBtn');
        if (btn) btn.disabled = !allFilled || hasError;
      };

      for (const k of ['n', 'e', 's', 'w']) {
        document.getElementById(`clue_${k}`).addEventListener('input', validateClues);
      }
      document.getElementById('submitCluesBtn').addEventListener('click', submitClues);
      validateClues();
    }
  }

  async function submitClues() {
    const getVal = id => (document.getElementById(id)?.value || '').trim();
    const clues = { n: getVal('clue_n'), e: getVal('clue_e'), s: getVal('clue_s'), w: getVal('clue_w') };
    const btn = document.getElementById('submitCluesBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Submitting…'; }

    const d = await apiPost(`/api/${ROOM_CODE}/submit-clues/`, clues);
    if (d.success) {
      renderedViewKey = '';
      poll();
    } else {
      alert(d.error || 'Could not submit clues.');
      if (btn) { btn.disabled = false; btn.textContent = 'Submit Clues ✔'; }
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

    document.getElementById('phaseLabel').textContent =
      `🔍 Solving ${g.owner_name}'s Clover (${g.clover_index + 1}/${g.total_clovers})`;

    document.getElementById('sidebarExtra').innerHTML = `
      <div class="sidebar-section">
        <h4>Current Turn</h4>
        <div style="font-weight:800;color:var(--clover-dark);">${escapeHtml(g.owner_name)}'s Clover</div>
        <div style="font-size:0.84rem;color:var(--muted);margin-top:4px;">
          Clover ${g.clover_index + 1} of ${g.total_clovers} · Attempt ${g.attempt} of 2
        </div>
      </div>
    `;

    const cloverKey = `${state.round_number}:${g.owner_id}:${g.clover_index}`;
    const turnChanged = currentCloverKey !== cloverKey;
    if (turnChanged) {
      currentCloverKey = cloverKey;
      selectedCardIdx = null;
      hoveredPos = null;
      peekSolution = false;
      attemptFeedback = '';
      localBoardVersion = -1;
      localAttempt = g.attempt;
      localDraftBoard = cloneBoard(g.draft_board);
    }

    const viewKey = `guessing:${cloverKey}:${g.is_spectator}`;
    const modeChanged = renderedViewKey !== viewKey;
    renderedViewKey = viewKey;

    if (pendingOpsCount === 0) {
      if (g.attempt === 2 && localAttempt === 1) {
        const hist = g.attempt_history || [];
        const first = hist[0];
        const lockedCount = first ? (first.correct_positions || []).length : 0;
        attemptFeedback = `Attempt 1 checked: ${lockedCount}/4 cards locked in! Wrong cards returned to the pool for Attempt 2.`;
      }
      if (turnChanged || modeChanged || g.board_version !== localBoardVersion || g.attempt !== localAttempt) {
        localDraftBoard = cloneBoard(g.draft_board);
        localBoardVersion = g.board_version;
        localAttempt = g.attempt;
      }
    }

    if (g.is_spectator) {
      renderSpectatorView(g);
    } else {
      renderGuesserView(g);
    }
  }

  function renderSpectatorView(g) {
    const cards = g.cards || [];
    const clues = g.clues || {};
    const board = localDraftBoard;
    const placedIds = new Set(POSITIONS.map(p => board[p]?.idx).filter(x => x !== undefined));

    const edgeWords = {
      n: derivedEdge(cards, board, 'nw', 'n', 'ne', 'n'),
      e: derivedEdge(cards, board, 'ne', 'e', 'se', 'e'),
      s: derivedEdge(cards, board, 'sw', 's', 'se', 's'),
      w: derivedEdge(cards, board, 'nw', 'w', 'sw', 'w'),
    };

    const leafHtml = (edge) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(edgeWords[edge][0])} · ${escapeHtml(edgeWords[edge][1])}</div>
      </div>`;

    const slotHtml = (pos) => {
      const slot = board[pos];
      if (!slot) {
        return `<div class="board-slot"><div class="drop-slot" style="cursor:default;">Empty</div></div>`;
      }
      const card = getCardByIdx(cards, slot.idx);
      const centerHtml = slot.locked
        ? `<span class="lock-pill">✓ Locked</span>`
        : `${slot.by ? `<span class="by-tag">${escapeHtml(slot.by)}</span>` : '<div class="card-hole"></div>'}`;
      return `<div class="board-slot">${renderCardFace(card ? card.words : ['?', '?', '?', '?'], getRotation(slot), {
        pos,
        locked: slot.locked,
        centerHtml,
      })}</div>`;
    };

    let solutionHtml = '';
    if (peekSolution && g.owner_solution) {
      const sol = g.owner_solution;
      const solEdges = sol.edges || {};
      const solArr = sol.arrangement || {};
      const solLeaf = (edge) => `
        <div class="clue-leaf clue-${edge}">
          <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
          <div class="clue-words-pair">${escapeHtml(solEdges[edge]?.[0] || '?')} · ${escapeHtml(solEdges[edge]?.[1] || '?')}</div>
        </div>`;
      const solSlot = (pos) => {
        const c = solArr[pos];
        return `<div class="board-slot">${renderCardFace(c ? c.words : ['?', '?', '?', '?'], getRotation(c), { pos, locked: true })}</div>`;
      };
      solutionHtml = `
        <div style="margin-top:14px;">
          <div class="clover-board compact">
            ${solLeaf('n')}
            ${solLeaf('w')}
            <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
            ${solLeaf('e')}
            ${solLeaf('s')}
          </div>
        </div>`;
    }

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <div class="spectator-banner">
          🤫 <strong>It's your clover!</strong> Stay silent while your teammates solve it live. (Attempt ${g.attempt} of 2)
        </div>

        <div class="clover-board">
          ${leafHtml('n')}
          ${leafHtml('w')}
          <div class="clover-mat">${slotHtml('nw')}${slotHtml('ne')}${slotHtml('sw')}${slotHtml('se')}</div>
          ${leafHtml('e')}
          ${leafHtml('s')}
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

    document.getElementById('togglePeekBtn').addEventListener('click', () => {
      peekSolution = !peekSolution;
      renderSpectatorView(g);
    });
  }

  function renderGuesserView(g) {
    const cards = g.cards || [];
    const clues = g.clues || {};
    const board = localDraftBoard;
    const placedIds = new Set(POSITIONS.map(p => board[p]?.idx).filter(x => x !== undefined));
    const allFilled = POSITIONS.every(p => Boolean(board[p]));
    const hasUnlocked = POSITIONS.some(p => board[p] && !board[p].locked);

    const edgeWords = {
      n: derivedEdge(cards, board, 'nw', 'n', 'ne', 'n'),
      e: derivedEdge(cards, board, 'ne', 'e', 'se', 'e'),
      s: derivedEdge(cards, board, 'sw', 's', 'se', 's'),
      w: derivedEdge(cards, board, 'nw', 'w', 'sw', 'w'),
    };

    const leafHtml = (edge) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(edgeWords[edge][0])} · ${escapeHtml(edgeWords[edge][1])}</div>
      </div>`;

    const slotHtml = (pos) => {
      const slot = board[pos];
      if (!slot) {
        return `<div class="board-slot" data-slot="${pos}">
          <div class="drop-slot" data-drop-slot="${pos}">
            <span>${pos.toUpperCase()}</span>
            <span style="font-weight:500;font-size:0.65rem;">${selectedCardIdx !== null ? 'Click to place' : 'Drop or click'}</span>
          </div>
        </div>`;
      }
      const card = getCardByIdx(cards, slot.idx);
      const centerHtml = slot.locked
        ? `<span class="lock-pill">✓ Locked</span>`
        : `<div class="card-actions">
             <button type="button" class="mini-btn" data-rot="${pos}" data-delta="-1" title="Rotate 90° CCW">↺</button>
             <button type="button" class="mini-btn" data-rot="${pos}" data-delta="1" title="Rotate 90° CW (R)">↻</button>
             <button type="button" class="mini-btn danger" data-remove="${pos}" title="Remove to pool">✕</button>
           </div>
           ${slot.by ? `<span class="by-tag">${escapeHtml(slot.by)}</span>` : ''}`;

      return `<div class="board-slot" data-slot="${pos}">
        ${renderCardFace(card ? card.words : ['?', '?', '?', '?'], getRotation(slot), {
          pos,
          locked: slot.locked,
          interactive: !slot.locked,
          attrs: `data-card-slot="${pos}" ${slot.locked ? '' : 'draggable="true"'}`,
          centerHtml,
        })}
      </div>`;
    };

    const attemptText = g.attempt === 1
      ? 'Attempt 1 of 2 — Solve all 4 cards & rotations for the full 6 pts!'
      : 'Attempt 2 of 2 — Locked cards are right! Fix the remaining slots (1 pt each).';

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <div class="attempt-banner ${g.attempt === 2 ? 'attempt-2' : ''}">
          <span>${attemptText}</span>
          <span>${g.is_solo ? 'Solo Mode' : `Team Board`}</span>
        </div>

        ${attemptFeedback ? `<div class="msg-error" style="background:#fff8e1;border-color:#f3d27a;color:#7a4f00;">${escapeHtml(attemptFeedback)}</div>` : ''}

        <p style="font-size:0.84rem;color:var(--muted);margin-bottom:8px;">
          Click a card below then click a slot (or drag & drop). Use <strong>↺ / ↻</strong> (or press <strong>R</strong>) to rotate 90°.
        </p>

        <div class="card-pool" id="cardPool">
          ${cards.map(c => {
            const isPlaced = placedIds.has(c.idx);
            const isSel = !isPlaced && selectedCardIdx === c.idx;
            return `<div class="pool-card ${isPlaced ? 'placed' : ''} ${isSel ? 'selected' : ''}"
                         data-pool-idx="${c.idx}"
                         ${isPlaced ? '' : 'draggable="true"'}>
              <div class="cw cw-n">${escapeHtml(c.words[0])}</div>
              <div class="cw cw-e">${escapeHtml(c.words[1])}</div>
              <div class="cw cw-s">${escapeHtml(c.words[2])}</div>
              <div class="cw cw-w">${escapeHtml(c.words[3])}</div>
              <div class="card-center"><div class="card-hole"></div></div>
            </div>`;
          }).join('')}
        </div>

        <div class="clover-board">
          ${leafHtml('n')}
          ${leafHtml('w')}
          <div class="clover-mat">${slotHtml('nw')}${slotHtml('ne')}${slotHtml('sw')}${slotHtml('se')}</div>
          ${leafHtml('e')}
          ${leafHtml('s')}
        </div>

        <div style="display:flex;justify-content:center;gap:10px;flex-wrap:wrap;margin-top:14px;">
          <button type="button" id="clearBoardBtn" class="btn btn-ghost btn-sm" ${hasUnlocked ? '' : 'disabled'}>Clear Unlocked</button>
          <button type="button" id="submitGuessBtn" class="btn btn-green" ${allFilled ? '' : 'disabled'}>
            ${g.attempt === 1 ? 'Submit Attempt 1 ✔' : 'Submit Final Guess ✔'}
          </button>
        </div>
      </div>
    `;

    wireGuesserEvents(g);
  }

  function wireGuesserEvents(g) {
    // Pool card click & drag
    document.querySelectorAll('[data-pool-idx]').forEach(el => {
      const idx = Number(el.dataset.poolIdx);
      if (el.classList.contains('placed')) return;
      el.addEventListener('click', () => {
        selectedCardIdx = selectedCardIdx === idx ? null : idx;
        renderGuesserView(g);
      });
      el.addEventListener('dragstart', e => {
        dragPayload = { type: 'pool', idx };
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', String(idx));
      });
    });

    // Drop back onto pool to remove placed card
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
          removeCard(fromPos, g);
        }
      });
    }

    // Empty slots & filled card slots
    document.querySelectorAll('[data-drop-slot]').forEach(el => {
      const pos = el.dataset.dropSlot;
      el.addEventListener('click', () => {
        if (selectedCardIdx !== null) {
          placeCard(pos, selectedCardIdx, g);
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
        handleDropOnSlot(pos, g);
      });
    });

    document.querySelectorAll('[data-card-slot]').forEach(el => {
      const pos = el.dataset.cardSlot;
      el.addEventListener('mouseenter', () => { hoveredPos = pos; });
      el.addEventListener('mouseleave', () => { if (hoveredPos === pos) hoveredPos = null; });
      el.addEventListener('click', e => {
        if (e.target.closest('button')) return;
        const slot = localDraftBoard[pos];
        if (!slot || slot.locked) return;
        if (selectedCardIdx !== null && selectedCardIdx !== slot.idx) {
          placeCard(pos, selectedCardIdx, g);
        } else {
          rotateCard(pos, 1, g);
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
          handleDropOnSlot(pos, g);
        });
      }
    });

    document.querySelectorAll('[data-rot]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        rotateCard(btn.dataset.rot, Number(btn.dataset.delta), g);
      });
    });
    document.querySelectorAll('[data-remove]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        removeCard(btn.dataset.remove, g);
      });
    });

    document.getElementById('clearBoardBtn')?.addEventListener('click', () => clearUnlocked(g));
    document.getElementById('submitGuessBtn')?.addEventListener('click', () => submitGuess(g));
  }

  function handleDropOnSlot(targetPos, g) {
    if (!dragPayload) return;
    const payload = dragPayload;
    dragPayload = null;
    const targetSlot = localDraftBoard[targetPos];
    if (targetSlot && targetSlot.locked) return;

    if (payload.type === 'pool') {
      placeCard(targetPos, payload.idx, g);
    } else if (payload.type === 'slot' && payload.pos !== targetPos) {
      swapCards(payload.pos, targetPos, g);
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
        } else if (res._status === 409) {
          poll();
        } else if (res.error) {
          poll();
        }
      } catch (err) {
        console.error('Board update error:', err);
        poll();
      } finally {
        pendingOpsCount = Math.max(0, pendingOpsCount - 1);
        if (lastState && lastState.phase === 'guessing' && !lastState.guessing?.is_spectator) {
          renderGuesserView(lastState.guessing);
        }
      }
    });
  }

  function placeCard(pos, idx, g) {
    if (localDraftBoard[pos]?.locked) return;
    let rot = 0;
    for (const k of POSITIONS) {
      if (localDraftBoard[k] && localDraftBoard[k].idx === idx) {
        if (localDraftBoard[k].locked) return;
        rot = getRotation(localDraftBoard[k]);
        localDraftBoard[k] = null;
      }
    }
    localDraftBoard[pos] = { idx, rotation: rot, locked: false, by: 'you' };
    selectedCardIdx = null;
    renderGuesserView(g);
    enqueueBoardOp({ action: 'place', pos, idx, rotation: rot }, g);
  }

  function rotateCard(pos, delta, g) {
    const slot = localDraftBoard[pos];
    if (!slot || slot.locked) return;
    slot.rotation = ((getRotation(slot) + delta) % 4 + 4) % 4;
    slot.by = 'you';
    renderGuesserView(g);
    enqueueBoardOp({ action: 'rotate', pos, delta }, g);
  }

  function removeCard(pos, g) {
    const slot = localDraftBoard[pos];
    if (!slot || slot.locked) return;
    localDraftBoard[pos] = null;
    renderGuesserView(g);
    enqueueBoardOp({ action: 'remove', pos }, g);
  }

  function swapCards(fromPos, toPos, g) {
    if (localDraftBoard[fromPos]?.locked || localDraftBoard[toPos]?.locked) return;
    const tmp = localDraftBoard[fromPos];
    localDraftBoard[fromPos] = localDraftBoard[toPos];
    localDraftBoard[toPos] = tmp;
    renderGuesserView(g);
    enqueueBoardOp({ action: 'swap', from_pos: fromPos, to_pos: toPos }, g);
  }

  function clearUnlocked(g) {
    for (const pos of POSITIONS) {
      if (localDraftBoard[pos] && !localDraftBoard[pos].locked) {
        localDraftBoard[pos] = null;
      }
    }
    selectedCardIdx = null;
    renderGuesserView(g);
    enqueueBoardOp({ action: 'clear' }, g);
  }

  async function submitGuess(g) {
    const btn = document.getElementById('submitGuessBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Checking…'; }

    // Wait for any queued board edits before reading final arrangement
    await opQueue;

    const arrangement = {};
    for (const pos of POSITIONS) {
      const s = localDraftBoard[pos];
      if (!s) {
        if (btn) { btn.disabled = false; btn.textContent = g.attempt === 1 ? 'Submit Attempt 1 ✔' : 'Submit Final Guess ✔'; }
        return;
      }
      arrangement[pos] = { idx: s.idx, rotation: getRotation(s) };
    }

    const res = await apiPost(`/api/${ROOM_CODE}/submit-guess/`, {
      clover_index: g.clover_index,
      arrangement,
    });

    if (res.success) {
      localDraftBoard = cloneBoard(res.draft_board);
      localBoardVersion = res.board_version;
      localAttempt = res.next_attempt;
      selectedCardIdx = null;
      if (!res.resolved) {
        const lockedCount = (res.correct_positions || []).length;
        attemptFeedback = `Attempt 1: ${lockedCount}/4 cards locked in! Wrong cards returned to the pool.`;
      } else {
        attemptFeedback = '';
      }
      poll();
    } else {
      alert(res.error || 'Could not submit guess.');
      poll();
    }
  }

  // Keyboard shortcuts during guessing
  document.addEventListener('keydown', e => {
    if (!lastState || lastState.phase !== 'guessing') return;
    const g = lastState.guessing;
    if (!g || g.is_spectator) return;
    if (['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return;

    if (e.key === 'Escape') {
      selectedCardIdx = null;
      renderGuesserView(g);
    } else if (e.key === 'r' || e.key === 'R') {
      const targetPos = hoveredPos || POSITIONS.find(p => localDraftBoard[p] && !localDraftBoard[p].locked);
      if (targetPos && localDraftBoard[targetPos] && !localDraftBoard[targetPos].locked) {
        rotateCard(targetPos, e.shiftKey ? -1 : 1, g);
      }
    }
  });

  // ─────────── Scoring Phase ───────────────────────────────────────────────
  function renderScoring(state) {
    const g = state.guessing;
    const sc = state.scoring;
    if (!g || !sc) return;

    document.getElementById('phaseLabel').textContent = `📊 Results — ${g.owner_name}'s Clover`;
    document.getElementById('sidebarExtra').innerHTML = `
      <div class="sidebar-section">
        <h4>Clover Progress</h4>
        <div style="font-weight:800;color:var(--clover-dark);">${g.clover_index + 1} of ${g.total_clovers} complete</div>
      </div>
    `;

    const viewKey = `scoring:${state.round_number}:${g.owner_id}:${g.clover_index}:${sc.clover_score}:${isHost}`;
    if (renderedViewKey === viewKey) return;
    renderedViewKey = viewKey;

    const cards = g.cards || [];
    const clues = g.clues || {};
    const finalBoard = sc.final_board || {};
    const correctArr = sc.correct_arrangement || {};
    const correctEdges = sc.correct_edges || {};
    const correctSet = new Set(sc.correct_positions || []);

    let headline = `Scored ${sc.clover_score} / 6`;
    let bannerCls = 'msg-success';
    if (sc.clover_score === 6) {
      headline = '6 / 6 — Perfect 1st Try! 🍀✨';
    } else if (sc.clover_score === 4 && sc.attempts_used === 2) {
      headline = '4 / 6 — Solved on 2nd Try! 🌟';
    } else if (sc.clover_score === 0) {
      headline = '0 / 6 — Tough Clover!';
      bannerCls = 'msg-error';
    }

    const teamEdges = {
      n: derivedEdge(cards, finalBoard, 'nw', 'n', 'ne', 'n'),
      e: derivedEdge(cards, finalBoard, 'ne', 'e', 'se', 'e'),
      s: derivedEdge(cards, finalBoard, 'sw', 's', 'se', 's'),
      w: derivedEdge(cards, finalBoard, 'nw', 'w', 'sw', 'w'),
    };

    const teamLeaf = (edge) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(teamEdges[edge][0])} · ${escapeHtml(teamEdges[edge][1])}</div>
      </div>`;

    const teamSlot = (pos) => {
      const slot = finalBoard[pos];
      if (!slot) return `<div class="board-slot"><div class="drop-slot">Empty</div></div>`;
      const card = getCardByIdx(cards, slot.idx);
      const isOk = correctSet.has(pos);
      return `<div class="board-slot">
        ${renderCardFace(card ? card.words : ['?', '?', '?', '?'], getRotation(slot), {
          pos,
          locked: isOk,
          wrong: !isOk,
          centerHtml: isOk ? `<span class="lock-pill">✓</span>` : `<span class="wrong-pill">✗</span>`,
        })}
      </div>`;
    };

    const solLeaf = (edge) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(correctEdges[edge]?.[0] || '?')} · ${escapeHtml(correctEdges[edge]?.[1] || '?')}</div>
      </div>`;

    const solSlot = (pos) => {
      const c = correctArr[pos];
      return `<div class="board-slot">
        ${renderCardFace(c ? c.words : ['?', '?', '?', '?'], getRotation(c), { pos, locked: true })}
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
              ${teamLeaf('n')}
              ${teamLeaf('w')}
              <div class="clover-mat">${teamSlot('nw')}${teamSlot('ne')}${teamSlot('sw')}${teamSlot('se')}</div>
              ${teamLeaf('e')}
              ${teamLeaf('s')}
            </div>
          </div>

          <div class="compare-col">
            <h4>Correct Solution</h4>
            <div class="clover-board compact">
              ${solLeaf('n')}
              ${solLeaf('w')}
              <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
              ${solLeaf('e')}
              ${solLeaf('s')}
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
      poll();
    } else {
      alert(d.error || 'Could not advance.');
      if (btn) btn.disabled = false;
    }
  }

  // ─────────── Finished Phase ──────────────────────────────────────────────
  function renderFinished(state) {
    const f = state.finished;
    if (!f) return;
    document.getElementById('phaseLabel').textContent = '🏆 Final Team Score';
    document.getElementById('sidebarExtra').innerHTML = '';

    const viewKey = `finished:${state.round_number}:${f.team_score}:${isHost}`;
    if (renderedViewKey === viewKey) return;
    renderedViewKey = viewKey;

    const rank = f.rank || { emoji: '🍀', title: 'Team Complete', description: '', percent: 0 };

    const cloverRows = (f.clovers || []).map(c => {
      const clues = c.clues || {};
      const arr = c.correct_arrangement || {};
      const edges = c.correct_edges || {};
      const solLeaf = (edge) => `
        <div class="clue-leaf clue-${edge}">
          <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
          <div class="clue-words-pair">${escapeHtml(edges[edge]?.[0] || '?')} · ${escapeHtml(edges[edge]?.[1] || '?')}</div>
        </div>`;
      const solSlot = (pos) => {
        const entry = arr[pos];
        return `<div class="board-slot">${renderCardFace(entry ? entry.words : ['?', '?', '?', '?'], getRotation(entry), { pos, locked: true })}</div>`;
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
            <div style="display:flex;align-items:center;gap:8px;">
              <span class="badge ${c.perfect_first_try ? 'you' : ''}">${c.perfect_first_try ? '1st Try ★' : `${c.attempts_used || 1} Tries`}</span>
              <strong style="color:var(--clover);font-size:1.1rem;">${c.score} / 6</strong>
            </div>
          </div>
          <details style="margin-top:8px;">
            <summary style="cursor:pointer;font-size:0.8rem;color:var(--clover);font-weight:700;">View solution board</summary>
            <div class="clover-board compact" style="margin-top:10px;">
              ${solLeaf('n')}${solLeaf('w')}
              <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
              ${solLeaf('e')}${solLeaf('s')}
            </div>
          </details>
        </div>
      `;
    }).join('');

    document.getElementById('mainArea').innerHTML = `
      <div class="section-box">
        <div class="rank-hero">
          <div class="rank-emoji">${escapeHtml(rank.emoji)}</div>
          <div class="rank-title">${escapeHtml(rank.title)}</div>
          <div class="rank-score">${f.team_score} / ${f.max_team_score} pts (${rank.percent}%)</div>
          <div class="progress-track"><div class="progress-fill" style="width:${Math.min(100, Math.max(0, rank.percent))}%"></div></div>
          <p style="color:var(--muted);font-size:0.92rem;">${escapeHtml(rank.description)}</p>
        </div>

        <h3 style="margin-bottom:10px;">Clover Breakdown</h3>
        ${cloverRows}

        <div style="display:flex;justify-content:center;gap:12px;flex-wrap:wrap;margin-top:20px;">
          ${isHost ? `<button type="button" id="playAgainBtn" class="btn btn-gold">🔄 Play Again (Same Room)</button>` : `<span class="msg-waiting" style="padding:8px;">Waiting for host to start another round…</span>`}
          <a href="/" class="btn btn-outline">🏠 New Room</a>
        </div>
      </div>
    `;

    document.getElementById('playAgainBtn')?.addEventListener('click', playAgain);
  }

  async function playAgain() {
    const btn = document.getElementById('playAgainBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Resetting…'; }
    const d = await apiPost(`/api/${ROOM_CODE}/play-again/`, {});
    if (d.success) {
      window.location.href = `/room/${ROOM_CODE}/lobby/`;
    } else {
      alert(d.error || 'Could not start a new round.');
      if (btn) { btn.disabled = false; btn.textContent = '🔄 Play Again (Same Room)'; }
    }
  }

  async function kickPlayer(id, name) {
    if (!confirm(`Kick ${name} from the room?`)) return;
    const d = await apiPost(`/api/${ROOM_CODE}/kick/${id}/`, {});
    if (d.success) poll();
    else alert(d.error || 'Could not kick player.');
  }

  poll();
  schedulePolling(2000);
})();
