(() => {
  'use strict';

  const POSITIONS = ['nw', 'ne', 'sw', 'se'];
  const DIR_INDEX = { n: 0, e: 1, s: 2, w: 3 };
  const ACTIVE_DIRS_BY_POS = {
    nw: new Set(['n', 'w']),
    ne: new Set(['n', 'e']),
    sw: new Set(['s', 'w']),
    se: new Set(['s', 'e']),
  };

  let puzzle = null;
  let board = { nw: null, ne: null, sw: null, se: null };
  let poolRotations = {};
  let undoStack = [];
  let attempt = 1;
  let resolved = false;
  let score = 0;
  let solution = null;
  let correctPositions = [];
  let selectedCardIdx = null;
  let selectedSlotPos = null;
  let hoveredPos = null;
  let focusedEdge = null;
  let focusedSlotPos = 'nw';
  let lastSpinEffect = null;
  let feedbackMsg = '';
  let dragPayload = null;
  let touchDrag = null;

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

  function getRotation(entry) {
    if (!entry) return 0;
    return ((Number(entry.rotation || 0) % 4) + 4) % 4;
  }

  function cardWord(cardEntry, direction, rotation) {
    if (!cardEntry || !Array.isArray(cardEntry.words)) return '?';
    const idx = ((DIR_INDEX[direction] - rotation) % 4 + 4) % 4;
    return cardEntry.words[idx];
  }

  function getCardByIdx(idx) {
    return (puzzle?.cards || []).find(c => c.idx === idx) || null;
  }

  function derivedEdge(pos1, dir1, pos2, dir2, targetBoard = board) {
    const s1 = targetBoard[pos1];
    const s2 = targetBoard[pos2];
    const w1 = s1 ? cardWord(getCardByIdx(s1.idx), dir1, getRotation(s1)) : '?';
    const w2 = s2 ? cardWord(getCardByIdx(s2.idx), dir2, getRotation(s2)) : '?';
    return [w1, w2];
  }

  function cloneBoard(src) {
    const out = {};
    for (const pos of POSITIONS) out[pos] = src?.[pos] ? { ...src[pos] } : null;
    return out;
  }

  function pushUndo() {
    undoStack.push(cloneBoard(board));
    if (undoStack.length > 20) undoStack.shift();
  }

  function launchConfetti() {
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

  function loadStats() {
    try {
      return JSON.parse(localStorage.getItem('soclover_daily_stats') || 'null') || {
        played: 0,
        streak: 0,
        bestStreak: 0,
        totalScore: 0,
        lastDate: null,
      };
    } catch {
      return { played: 0, streak: 0, bestStreak: 0, totalScore: 0, lastDate: null };
    }
  }

  function recordStats(dateStr, finalScore) {
    const stats = loadStats();
    if (stats.lastDate === dateStr) return stats;
    const yesterday = new Date(`${dateStr}T00:00:00Z`);
    yesterday.setUTCDate(yesterday.getUTCDate() - 1);
    const yStr = yesterday.toISOString().slice(0, 10);

    stats.played += 1;
    stats.totalScore += finalScore;
    if (finalScore >= 4) {
      stats.streak = stats.lastDate === yStr ? stats.streak + 1 : 1;
      stats.bestStreak = Math.max(stats.bestStreak, stats.streak);
    } else {
      stats.streak = 0;
    }
    stats.lastDate = dateStr;
    try { localStorage.setItem('soclover_daily_stats', JSON.stringify(stats)); } catch {}
    return stats;
  }

  function stateStorageKey(dateStr) {
    return `soclover_daily_state_${dateStr}`;
  }

  function saveDailyProgress() {
    if (!puzzle) return;
    try {
      localStorage.setItem(stateStorageKey(puzzle.date), JSON.stringify({
        board,
        attempt,
        resolved,
        score,
        solution,
        correctPositions,
      }));
    } catch {}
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

    const centerInner = opts.centerHtml || '<div class="card-hole"></div>';
    return `<div class="${classes.join(' ')}" ${opts.attrs || ''}>
      ${wordHtml}
      <div class="card-center">${centerInner}</div>
    </div>`;
  }

  async function init() {
    try {
      const r = await fetch('/api/daily/today/');
      puzzle = await r.json();
      document.getElementById('dailyTitle').textContent = `Daily Clover #${puzzle.puzzle_number} — ${puzzle.title}`;
      document.getElementById('dailySubtitle').textContent = `${puzzle.date} · 4 cards + 1 decoy · 2 attempts`;

      try {
        const saved = JSON.parse(localStorage.getItem(stateStorageKey(puzzle.date)) || 'null');
        if (saved && saved.board) {
          board = cloneBoard(saved.board);
          attempt = saved.attempt || 1;
          resolved = Boolean(saved.resolved);
          score = saved.score || 0;
          solution = saved.solution || null;
          correctPositions = saved.correctPositions || [];
        }
      } catch {}

      render();
    } catch {
      document.getElementById('dailyMain').innerHTML = `<div class="msg-error">Could not load today's Daily Clover.</div>`;
    }
  }

  function render() {
    if (!puzzle) return;
    if (resolved) {
      renderSolved();
      return;
    }

    document.getElementById('dailyPhasePill').textContent = `Attempt ${attempt} / 2`;
    const clues = puzzle.clues;
    const cards = puzzle.cards;
    const placedIds = new Set(POSITIONS.map(p => board[p]?.idx).filter(x => x !== undefined));
    const allFilled = POSITIONS.every(p => Boolean(board[p]));
    const hasUnlocked = POSITIONS.some(p => board[p] && !board[p].locked);

    const edgeWords = {
      n: derivedEdge('nw', 'n', 'ne', 'n'),
      e: derivedEdge('ne', 'e', 'se', 'e'),
      s: derivedEdge('sw', 's', 'se', 's'),
      w: derivedEdge('nw', 'w', 'sw', 'w'),
    };

    const leafHtml = (edge, label) => `
      <div class="clue-leaf interactive-clue clue-${edge} ${focusedEdge === edge ? 'focused' : ''}" data-focus-leaf="${edge}" tabindex="0">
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
      const card = getCardByIdx(slot.idx);
      const spinCls = lastSpinEffect && lastSpinEffect.pos === pos
        ? (lastSpinEffect.dir >= 0 ? 'spin-cw' : 'spin-ccw')
        : '';
      const centerHtml = slot.locked
        ? `<span class="lock-pill">✓ Locked</span>`
        : `<div class="card-actions">
             <button type="button" class="mini-btn" data-rot="${pos}" data-delta="-1" title="Rotate 90° CCW">↺</button>
             <button type="button" class="mini-btn" data-rot="${pos}" data-delta="1" title="Rotate 90° CW (R)">↻</button>
             <button type="button" class="mini-btn danger" data-remove="${pos}" title="Remove to pool">✕</button>
           </div>`;

      return `<div class="board-slot" data-slot="${pos}">
        ${renderCardFace(card ? card.words : ['?', '?', '?', '?'], getRotation(slot), {
          pos,
          locked: slot.locked,
          interactive: !slot.locked,
          slotSelected: selectedSlotPos === pos,
          spinClass: spinCls,
          attrs: `data-card-slot="${pos}" tabindex="0" ${slot.locked ? '' : 'draggable="true"'}`,
          centerHtml,
        })}
      </div>`;
    };

    document.getElementById('dailyMain').innerHTML = `
      <div class="attempt-banner ${attempt === 2 ? 'attempt-2' : ''}">
        <span>${attempt === 1 ? 'Attempt 1 of 2 — Solve all 4 for 6 points!' : 'Attempt 2 of 2 — Exact cards are locked! Fix the rest (1 pt each).'}</span>
        <span>Daily #${puzzle.puzzle_number}</span>
      </div>

      ${feedbackMsg ? `<div class="msg-error" style="background:var(--clue-bg);border-color:var(--clue-border);color:var(--clue-ink);">${escapeHtml(feedbackMsg)}</div>` : ''}

      <p style="font-size:0.84rem;color:var(--muted);margin-bottom:8px;">
        Click a clue to spotlight its edge. Pre-rotate cards in the pool (<code>↻</code>) or use <code>1-5</code>, Arrows, <code>R</code>, <code>Ctrl+Z</code>.
      </p>

      <div class="card-pool" id="cardPool">
        ${cards.map((c, i) => {
          const isPlaced = placedIds.has(c.idx);
          const isSel = !isPlaced && selectedCardIdx === c.idx;
          const rot = poolRotations[c.idx] || 0;
          return `<div class="pool-card ${isPlaced ? 'placed' : ''} ${isSel ? 'selected' : ''}"
                       data-pool-idx="${c.idx}"
                       tabindex="${isPlaced ? '-1' : '0'}"
                       title="Card ${i + 1}"
                       ${isPlaced ? '' : 'draggable="true"'}>
            <div class="cw cw-n">${escapeHtml(cardWord(c, 'n', rot))}</div>
            <div class="cw cw-e">${escapeHtml(cardWord(c, 'e', rot))}</div>
            <div class="cw cw-s">${escapeHtml(cardWord(c, 's', rot))}</div>
            <div class="cw cw-w">${escapeHtml(cardWord(c, 'w', rot))}</div>
            <div class="card-center"><div class="card-hole"></div></div>
            ${isPlaced ? '' : `<button type="button" class="pool-rot-btn" data-pool-rot="${c.idx}" title="Rotate 90° in pool">↻</button>`}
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
        <button type="button" id="submitDailyBtn" class="btn btn-green" ${allFilled ? '' : 'disabled'}>
          ${attempt === 1 ? 'Submit Attempt 1 ✔' : 'Submit Final Guess ✔'}
        </button>
      </div>
    `;

    lastSpinEffect = null;
    wireEvents();
  }

  function wireEvents() {
    document.querySelectorAll('[data-focus-leaf]').forEach(el => {
      el.addEventListener('click', () => {
        const edge = el.dataset.focusLeaf;
        focusedEdge = focusedEdge === edge ? null : edge;
        const boardEl = document.getElementById('cloverBoard');
        document.querySelectorAll('[data-focus-leaf]').forEach(l => l.classList.toggle('focused', l.dataset.focusLeaf === focusedEdge));
        if (boardEl) {
          if (focusedEdge) boardEl.dataset.focusEdge = focusedEdge;
          else delete boardEl.dataset.focusEdge;
        }
      });
    });

    document.querySelectorAll('[data-pool-rot]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        const idx = Number(btn.dataset.poolRot);
        poolRotations[idx] = ((poolRotations[idx] || 0) + 1) % 4;
        window.SoCloverAudio?.playRotate();
        render();
      });
    });

    document.querySelectorAll('[data-pool-idx]').forEach(el => {
      const idx = Number(el.dataset.poolIdx);
      if (el.classList.contains('placed')) return;
      el.addEventListener('click', () => {
        selectedSlotPos = null;
        selectedCardIdx = selectedCardIdx === idx ? null : idx;
        render();
      });
      el.addEventListener('dragstart', e => {
        dragPayload = { type: 'pool', idx };
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', String(idx));
      });
      attachTouchDnD(el, { type: 'pool', idx });
    });

    const poolEl = document.getElementById('cardPool');
    if (poolEl) {
      poolEl.addEventListener('dragover', e => { if (dragPayload?.type === 'slot') e.preventDefault(); });
      poolEl.addEventListener('drop', e => {
        e.preventDefault();
        if (dragPayload?.type === 'slot') {
          const fromPos = dragPayload.pos;
          dragPayload = null;
          removeCard(fromPos);
        }
      });
    }

    document.querySelectorAll('[data-drop-slot]').forEach(el => {
      const pos = el.dataset.dropSlot;
      el.addEventListener('click', () => {
        focusedSlotPos = pos;
        if (selectedCardIdx !== null) placeCard(pos, selectedCardIdx);
        else if (selectedSlotPos && selectedSlotPos !== pos) swapCards(selectedSlotPos, pos);
      });
      el.addEventListener('dragover', e => { e.preventDefault(); el.classList.add('drag-over'); });
      el.addEventListener('dragleave', () => el.classList.remove('drag-over'));
      el.addEventListener('drop', e => {
        e.preventDefault();
        el.classList.remove('drag-over');
        if (!dragPayload) return;
        const p = dragPayload;
        dragPayload = null;
        if (p.type === 'pool') placeCard(pos, p.idx);
        else if (p.type === 'slot' && p.pos !== pos) swapCards(p.pos, pos);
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
        if (selectedCardIdx !== null && selectedCardIdx !== slot.idx) placeCard(pos, selectedCardIdx);
        else if (selectedSlotPos && selectedSlotPos !== pos) swapCards(selectedSlotPos, pos);
        else { selectedSlotPos = selectedSlotPos === pos ? null : pos; render(); }
      });
      if (el.getAttribute('draggable') === 'true') {
        el.addEventListener('dragstart', e => {
          dragPayload = { type: 'slot', pos };
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', pos);
        });
        el.addEventListener('dragover', e => { e.preventDefault(); el.classList.add('drag-over'); });
        el.addEventListener('dragleave', () => el.classList.remove('drag-over'));
        el.addEventListener('drop', e => {
          e.preventDefault();
          el.classList.remove('drag-over');
          if (!dragPayload) return;
          const p = dragPayload;
          dragPayload = null;
          if (p.type === 'pool') placeCard(pos, p.idx);
          else if (p.type === 'slot' && p.pos !== pos) swapCards(p.pos, pos);
        });
        attachTouchDnD(el, { type: 'slot', pos });
      }
    });

    document.querySelectorAll('[data-rot]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        rotateCard(btn.dataset.rot, Number(btn.dataset.delta));
      });
    });
    document.querySelectorAll('[data-remove]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        removeCard(btn.dataset.remove);
      });
    });

    document.getElementById('undoBtn')?.addEventListener('click', undoMove);
    document.getElementById('clearBoardBtn')?.addEventListener('click', clearUnlocked);
    document.getElementById('submitDailyBtn')?.addEventListener('click', submitDaily);
  }

  function attachTouchDnD(el, payload) {
    el.addEventListener('pointerdown', e => {
      if (e.pointerType !== 'touch' || e.target.closest('button')) return;
      touchDrag = { payload, startX: e.clientX, startY: e.clientY, active: false, ghost: null, sourceEl: el };
    });
    el.addEventListener('pointermove', e => {
      if (!touchDrag || touchDrag.sourceEl !== el) return;
      if (!touchDrag.active && Math.hypot(e.clientX - touchDrag.startX, e.clientY - touchDrag.startY) > 10) {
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
    const end = e => {
      if (!touchDrag || touchDrag.sourceEl !== el) return;
      const wasActive = touchDrag.active;
      const p = touchDrag.payload;
      if (touchDrag.ghost) touchDrag.ghost.remove();
      touchDrag = null;
      if (!wasActive) return;
      const target = document.elementFromPoint(e.clientX, e.clientY);
      const slotEl = target?.closest('[data-slot]');
      if (slotEl) {
        const targetPos = slotEl.dataset.slot;
        if (!board[targetPos]?.locked) {
          if (p.type === 'pool') placeCard(targetPos, p.idx);
          else if (p.type === 'slot' && p.pos !== targetPos) swapCards(p.pos, targetPos);
        }
        return;
      }
      if (p.type === 'slot' && target?.closest('#cardPool')) removeCard(p.pos);
    };
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', end);
  }

  function placeCard(pos, idx) {
    if (board[pos]?.locked) return;
    pushUndo();
    let rot = poolRotations[idx] || 0;
    for (const k of POSITIONS) {
      if (board[k]?.idx === idx) {
        if (board[k].locked) { undoStack.pop(); return; }
        rot = getRotation(board[k]);
        board[k] = null;
      }
    }
    board[pos] = { idx, rotation: rot, locked: false };
    selectedCardIdx = null;
    selectedSlotPos = null;
    focusedSlotPos = pos;
    window.SoCloverAudio?.playPlace();
    saveDailyProgress();
    render();
  }

  function rotateCard(pos, delta) {
    const slot = board[pos];
    if (!slot || slot.locked) return;
    pushUndo();
    slot.rotation = ((getRotation(slot) + delta) % 4 + 4) % 4;
    lastSpinEffect = { pos, dir: delta };
    window.SoCloverAudio?.playRotate();
    saveDailyProgress();
    render();
  }

  function removeCard(pos) {
    if (!board[pos] || board[pos].locked) return;
    pushUndo();
    board[pos] = null;
    if (selectedSlotPos === pos) selectedSlotPos = null;
    saveDailyProgress();
    render();
  }

  function swapCards(fromPos, toPos) {
    if (board[fromPos]?.locked || board[toPos]?.locked) return;
    pushUndo();
    const tmp = board[fromPos];
    board[fromPos] = board[toPos];
    board[toPos] = tmp;
    selectedSlotPos = null;
    focusedSlotPos = toPos;
    window.SoCloverAudio?.playPlace();
    saveDailyProgress();
    render();
  }

  function clearUnlocked() {
    pushUndo();
    for (const pos of POSITIONS) {
      if (board[pos] && !board[pos].locked) board[pos] = null;
    }
    selectedCardIdx = null;
    selectedSlotPos = null;
    saveDailyProgress();
    render();
  }

  function undoMove() {
    if (!undoStack.length) return;
    const prev = undoStack.pop();
    for (const pos of POSITIONS) {
      if (board[pos]?.locked) continue;
      board[pos] = prev[pos] ? { ...prev[pos], locked: false } : null;
    }
    selectedSlotPos = null;
    saveDailyProgress();
    render();
  }

  async function submitDaily() {
    const btn = document.getElementById('submitDailyBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Checking…'; }

    const arrangement = {};
    for (const pos of POSITIONS) {
      arrangement[pos] = { idx: board[pos].idx, rotation: getRotation(board[pos]) };
    }

    const resp = await fetch('/api/daily/check/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
      body: JSON.stringify({ date: puzzle.date, attempt, arrangement }),
    });
    const res = await resp.json();
    if (!res.success) {
      alert(res.error || 'Could not check guess.');
      render();
      return;
    }

    correctPositions = res.correct_positions || [];
    if (res.resolved) {
      resolved = true;
      score = res.score;
      solution = res.solution;
      for (const pos of POSITIONS) {
        board[pos].locked = correctPositions.includes(pos);
      }
      recordStats(puzzle.date, score);
      if (score === 6) {
        launchConfetti();
        window.SoCloverAudio?.playSuccess();
      } else {
        window.SoCloverAudio?.playPartial();
      }
    } else {
      for (const pos of POSITIONS) {
        if (correctPositions.includes(pos)) board[pos].locked = true;
        else board[pos] = null;
      }
      attempt = 2;
      undoStack = [];
      feedbackMsg = `Attempt 1: ${correctPositions.length}/4 cards locked in! Fix the remaining slots.`;
      window.SoCloverAudio?.playPartial();
    }
    saveDailyProgress();
    render();
  }

  function renderSolved() {
    document.getElementById('dailyPhasePill').textContent = `Solved · ${score} / 6`;
    const stats = loadStats();
    const avg = stats.played ? (stats.totalScore / stats.played).toFixed(1) : '0.0';
    const clues = puzzle.clues;
    const solArr = solution?.arrangement || {};
    const solEdges = solution?.edges || {};
    const okSet = new Set(correctPositions);

    const teamEdges = {
      n: derivedEdge('nw', 'n', 'ne', 'n'),
      e: derivedEdge('ne', 'e', 'se', 'e'),
      s: derivedEdge('sw', 's', 'se', 's'),
      w: derivedEdge('nw', 'w', 'sw', 'w'),
    };
    const leafHtml = (edge, label, edgeMap) => `
      <div class="clue-leaf clue-${edge}">
        <div class="clue-edge-label">${label}</div>
        <div class="clue-display">${escapeHtml(clues[edge] || '?')}</div>
        <div class="clue-words-pair">${escapeHtml(edgeMap[edge]?.[0] || '?')} · ${escapeHtml(edgeMap[edge]?.[1] || '?')}</div>
      </div>`;

    const mySlot = pos => {
      const s = board[pos];
      if (!s) return `<div class="board-slot"><div class="drop-slot">Empty</div></div>`;
      const c = getCardByIdx(s.idx);
      const isOk = okSet.has(pos);
      return `<div class="board-slot">${renderCardFace(c ? c.words : ['?', '?', '?', '?'], getRotation(s), {
        pos,
        locked: isOk,
        wrong: !isOk,
        centerHtml: isOk ? '<span class="lock-pill">✓</span>' : '<span class="wrong-pill">✗</span>',
      })}</div>`;
    };
    const solSlot = pos => {
      const c = solArr[pos];
      return `<div class="board-slot">${renderCardFace(c ? c.words : ['?', '?', '?', '?'], getRotation(c), { pos, locked: true })}</div>`;
    };

    const headline = score === 6 ? '6 / 6 — Perfect 1st Try! 🍀✨'
      : (score === 4 && attempt === 2 ? '4 / 6 — Solved on 2nd Try! 🌟' : `Scored ${score} / 6`);

    document.getElementById('dailyMain').innerHTML = `
      <div class="msg-success" style="text-align:center;font-size:1.15rem;">${headline}</div>

      <div class="streak-grid">
        <div class="streak-stat"><strong>${stats.played}</strong><span>Played</span></div>
        <div class="streak-stat"><strong>${stats.streak}</strong><span>Streak 🔥</span></div>
        <div class="streak-stat"><strong>${stats.bestStreak}</strong><span>Best Streak</span></div>
        <div class="streak-stat"><strong>${avg}</strong><span>Avg Score</span></div>
      </div>

      <div class="compare-grid">
        <div class="compare-col">
          <h4>Your Final Board</h4>
          <div class="clover-board compact">
            ${leafHtml('n', 'North', teamEdges)}${leafHtml('w', '◀ West', teamEdges)}
            <div class="clover-mat">${mySlot('nw')}${mySlot('ne')}${mySlot('sw')}${mySlot('se')}</div>
            ${leafHtml('e', 'East ▶', teamEdges)}${leafHtml('s', 'South', teamEdges)}
          </div>
        </div>
        <div class="compare-col">
          <h4>Correct Solution</h4>
          <div class="clover-board compact">
            ${leafHtml('n', 'North', solEdges)}${leafHtml('w', '◀ West', solEdges)}
            <div class="clover-mat">${solSlot('nw')}${solSlot('ne')}${solSlot('sw')}${solSlot('se')}</div>
            ${leafHtml('e', 'East ▶', solEdges)}${leafHtml('s', 'South', solEdges)}
          </div>
        </div>
      </div>

      <div style="display:flex;justify-content:center;gap:12px;flex-wrap:wrap;margin-top:16px;">
        <button type="button" id="shareDailyBtn" class="btn btn-green">📋 Share Daily Result</button>
        <a href="/" class="btn btn-outline">🏠 Create Multiplayer Room</a>
      </div>
    `;

    document.getElementById('shareDailyBtn')?.addEventListener('click', async e => {
      const btn = e.currentTarget;
      const boxes = POSITIONS.map(p => (okSet.has(p) ? '🟩' : '🟥')).join('');
      const txt = [
        `🍀 Daily So Clover #${puzzle.puzzle_number} (${puzzle.date})`,
        `${score}/6 · ${attempt === 1 && score === 6 ? '1st Try ✨' : `${attempt} Tries`}`,
        `${boxes.slice(0, 2)}\n${boxes.slice(2, 4)}`,
        `${window.location.origin}/daily/`,
      ].join('\n');
      try { await navigator.clipboard.writeText(txt); } catch {}
      btn.textContent = '✅ Copied!';
      setTimeout(() => { btn.textContent = '📋 Share Daily Result'; }, 2000);
    });
  }

  document.addEventListener('keydown', e => {
    if (!puzzle || resolved) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      undoMove();
      return;
    }
    if (e.key === 'Escape') {
      selectedCardIdx = null;
      selectedSlotPos = null;
      focusedEdge = null;
      render();
      return;
    }
    if (e.key >= '1' && e.key <= '5') {
      const card = puzzle.cards[Number(e.key) - 1];
      const placedIds = new Set(POSITIONS.map(p => board[p]?.idx).filter(x => x !== undefined));
      if (card && !placedIds.has(card.idx)) {
        selectedSlotPos = null;
        selectedCardIdx = selectedCardIdx === card.idx ? null : card.idx;
        render();
      }
      return;
    }
    if (e.key === 'r' || e.key === 'R') {
      if (selectedCardIdx !== null) {
        poolRotations[selectedCardIdx] = ((poolRotations[selectedCardIdx] || 0) + (e.shiftKey ? 3 : 1)) % 4;
        window.SoCloverAudio?.playRotate();
        render();
        return;
      }
      const targetPos = (selectedSlotPos && board[selectedSlotPos] && !board[selectedSlotPos].locked ? selectedSlotPos : null)
        || (hoveredPos && board[hoveredPos] && !board[hoveredPos].locked ? hoveredPos : null)
        || (board[focusedSlotPos] && !board[focusedSlotPos].locked ? focusedSlotPos : null)
        || POSITIONS.find(p => board[p] && !board[p].locked);
      if (targetPos) rotateCard(targetPos, e.shiftKey ? -1 : 1);
    }
  });

  init();
})();
