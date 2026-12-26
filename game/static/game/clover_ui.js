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
  const REACTION_EMOJIS = ['😂', '🤯', '👏', '🔥', '🍀'];

  let touchDrag = null;
  let reactionOffsetIdx = 0;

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

  async function copyToClipboard(text, btnOrId, resetLabel) {
    const btn = typeof btnOrId === 'string' ? document.getElementById(btnOrId) : btnOrId;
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
    const s1 = board?.[pos1];
    const s2 = board?.[pos2];
    const w1 = s1 ? cardWord(getCardByIdx(cards, s1.idx), dir1, getRotation(s1)) : '?';
    const w2 = s2 ? cardWord(getCardByIdx(cards, s2.idx), dir2, getRotation(s2)) : '?';
    return [w1, w2];
  }

  function cloneBoard(src) {
    const out = {};
    for (const pos of POSITIONS) {
      const s = src && src[pos];
      out[pos] = s ? { ...s } : null;
    }
    return out;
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
    else if (opts.pinned) classes.push('is-pinned');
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

  function attachTouchDnD(el, payload, handlers) {
    el.addEventListener('pointerdown', e => {
      if (e.pointerType !== 'touch' || e.target.closest('button')) return;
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

    const endTouch = e => {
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
        if (!handlers.canDropOnSlot || handlers.canDropOnSlot(targetPos)) {
          if (p.type === 'pool') handlers.onPlace(targetPos, p.idx);
          else if (p.type === 'slot' && p.pos !== targetPos) handlers.onSwap(p.pos, targetPos);
        }
        return;
      }
      if (p.type === 'slot' && target?.closest('#cardPool')) {
        handlers.onRemove(p.pos);
      }
    };

    el.addEventListener('pointerup', endTouch);
    el.addEventListener('pointercancel', endTouch);
  }

  function spawnFloatingReaction(emoji, byName) {
    let layer = document.querySelector('.reaction-float-layer');
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'reaction-float-layer';
      document.body.appendChild(layer);
    }
    const bubble = document.createElement('div');
    bubble.className = 'reaction-float';
    const lane = [18, 32, 48, 64, 78][reactionOffsetIdx % 5];
    reactionOffsetIdx += 1;
    bubble.style.left = `${lane}%`;
    bubble.innerHTML = `<span class="rf-emoji">${escapeHtml(emoji)}</span>${byName ? `<span class="rf-by">${escapeHtml(byName)}</span>` : ''}`;
    layer.appendChild(bubble);
    setTimeout(() => bubble.remove(), 2400);
  }

  function renderReactionBarHtml() {
    return `
      <div class="reaction-bar" role="group" aria-label="Table reactions">
        ${REACTION_EMOJIS.map(em => `<button type="button" class="reaction-btn" data-react="${em}" title="React ${em}">${em}</button>`).join('')}
      </div>
    `;
  }

  window.SoCloverUI = {
    POSITIONS,
    DIR_INDEX,
    ACTIVE_DIRS_BY_POS,
    REACTION_EMOJIS,
    getCsrfToken,
    escapeHtml,
    copyToClipboard,
    getRotation,
    cardWord,
    getCardByIdx,
    derivedEdge,
    cloneBoard,
    normalizeStem,
    clueConflictsWithCards,
    launchConfetti,
    renderCardFace,
    attachTouchDnD,
    spawnFloatingReaction,
    renderReactionBarHtml,
  };
})();
