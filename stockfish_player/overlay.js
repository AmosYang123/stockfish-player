(() => {
  const lichess = location.hostname.replace(/^www\./, '') === 'lichess.org';
  const greens = ['#527d2c', '#83a94d', '#acc875'];
  const yellow = '#f4c451';
  const responseArrows = {
    low: {color: '#e8d4ff', width: 13, opacity: .8},
    medium: {color: '#bc91ee', width: 19, opacity: .9},
    high: {color: '#8748c4', width: 28, opacity: 1},
  };
  let host;
  let panel;
  let canvas;
  let bar;
  let barFill;
  let barScore;
  let barGame;
  let barSeenAt;
  let toggle;
  let source;
  let manual;
  let manualForm;
  let status;
  let rows;
  let settings;
  let pendingSettings;
  let pendingMove;
  let visibility;
  let boardElement;
  let observer;
  let timeout;
  let drawingKey;
  let positionSample;
  let generation = 0;
  let wake;
  let notice;
  let clock;
  let lastKey;
  let ranks = [];
  let repaint;
  let takeover;
  let takeoverStatus;
  let takeoverAction;
  let takingOver = false;
  let expandPanel;
  let narrowExpanded = false;

  function clocks(bottomColor, localColor = bottomColor) {
    const bottom = lichess
      ? document.querySelector('.rclock-bottom,.rclock-' + bottomColor)
      : document.querySelector('#board-layout-player-bottom .clock-component,.clock-bottom');
    const top = lichess
      ? document.querySelector('.rclock-top,.rclock-' + (bottomColor === 'white' ? 'black' : 'white'))
      : document.querySelector('#board-layout-player-top .clock-component,.clock-top');
    const own = localColor === bottomColor ? bottom : top;
    const other = own === bottom ? top : bottom;
    const read = node => (node?.querySelector('.time') ?? node)?.textContent.trim();
    const running = node => node?.matches('.running,.clock-player-turn,.clock-running') ||
      !!node?.querySelector('.running,.clock-player-turn,.clock-running');
    return {localColor, remaining: read(own), opponent: read(other),
      running: running(own) ? localColor : running(other) ? (localColor === 'white' ? 'black' : 'white') : null};
  }

  function visibleRating(container, selector) {
    const values = new Set();
    for (const node of container.querySelectorAll(selector)) {
      if (!node.getClientRects().length) continue;
      const match = node.textContent.trim().match(/^\(?\s*(\d{1,4}|\d,\d{3})\??\s*\)?$/);
      if (match) values.add(ratingValue(match[1].replace(',', '')));
    }
    return values.size === 1 ? [...values][0] : null;
  }

  function ratingValue(value) {
    const number = Number(String(value ?? '').replace(/\?$/, ''));
    return Number.isInteger(number) && number > 0 && number <= 9999 ? number : null;
  }

  function readRoundMoves() {
    const list = document.querySelector('.round__app app');
    if (!list) return {};
    const nodes = [...list.querySelectorAll('z7yx')].filter(node => node.textContent.trim() !== '…');
    if (!nodes.length) return {};
    const moves = nodes.map(node => [...node.childNodes]
      .filter(child => child.nodeType === Node.TEXT_NODE)
      .map(child => child.textContent).join('').trim());
    const selected = nodes.findIndex(node => node.classList.contains('a1t'));
    // The round move list has no highlighted move while viewing the initial position.
    return {moves, selected: selected + 1};
  }

  function position(chesscomBoard) {
    if (lichess) {
      const wrap = document.querySelector('.round__app .main-board .cg-wrap')
        || document.querySelector('.round__app .cg-wrap')
        || document.querySelector('main .main-board .cg-wrap, main .analyse__board .cg-wrap')
        || document.querySelector('main .cg-wrap, .cg-wrap');
      const analysis = globalThis.site?.analysis ?? globalThis.lichess?.analysis;
      const round = globalThis.site?.round;
      const controller = analysis?.node ? analysis : round;
      const data = controller?.data;
      const step = round?.data?.steps?.find(node => node.ply === round.ply);
      const flipped = wrap?.classList.contains('orientation-black');
      const top = visibleRating(document, '.ruser-top rating');
      const bottom = visibleRating(document, '.ruser-bottom rating');
      const ratings = {white: flipped ? top : bottom, black: flipped ? bottom : top};
      for (const player of [data?.player, data?.opponent]) {
        if (player?.color === 'white' || player?.color === 'black') {
          ratings[player.color] = ratingValue(player.rating) ?? ratings[player.color];
        }
      }
      const board = wrap?.querySelector('cg-board');
      const roundVariant = [...(wrap?.closest('.round__app')?.classList ?? [])]
        .find(name => name.startsWith('variant-'))?.slice(8);
      const playerControls = wrap?.closest('.round__app.variant-standard')
        ?.querySelector('.rcontrols .ricons');
      watch(board, board);
      return {
        fen: analysis?.node?.fen ?? step?.fen ?? null,
        variant: data?.game?.variant?.key ?? roundVariant,
        initialFen: round?.data?.steps?.[0]?.fen,
        playerControls: !!playerControls,
        ratings,
        ...clocks(flipped ? "black" : "white",
          data?.player?.spectator === false ? data.player.color : undefined),
        ...readRoundMoves(),
      };
    }

    const game = chesscomBoard?.game ?? chesscomBoard?._game;
    const read = method => {
      try {
        return typeof game?.[method] === 'function' ? game[method]() : null;
      } catch {
        return null;
      }
    };
    const root = chesscomBoard.shadowRoot ?? chesscomBoard;
    watch(chesscomBoard, root);
    const headers = read('getHeaders') ?? {};
    const ratingsByPanel = side => {
      const selectors = [
        `#board-layout-player-${side}`, `.board-layout-player-${side}`,
        `.player-component.player-${side}`, `[data-cy="player-${side}"]`,
        `[data-cy="${side}-player"]`,
      ];
      const ratingSelectors = '.user-tagline-rating, .player-rating, [data-cy="player-rating"], [data-cy="user-rating"]';
      const panels = [...document.querySelectorAll(selectors.join(','))]
        .filter(el => el.getClientRects().length);
      for (const el of panels) {
        const rating = visibleRating(el, ratingSelectors);
        if (rating !== null) return rating;
      }
      return null;
    };
    const flipped = chesscomBoard.classList.contains('flipped') || !!root.querySelector('.board.flipped');
    const playingAs = read('getPlayingAs');
    const local = playingAs === 'w' || playingAs === 'white' ? 'white'
      : playingAs === 'b' || playingAs === 'black' ? 'black' : undefined;
    return {
      fen: read('getFEN'),
      variant: read('getVariant'),
      ...clocks(flipped ? "black" : "white", local),
      busy: read('isDragging') === true || read('isAnimating') === true,
      ratings: {
        white: ratingValue(headers.WhiteElo) ?? ratingsByPanel(flipped ? 'top' : 'bottom'),
        black: ratingValue(headers.BlackElo) ?? ratingsByPanel(flipped ? 'bottom' : 'top'),
      },
    };
  }

  function clearArrows() {
    if (canvas) canvas.hidden = true;
    if (rows) rows.replaceChildren();
    if (status?.textContent.startsWith('Eval ')) status.textContent = 'Updating…';
    drawingKey = undefined;
  }

  function watch(board, root) {
    if (board === boardElement) return;
    observer?.disconnect();
    boardElement = board;
    positionSample = (positionSample ?? 0) + 1;
    generation++;
    clearArrows();
    if (!board) return;
    observer = new MutationObserver(changes => {
      if (changes.some(change => {
        if (change.type === 'attributes') {
          const node = change.target;
          return node === board || node.matches('piece, .piece, .board');
        }
        return [...change.addedNodes, ...change.removedNodes].some(node =>
          node.nodeType === Node.ELEMENT_NODE &&
          (node.matches('piece, .piece') || node.querySelector('piece, .piece')));
      })) {
        positionSample++;
        wake?.();
      }
    });
    const options = {subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'style']};
    observer.observe(board, options);
    if (root !== board) observer.observe(root, options);
  }

  function mount() {
    host = document.createElement('div');
    host.style.cssText = 'all:initial;position:fixed;inset:0;z-index:2147483646;pointer-events:none';
    const shadow = host.attachShadow({mode: 'closed'});
    shadow.innerHTML = `
      <style>
        [hidden] { display: none !important; }
        canvas { position: absolute; pointer-events: none; }
        #eval-bar { position: absolute; width: 14px; pointer-events: none; }
        #eval-track { position: absolute; inset: 0; overflow: hidden; border-radius: 4px;
          background: #292722; box-shadow: 0 0 0 1px #151411cf; }
        #eval-track::after { content: ''; position: absolute; top: 50%; left: 0; right: 0;
          height: 1px; background: #89857b; }
        #eval-fill { position: absolute; inset: 0; background: #f4f0e5;
          transform: scaleY(.5); transform-origin: bottom; transition: transform 300ms ease-out; }
        #eval-bar[data-flipped="true"] #eval-fill { transform-origin: top; }
        #eval-score { position: absolute; bottom: 3px; width: 46px; text-align: center;
          box-sizing: border-box; padding: 2px 0; border: 1px solid #8e897c; border-radius: 4px;
          background: #24231f; color: #f5f1e7; font: 700 11px/1.2 system-ui, sans-serif;
          font-variant-numeric: tabular-nums; }
        #eval-bar[data-pending="true"] #eval-score { border-style: dashed; }
        section { --ink: #24231f; --surface: #302e29; --line: #45423a; --text: #f5f1e7;
          --muted: #c7c0af; --accent: #b9d38c; position: absolute;
          width: min(224px, calc(100vw - 16px)); max-height: calc(100vh - 16px); overflow: auto;
          box-sizing: border-box; color: var(--text); background: var(--ink); border: 1px solid #4a473d;
          border-radius: 12px; box-shadow: 0 12px 32px #100e0a75; font: 13px/1.35 system-ui, sans-serif;
          pointer-events: auto; }
        header { display: flex; align-items: center; justify-content: space-between; gap: 8px;
          padding: 9px 12px; background: var(--surface); border-bottom: 1px solid var(--line); }
        header strong { font-size: 14px; letter-spacing: -.015em; }
        header > div { display: flex; gap: 2px; }
        section[data-folded="true"] #details { display: none; }
        button, input { font: inherit; color: inherit; background: var(--surface); border: 1px solid var(--line);
          border-radius: 6px; }
        button { cursor: pointer; transition: background-color 140ms ease, border-color 140ms ease; }
        button:hover { background: #444137; }
        button:focus-visible, input:focus-visible, #rows > :is(div, button)[tabindex]:focus-visible {
          outline: 2px solid var(--accent); outline-offset: -2px; }
        header button { background: transparent; border: 0; color: var(--muted); padding: 3px 7px; }
        #details { padding: 11px 12px 12px; }
        #summary { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
          gap: 4px 8px; min-height: 24px; }
        #status { color: var(--muted); font-size: 12px; overflow-wrap: anywhere;
          font-variant-numeric: tabular-nums; }
        #status[data-score="true"] { color: var(--text); font-size: 16px; font-weight: 700; }
        #clock { padding: 2px 6px; border-radius: 4px; color: var(--text); background: var(--surface);
          font: 700 12px/1.4 system-ui, sans-serif; font-variant-numeric: tabular-nums; }
        #clock[data-compact="true"] { color: #231b0b; background: #f4c451; }
        #notice { margin: 4px 0 0; color: var(--accent); font-size: 12px; font-weight: 650; }
        #rows:not(:empty) { margin-top: 7px; background: var(--surface); border-radius: 7px; }
        #rows > :is(div, button) { display: grid; grid-template-columns: 15px 1fr auto; gap: 8px;
          align-items: center; padding: 6px 8px; font-variant-numeric: tabular-nums; }
        #rows > :is(div, button) + :is(div, button) { border-top: 1px solid var(--line); }
        #rows > :is(div[tabindex], button):hover, #rows > :is(div, button):focus-visible { background: #3c3a31; }
        #rows > :is(div, button) > :nth-child(2) { font-weight: 700; }
        #rows > :is(div, button) > :last-child { color: var(--muted); font-size: 12px; }
        #rows > button { width: 100%; text-align: left; border: 0; border-radius: 0; }
        #visibility { display: flex; flex-wrap: wrap; gap: 4px 8px; margin-top: 7px;
          color: var(--muted); font-size: 12px; }
        #visibility label { display: flex; align-items: center; gap: 3px; }
        .rank { text-align: center; color: #171810; border-radius: 3px; font-size: 10px; font-weight: 750; }
        #elo { border-top: 1px solid var(--line); margin-top: 11px; padding-top: 9px; }
        #elo-label { color: var(--muted); font-size: 12px; font-weight: 650; }
        #elo-sources { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; margin-top: 5px; }
        #elo-sources button { padding: 4px; font-size: 12px; }
        #elo-sources button[aria-pressed="true"] { background: #3c482c; border-color: #778e50; color: #e1efc9; }
        #elo-form { display: flex; gap: 5px; margin-top: 6px; }
        #elo-form button { padding: 3px 7px; }
        input { min-width: 0; flex: 1; padding: 3px 6px; }
        #takeover-controls { position: sticky; top: 0; background: var(--ink); }
        #takeover { display: block; width: calc(100% - 24px); margin: 0 12px; padding: 6px;
          background: #4b612f; border-color: #668244; color: #f6faed; font-weight: 700; }
        #takeover-controls:has(#takeover:not([hidden])) { padding: 8px 0; }
        #takeover:hover { background: #5c743b; }
        #takeover[data-active="true"] { background: #704333; border-color: #a36753; }
        #takeover-status { color: var(--muted); margin: 4px 12px 0; font-size: 12px; }
        #takeover-status[data-error="true"] { color: #ffad9e; }
        section[data-compact="true"] #elo { display: none; }
        @media (prefers-reduced-motion: reduce) { #eval-bar, #eval-fill, button { transition: none; } }
      </style>
      <canvas aria-hidden="true" hidden></canvas>
      <div id="eval-bar" role="img" aria-label="Evaluation pending" hidden>
        <div id="eval-track"><div id="eval-fill"></div></div>
        <div id="eval-score" aria-hidden="true">…</div>
      </div>
      <section aria-label="Stockfish overlay" hidden>
        <header><strong>Stockfish</strong><div>
          <button id="expand-panel" type="button" aria-controls="details" hidden>Expand</button>
          <button id="hide-overlay" type="button" aria-expanded="true">Hide</button>
        </div></header>
        <div id="takeover-controls">
          <button id="takeover" type="button" hidden>Take Over</button>
          <div id="takeover-status" role="status" hidden></div>
        </div>
        <div id="details">
          <div id="summary">
            <div id="status" role="status"></div>
            <div id="clock" hidden></div>
          </div>
          <div id="notice" hidden></div>
          <div id="visibility" role="group" aria-label="Show on the board">
            <label><input type="checkbox" data-setting="showEval"> Eval bar</label>
            <label><input type="checkbox" data-setting="showMoves"> Suggestions</label>
            <label><input type="checkbox" data-setting="showThreats"> Threats</label>
          </div>
          <div id="rows"></div>
          <div id="elo">
            <div id="elo-label">Elo</div>
            <div id="elo-sources" role="group" aria-labelledby="elo-label">
              <button type="button" data-source="off">Off</button>
              <button type="button" data-source="manual">Manual</button>
              <button type="button" data-source="white">White</button>
              <button type="button" data-source="black">Black</button>
            </div>
            <form id="elo-form" hidden>
              <input type="number" min="400" max="3000" step="1" required aria-label="Target Elo">
              <button type="submit">Apply</button>
            </form>
          </div>
        </div>
      </section>`;
    canvas = shadow.querySelector('canvas');
    bar = shadow.querySelector('#eval-bar');
    barFill = shadow.querySelector('#eval-fill');
    barScore = shadow.querySelector('#eval-score');
    panel = shadow.querySelector('section');
    toggle = shadow.querySelector('#hide-overlay');
    expandPanel = shadow.querySelector('#expand-panel');
    narrowExpanded = false;
    expandPanel.addEventListener('click', () => {
      narrowExpanded = !narrowExpanded;
      setFolded(!narrowExpanded);
      wake?.();
    });
    source = shadow.querySelector('#elo-sources');
    manualForm = shadow.querySelector('#elo-form');
    manual = manualForm.querySelector('input');
    visibility = shadow.querySelector('#visibility');
    status = shadow.querySelector('#status');
    rows = shadow.querySelector('#rows');
    clock = shadow.querySelector('#clock');
    notice = shadow.querySelector('#notice');
    takeover = shadow.querySelector('#takeover');
    takeoverStatus = shadow.querySelector('#takeover-status');
    takeover.addEventListener('click', () => {
      takeoverAction = takingOver || takeoverAction === 'start' ? 'stop' : 'start';
      if (takeoverAction === 'start') setTakeover(true, 'Starting takeover…');
      else takeoverStatus.textContent = 'Stopping…';
      wake?.();
    });

    function save(change) {
      settings = {...settings, ...change};
      pendingSettings = settings;
      clearArrows();
      syncControls();
      wake?.();
    }
    toggle.addEventListener('click', () => save({hidden: !settings.hidden}));
    visibility.addEventListener('change', event => {
      const input = event.target;
      save({[input.dataset.setting]: input.checked});
    });
    source.addEventListener('click', event => {
      const next = event.target.closest('button[data-source]')?.dataset.source;
      if (!next || next === settings.source) return;
      save({source: next});
      if (next === 'manual') {
        manual.focus();
        manual.select();
      }
    });
    manualForm.addEventListener('submit', event => {
      event.preventDefault();
      save({manual: manual.valueAsNumber});
    });
    manual.addEventListener('keydown', event => event.stopPropagation());
    rows.addEventListener('click', event => {
      const row = event.target.closest('button[data-move]');
      if (!row || takingOver || pendingMove) return;
      pendingMove = {uci: row.dataset.move, position: JSON.parse(lastKey)};
      clearArrows();
      wake?.();
    });
    document.documentElement.append(host);
  }

  function setFolded(folded) {
    panel.dataset.folded = String(folded);
    const label = folded ? 'Expand' : 'Collapse';
    if (expandPanel.textContent !== label) expandPanel.textContent = label;
    expandPanel.setAttribute('aria-expanded', String(!folded));
  }

  function syncControls() {
    toggle.textContent = settings.hidden ? 'Show' : 'Hide';
    toggle.setAttribute('aria-expanded', String(!settings.hidden));
    panel.querySelector('#details').hidden = settings.hidden;
    if (settings.hidden || settings.showEval === false) bar.hidden = true;
    for (const input of visibility.querySelectorAll('input')) {
      input.checked = settings[input.dataset.setting] !== false;
    }
    for (const button of source.children) {
      const pressed = String(button.dataset.source === settings.source);
      if (button.getAttribute('aria-pressed') !== pressed) button.setAttribute('aria-pressed', pressed);
    }
    manualForm.hidden = settings.source !== 'manual';
    const committed = String(settings.manual);
    if (manual.defaultValue !== committed) {
      manual.defaultValue = committed;
      manual.value = committed;
    } else if (manualForm.hidden && manual.value !== committed) {
      manual.value = committed;
    }
  }

  function addRow(rank, line, score, color, canPlay) {
    const row = document.createElement(canPlay ? 'button' : 'div');
    if (canPlay) {
      row.type = 'button';
      row.dataset.move = line.uci;
      row.setAttribute('aria-label', `Play ${line.san}, ${score}`);
    }
    const marker = document.createElement('span');
    const notation = document.createElement('span');
    const value = document.createElement('span');
    marker.className = 'rank';
    marker.style.background = color;
    if (rank === '1') marker.style.color = '#fff';
    marker.textContent = rank;
    notation.textContent = line.san;
    value.textContent = score;
    row.append(marker, notation, value);
    rows.append(row);
  }

  function arrow(ctx, uci, flipped, color, width, inset = false, outline = null) {
    function square(file, rank) {
      const col = file.charCodeAt(0) - 97;
      const row = Number(rank) - 1;
      return [(flipped ? 7 - col : col) * 100 + 50, (flipped ? row : 7 - row) * 100 + 50];
    }
    const [x, y] = square(uci[0], uci[1]);
    const [toX, toY] = square(uci[2], uci[3]);
    const dx = toX - x;
    const dy = toY - y;
    const knight = Math.min(Math.abs(dx), Math.abs(dy)) === 100
      && Math.max(Math.abs(dx), Math.abs(dy)) === 200;
    // Knight arrows follow the long leg first, then turn toward the destination.
    const elbow = knight ? (Math.abs(dx) > Math.abs(dy) ? [toX, y] : [x, toY]) : null;
    const unit = (from, to) => {
      const vx = to[0] - from[0];
      const vy = to[1] - from[1];
      const length = Math.hypot(vx, vy);
      return [vx / length, vy / length];
    };
    const origin = [x, y];
    const tip = [toX, toY];
    const first = unit(origin, elbow ?? tip);
    const last = elbow ? unit(elbow, tip) : first;
    const start = [x + first[0] * 36, y + first[1] * 36];
    const neck = [toX - last[0] * 36, toY - last[1] * 36];
    const firstNormal = [-first[1], first[0]];
    const lastNormal = [-last[1], last[0]];
    const cornerNormal = [firstNormal[0] + lastNormal[0], firstNormal[1] + lastNormal[1]];
    const offset = (point, normal, distance) => [
      point[0] + normal[0] * distance, point[1] + normal[1] * distance,
    ];

    ctx.beginPath();
    if (inset) {
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.lineJoin = 'miter';
      ctx.lineCap = 'butt';
      ctx.moveTo(...start);
      if (elbow) ctx.lineTo(...elbow);
      ctx.lineTo(neck[0] + last[0] * 6, neck[1] + last[1] * 6);
      ctx.stroke();
      return;
    }

    const half = width / 2;
    const head = width * 1.15;
    ctx.fillStyle = color;
    ctx.moveTo(...offset(start, firstNormal, half));
    if (elbow) ctx.lineTo(...offset(elbow, cornerNormal, half));
    ctx.lineTo(...offset(neck, lastNormal, half));
    ctx.lineTo(...offset(neck, lastNormal, head));
    ctx.lineTo(...tip);
    ctx.lineTo(...offset(neck, lastNormal, -head));
    ctx.lineTo(...offset(neck, lastNormal, -half));
    if (elbow) ctx.lineTo(...offset(elbow, cornerNormal, -half));
    ctx.lineTo(...offset(start, firstNormal, -half));
    ctx.closePath();
    if (outline) {
      ctx.strokeStyle = outline;
      ctx.lineWidth = 4;
      ctx.lineJoin = 'round';
      ctx.stroke();
    }
    ctx.fill();
  }

  function draw({lines, target, threat, clearBest, prediction}, flipped) {
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.save();
    ctx.scale(canvas.width / 800, canvas.height / 800);
    if (threat) {
      const [file, rank] = threat.square;
      const col = file.charCodeAt(0) - 97;
      const row = Number(rank) - 1;
      const left = (flipped ? 7 - col : col) * 100 + 5;
      const top = (flipped ? row : 7 - row) * 100 + 5;
      ctx.fillStyle = '#d679432c';
      ctx.strokeStyle = '#e39a65';
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.roundRect(left, top, 90, 90, 10);
      ctx.fill();
      ctx.stroke();
    }
    for (let rank = lines.length - 1; rank >= 0; rank--) {
      ctx.globalAlpha = rank === 0 ? 0.82 : clearBest ? 0.42 : 0.72;
      arrow(ctx, lines[rank].uci, flipped, greens[rank], rank === 0 ? 23 : 22);
    }
    if (target) {
      const overlap = lines.some(line => line.uci.slice(0, 4) === target.uci.slice(0, 4));
      ctx.globalAlpha = overlap ? .93 : .8;
      arrow(ctx, target.uci, flipped, yellow, overlap ? 8 : 23, overlap);
    }
    ctx.globalAlpha = .8;
    if (prediction?.move) arrow(ctx, prediction.move, flipped, '#5bbcf4', 17, false, '#163b58');
    if (prediction?.response) {
      const {color, width, opacity} = responseArrows[prediction.confidence];
      ctx.globalAlpha = opacity;
      arrow(ctx, prediction.response, flipped, color, width, false, '#f1dcff');
    }
    ctx.restore();
    canvas.hidden = !lines.length && !target && !threat && !prediction?.move && !prediction?.response;
  }

  function renderBar(payload, visible) {
    const [x, y, width, height] = payload.view.bounds;
    const share = payload.terminalShare ?? payload.barResult?.share;
    const barX = x >= 20 ? x - 19 : x + width + 19 <= innerWidth ? x + width + 5 : x + 4;
    const scoreX = Math.max(2, Math.min(barX - 16, innerWidth - 48));
    bar.style.left = `${barX}px`;
    bar.style.top = `${y}px`;
    bar.style.height = `${height}px`;
    barScore.style.left = `${scoreX - barX}px`;
    bar.hidden = !visible || width <= 0 || height <= 0;
    if (width > 0 && height > 0) barSeenAt = performance.now();
    bar.dataset.flipped = String(payload.view.flipped);
    bar.dataset.pending = String(share == null);
    if (barGame !== payload.barGame) {
      barGame = payload.barGame;
      barScore.textContent = '…';
      barFill.style.transform = 'scaleY(.5)';
    }
    if (share != null) {
      const terminal = payload.terminalShare;
      const score = terminal == null ? payload.barResult.score
        : terminal === 100 ? '1–0' : terminal === 0 ? '0–1' : '½–½';
      barFill.style.transform = `scaleY(${share / 100})`;
      if (barScore.textContent !== score) barScore.textContent = score;
      bar.setAttribute('aria-label', terminal == null
        ? `Evaluation from White’s perspective: ${score}` : `Final position: ${score}`);
    } else {
      bar.setAttribute('aria-label', barScore.textContent === '…' ? 'Evaluation pending'
        : `Calculating. Last evaluation from White’s perspective: ${barScore.textContent}`);
    }
  }

  function render(payload) {
    clearTimeout(timeout);
    if (!takingOver) timeout = setTimeout(remove, 6000);
    if (!payload.view) {
      if (host) {
        panel.hidden = true;
        if (performance.now() - barSeenAt > 350) bar.hidden = true;
      }
      clearArrows();
      return;
    }
    if (payload.sample !== positionSample) return;
    if (!host) mount();
    host.hidden = false;
    if (payload.evalOnly) {
      panel.hidden = true;
      canvas.hidden = true;
      renderBar(payload, true);
      return;
    }
    if (payload.takingOver && !takingOver) setTakeover(true);
    panel.hidden = false;
    settings = pendingSettings ?? payload.settings;
    syncControls();
    for (const color of ['white', 'black']) {
      const button = source.querySelector(`[data-source="${color}"]`);
      const label = color === 'white' ? 'White' : 'Black';
      const rating = payload.ratings[color];
      const text = rating ? `${label} · ${rating}` : label;
      if (button.textContent !== text) button.textContent = text;
    }

    const [x, y, width, height] = payload.view.bounds;
    const panelWidth = panel.offsetWidth;
    const rightSide = x + width + panelWidth + 12 <= innerWidth;
    const leftSide = !rightSide && x >= panelWidth + 14;
    const narrow = !rightSide && !leftSide;
    expandPanel.hidden = !narrow || settings.hidden || !!payload.compact || takingOver;
    setFolded(narrow && (takingOver || (!expandPanel.hidden && !narrowExpanded)));
    const left = rightSide ? x + width + 6 : leftSide ? x - panelWidth - 6
      : Math.max(8, x + width - panelWidth);
    panel.style.left = `${Math.min(left, innerWidth - panelWidth - 8)}px`;
    const below = y + height + 6;
    const above = y - panel.offsetHeight - 6;
    const top = narrow && below + panel.offsetHeight <= innerHeight - 8 ? Math.max(8, below)
      : narrow && above >= 8 ? above
      : Math.max(8, Math.min(narrow ? below : y, innerHeight - 140));
    panel.style.top = `${top}px`;
    panel.style.maxHeight = `${innerHeight - top - 8}px`;
    panel.dataset.compact = String(!!payload.compact);
    clock.hidden = payload.clock == null;
    clock.dataset.compact = panel.dataset.compact;
    if (!clock.hidden) {
      const seconds = Math.ceil(payload.clock);
      const text = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
      if (clock.textContent !== text) clock.textContent = text;
      const opponent = payload.opponentClock;
      clock.title = [opponent == null ? '' : `Opponent: ${Math.ceil(opponent)}s`,
        payload.increment == null ? '' : `Increment: ${payload.increment}s`,
        payload.running ? `${payload.running} clock running` : ''].filter(Boolean).join(' · ');
    }
    takeover.hidden = !payload.offerTakeover && !takingOver;
    if (!takingOver) {
      const message = payload.takeoverMessage || '';
      if (takeoverStatus.textContent !== message) takeoverStatus.textContent = message;
      takeoverStatus.hidden = !payload.takeoverMessage;
      takeoverStatus.dataset.error = String(!!payload.takeoverFailed);
    }
    const current = !pendingSettings;
    const nextStatus = current ? payload.status || `Eval ${payload.result.score ?? payload.result.lines[0].score}` : 'Updating…';
    const ratingStatus = ['white', 'black'].includes(settings.source) && !payload.elo
      ? ' · Elo unavailable' : '';
    const label = nextStatus + ratingStatus;
    if (status.textContent !== label) status.textContent = label;
    status.dataset.score = String(current && !!payload.result?.lines.length);
    canvas.style.cssText = `left:${x}px;top:${y}px;width:${width}px;height:${height}px`;

    let result = !settings.hidden && current ? payload.result : null;
    const positionKey = JSON.stringify(payload.positionKey);
    if (positionKey !== lastKey) {
      lastKey = positionKey;
      ranks = [];
    }
    let message = '';
    if (result?.lines.length) {
      const [best, second, third] = result.lines;
      const close = line => best.cp != null && line?.cp != null && best.cp - line.cp <= 15;
      const clearBest = result.complete && second &&
        (best.mate > 0 && !(second.mate > 0) || best.cp != null && second.cp != null && best.cp - second.cp >= 100);
      if (result.forced) message = 'Only legal move';
      else if (!payload.compact && clearBest) message = 'Clear best move';
      else if (!payload.compact && result.complete && close(second) && close(third)) message = '3 good options';
      const lines = [...result.lines];
      const previousRank = line => ranks.indexOf(line.uci) < 0 ? Infinity : ranks.indexOf(line.uci);
      for (let i = 0; i < lines.length;) {
        let end = i + 1;
        const anchor = lines[i].cp;
        while (end < lines.length && anchor != null && lines[end].cp != null && anchor - lines[end].cp <= 15) end++;
        lines.splice(i, end - i, ...lines.slice(i, end).sort((a, b) => previousRank(a) - previousRank(b)));
        i = end;
      }
      ranks = lines.map(line => line.uci);
      result = {...result, clearBest, lines: payload.compact ? [best] : lines,
        target: payload.compact ? null : result.target};
      if (settings.showThreats === false) result.threat = null;
      if (result.threat && (!payload.compact || result.threat.label.startsWith('Mate'))) {
        message = [message, result.threat.label].filter(Boolean).join(' · ');
      } else if (payload.compact) {
        result.threat = null;
      }
    }
    if (result && payload.opponentTurn) {
      const prediction = result.prediction;
      result = {...result, lines: [], target: null, threat: null, prediction: prediction && {
        confidence: prediction.confidence,
        move: settings.showThreats === false ? null : prediction.move,
        response: settings.showMoves === false ? null : prediction.response,
      }};
      const {move, response, confidence} = result.prediction ?? {};
      message = move || response ? `Opponent prediction: ${confidence} confidence` : '';
    } else if (result && settings.showMoves === false) {
      result = {...result, lines: [], target: null};
      message = result.threat?.label ?? '';
    }
    notice.hidden = !message;
    if (notice.textContent !== message) notice.textContent = message;
    renderBar(payload, !settings.hidden && settings.showEval !== false);
    const key = JSON.stringify([result, payload.canPlay, payload.view.flipped, width, height, devicePixelRatio]);
    if (drawingKey !== key) {
      drawingKey = key;
      rows.replaceChildren();
      if (result) {
        canvas.width = Math.max(1, Math.round(width * devicePixelRatio));
        canvas.height = Math.max(1, Math.round(height * devicePixelRatio));
          repaint = () => draw(result, payload.view.flipped);
        repaint();
        result.lines.forEach((line, i) => addRow(String(i + 1), line, line.score, greens[i], payload.canPlay));
        if (result.target) {
          addRow('★', result.target, `${result.target.elo} Elo`, yellow, payload.canPlay);
        }
      } else {
        repaint = null;
        canvas.hidden = true;
      }
    }
  }

  function setTakeover(active, label) {
    takingOver = active;
    if (active) clearTimeout(timeout);
    if (!host) return;
    takeover.dataset.active = String(active);
    takeover.textContent = active ? 'Stop' : 'Take Over';
    takeoverStatus.textContent = label || (active ? 'Stockfish playing' : '');
    takeoverStatus.hidden = !active;
  }

  function remove() {
    clearTimeout(timeout);
    observer?.disconnect();
    boardElement = undefined;
    host?.remove();
    host = undefined;
    drawingKey = undefined;
    pendingSettings = undefined;
    pendingMove = undefined;
    if (globalThis.__stockfishPlayerOverlay?.remove === remove) {
      delete globalThis.__stockfishPlayerOverlay;
    }
  }

  globalThis.__stockfishPlayerOverlay = {
    position(board) {
      const info = position(board);
      return {...info, sample: positionSample, generation};
    },
    takeControls(active) {
      const update = pendingSettings;
      pendingSettings = undefined;
      const action = active ? null : takeoverAction;
      if (!active) takeoverAction = null;
      if (action === 'stop' && takingOver) setTakeover(false);
      const move = active ? null : pendingMove;
      pendingMove = undefined;
      return {settings: update, action, move};
    },
    waitForChange(ms) {
      return new Promise(resolve => {
        const finish = () => {
          clearTimeout(timer);
          wake = null;
          resolve();
        };
        const timer = setTimeout(finish, ms);
        wake = finish;
      });
    },
    resetDisplay() {
      clearArrows();
      lastKey = null;
      ranks = [];
    },
    setTakeover,
    takeoverStopped() {
      return takeoverAction === 'stop';
    },
    render,
    remove,
  };
})();
