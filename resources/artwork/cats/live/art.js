/* Yukibot's resident cat. The artwork is local SVG geometry in cat-sized units. */
(function (root, factory) {
  const art = factory();
  if (typeof module === 'object' && module.exports) module.exports = art;
  else root.YukibotCatArt = art;
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';
  const C = {
    coat: '#242232',
    crown: '#332f49',
    chin: '#302c40',
    edge: '#bdabfc',
    ear: '#a590dc',
    white: '#faf9ff',
    sock: '#f3efff',
    toe: '#a592d3',
    nose: '#e6b9f5',
    whisk: '#b9a8ec',
    dark: '#29233e',
    pink: '#ff9ec5',
    rose: '#ff959f',
    red: '#aa475f',
    gold: '#ffcb6a',
    mint: '#74e5c0',
    teal: '#31866f',
  };
  const {
    coat,
    crown,
    chin,
    edge,
    ear,
    white,
    sock,
    toe,
    nose,
    whisk,
    pink,
    rose,
    red,
    gold,
    mint,
    teal,
  } = C;
  const n = (x) => Math.round(x * 100) / 100;
  const at = (x = 0, y = 0, deg = 0, k = 1) =>
    'translate(' +
    n(x) +
    ' ' +
    n(y) +
    ')' +
    (deg ? ' rotate(' + n(deg) + ')' : '') +
    (k !== 1 ? ' scale(' + n(k) + ')' : '');
  const group = (name, tf, contents) =>
    '<g' +
    (name ? ' data-part="' + name + '"' : '') +
    (tf ? ' transform="' + tf + '"' : '') +
    '>' +
    contents +
    '</g>';
  const put = (x, y, contents, deg = 0, k = 1, name = '') =>
    group(name, at(x, y, deg, k), contents);
  const attrs = (f, s, w = 3) =>
    ' fill="' + (f || 'none') + '"' + (s ? ' stroke="' + s + '" stroke-width="' + n(w) + '"' : '');
  const path = (d, f, s, w) => '<path d="' + d + '"' + attrs(f, s, w) + '/>';
  const line = (d, s, w) => path(d, null, s, w);
  const oval = (x, y, rx, ry, f, s, w) =>
    '<ellipse cx="' +
    n(x) +
    '" cy="' +
    n(y) +
    '" rx="' +
    n(rx) +
    '" ry="' +
    n(ry) +
    '"' +
    attrs(f, s, w) +
    '/>';
  const dot = (x, y, r, f) =>
    '<circle cx="' + n(x) + '" cy="' + n(y) + '" r="' + n(r) + '" fill="' + f + '"/>';
  const rect = (x, y, w, h, r, f, s, b) =>
    '<rect x="' +
    n(x) +
    '" y="' +
    n(y) +
    '" width="' +
    n(w) +
    '" height="' +
    n(h) +
    '" rx="' +
    n(r) +
    '"' +
    attrs(f, s, b) +
    '/>';
  const star = (x, y, size = 13, color = edge, deg = 0) =>
    put(
      x,
      y,
      path('M0-13 4-4.4 13-3 6.4 3.5 8 12 0 7.7-8 12-6.4 3.5-13-3-4-4.4Z', color, color, 2),
      deg,
      size / 13,
      'star',
    );
  const light = (x, y, k, color = gold) =>
    put(
      x,
      y,
      path('M0-11 Q2-2 9 0 Q2 2 0 11 Q-2 2-9 0 Q-2-2 0-11Z', color, color, 1.3),
      0,
      k,
      'glint',
    );
  const heart = (x, y, k = 1, deg = 0) =>
    put(x, y, path('M0 9 C-24-5-8-17 0-8 C8-17 24-5 0 9Z', pink), deg, k, 'heart');
  function helmet(slide = 0) {
    return put(
      4 - 13 * slide,
      -69 + 12 * slide,
      path('M-29 1 Q-29-25 0-26 Q28-26 29 1Z', '#ffbd55', '#85533f', 2.8) +
        line('M-19-7-16-15 M19-7 16-15', '#d7863d', 3) +
        rect(-8, -28, 16, 25, 4, '#ffd578', '#d28a3e', 2.2) +
        rect(-35, -5, 70, 10, 5, '#ffcd66', '#895440', 2.6) +
        star(0, -16, 6.3, '#79598d', -4),
      3.5 - 21 * slide,
      1,
      'hard-hat',
    );
  }
  function paw(x, y, angle = 0, scale = 1, pads = false) {
    const fur = path('M-13-1 C-13-18 13-17 13-1 V4 C13 18-13 18-13 4Z', sock, '#ab97e5', 3.2);
    const beans =
      oval(0, 4, 6.6, 5.4, '#db83ac') +
      dot(-7.4, -2.9, 2.3, '#db83ac') +
      dot(0, -6.6, 2.5, '#db83ac') +
      dot(7.4, -2.9, 2.3, '#db83ac');
    return put(
      x,
      y,
      fur + (pads ? beans : line('M-4 13l.2-5 M4 13l-.4-5', toe, 2.45)),
      angle,
      scale,
      pads ? 'paw-pads' : 'paw',
    );
  }
  function arm(d, w = 18) {
    return group('foreleg', '', line(d, edge, w + 7) + line(d, coat, w));
  }
  function eye(kind, side) {
    switch (kind) {
      case 'sleep':
        return line('M-7 0Q0 6 7 0', white, 3.8);
      case 'happy':
        return line('M-7 1Q0-8 7 1', white, 3.9);
      case 'wink':
        return line('M-7-3 5 0-6 4', white, 3.6);
      case 'flat':
        return path('M-7-1H7 Q6 7 0 7 Q-6 7-7-1Z', white) + line('M-8-1H8', white, 2.1);
      case 'half':
        return path(
          side > 0
            ? 'M-6-5 6-3.7 Q7 6.8 0 6.8 Q-6 6.8-6-5Z'
            : 'M-6-3 6-1 Q6 6.8 0 6.8 Q-6 6.8-6-3Z',
          white,
        );
      case 'squint':
        return line('M-6 0Q0 2 6 0', white, 3);
      case 'huge':
        return oval(0, 0, 7.3, 8.6, white);
      case 'worried':
        return (
          oval(0, 1, 5.5, 6.8, white) +
          line(side < 0 ? 'M-7-11Q0-11 4-16' : 'M7-11Q0-11-4-16', whisk, 2.9)
        );
      case 'closed':
        return line('M-6 0H6', white, 3.2);
      default:
        return oval(0, 0, 5.95, 7.1, white);
    }
  }
  function mouth(kind) {
    if (kind === 'hidden') return '';
    if (kind === 'o') return oval(0, -14, 3.6, 4.3, white);
    if (kind === 'sad') return line('M-5-13Q0-19 5-13', white, 3.1);
    if (kind === 'sleep') return line('M-5-16Q0-12 5-16', white, 3.1);
    if (kind === 'flat') return line('M-5-15H5', white, 3.1);
    if (kind === 'blep')
      return (
        path('M-5-15V-10 Q0 0 5-10V-15Z', pink) + line('M-8-16Q-4-13 0-17Q4-13 8-16', white, 2.7)
      );
    return line('M-9-17Q-6-11.5 0-17Q6-11 10-19', white, 3);
  }
  // The origin is the centre of the sill. Ears, cheeks, face and paws stay independent.
  function head(o = {}) {
    const {
      x = 0,
      y = 0,
      tilt = 0,
      size = 1,
      eyes = 'half',
      other = eyes,
      mood = 'smile',
      look = 0,
      down = 0,
      sleep = 0,
      earL = 0,
      earR = 0,
      hat = false,
      crooked = 0,
      cheeks = false,
      soot = false,
      compact = false,
      blink = 0,
    } = o;
    const lx = n(-46 - 5 * sleep - 17 * earL),
      ly = n(-91 + 7 * sleep + 19 * earL);
    const rx = n(47 + 4 * sleep + 16 * earR),
      ry = n(-94 + 7 * sleep + 21 * earR);
    const top =
      'M-50-49Q' +
      n(lx - 6) +
      ' ' +
      n(ly - 8) +
      ' ' +
      n(lx + 3) +
      ' ' +
      ly +
      ' Q' +
      n(lx + 10) +
      ' ' +
      n(ly + 2) +
      '-22-69 Q-14-71-8-71 Q-11-75-10-77 Q-4-76 0-72 Q6-78 10-77 L8-71 Q14-71 22-69 Q' +
      n(rx - 9) +
      ' ' +
      n(ry + 4) +
      ' ' +
      n(rx - 3) +
      ' ' +
      ry +
      ' Q' +
      n(rx + 5) +
      ' ' +
      n(ry - 5) +
      ' 50-48';
    const jaw = 'C63-25 58-4 36 3Q0 14-36 3C-58-4-63-26-50-49Z';
    let h = path(top + jaw, coat);
    if (!compact) {
      h += path(top + ' Q35-69 10-66 Q-3-55-20-62 Q-36-73-50-49Z', crown);
      h += path('M-48-5 Q-34-5-20-16 Q-9-23-1-19 Q11-24 24-15 Q36-8 47-4 C26 11-28 12-48-5Z', chin);
    }
    h += path(
      'M-43-59 Q' +
        n(lx + 2) +
        ' ' +
        n(ly + 4) +
        ' ' +
        n(lx + 9) +
        ' ' +
        n(ly + 12) +
        ' L-30-68 Q-39-65-43-59Z M43-59 Q' +
        n(rx - 1) +
        ' ' +
        n(ry + 4) +
        ' ' +
        n(rx - 9) +
        ' ' +
        n(ry + 12) +
        ' L30-68 Q38-65 43-59Z',
      ear,
    );
    h += line(top + jaw, edge, compact ? 6.3 : 4.1);
    const whiskers = compact
      ? 'M38-23 64-25 M38-14 62-10'
      : 'M38-24 50-25 M37-17 50-14 M55-25.4 69-27 M55-13 67-10';
    for (const side of [-1, 1])
      h += group('whiskers', 'scale(' + side + ' 1)', line(whiskers, whisk, compact ? 4.6 : 2.9));
    if (soot)
      h +=
        path('M-42-48l8-9 3 5 10-5-1 10-10-1-7 5Z M24-14l4-7 11 5-1 8-9-5Z', '#141321') +
        line('M-36-48l5-4m0 6 6-4', '#6e6785', 2.1);
    let face = '';
    if (cheeks) for (const k of [-1, 1]) face += oval(28 * k, -23, 6.5, 3.2, '#df94b5');
    for (const k of [-1, 1]) {
      const what = k === 1 ? other : eyes;
      const scaleY = 1 - 0.9 * blink;
      face += put(
        k * 20,
        -34,
        group('lid', 'scale(1 ' + n(scaleY) + ')', eye(what, k)),
        0,
        compact ? 1.28 : 1,
        'eye',
      );
    }
    face += path('M-4.8-25Q-5.1-26-3.6-26H3.6Q5.1-26 4.8-25L1.3-21.3Q0-20-1.3-21.3Z', nose);
    face += mouth(mood);
    h += put(look, down, face, 0, 1, 'expression');
    if (hat) h += helmet(crooked);
    return put(x, y, h, tilt, size, 'head');
  }
  function cable(d, w = 5.4) {
    return group('cable', '', line(d, '#514062', w + 3.4) + line(d, '#ad98e6', w));
  }
  function connector(x, y, kind, online = false, degrees = 0, scale = 1) {
    const housing = online ? mint : rose,
      shade = online ? teal : red,
      rim = '#4d385a';
    let a = '';
    if (kind === 'plug') {
      if (!online)
        for (const k of [-6, 6]) a += rect(8, k - 2.6, 20, 5.2, 1.8, '#e3dff3', rim, 1.75);
      a +=
        rect(-20, -7, 16, 14, 3, '#b69ede', rim, 2.5) +
        rect(-13, -14, 26, 28, 5, housing, rim, 2.8) +
        line('M6-9V9M-6-6V6', shade, 2.4);
    } else {
      a +=
        rect(13, -8, 21, 16, 4, '#ad98e6', rim, 2.6) +
        rect(0, -14, 24, 28, 5, housing, rim, 2.8) +
        line('M1-11V11', rim, 4) +
        line('M16-7V7M28-4V4', shade, 2.3);
    }
    return put(x, y, a, degrees, scale, kind);
  }
  const marks = (x, y, angle = 0, s = 1, color = rose) =>
    put(x, y, line('M-6-5l-4-7 M2-6l2-10 M9-5l5-5', color, 3.1), angle, s, 'rays');
  const alert = (x, y, s = 1, r = 10, color = rose) =>
    put(x, y, line('M0-15V1', color, 6.2) + dot(0, 11, 3.6, color), r, s, 'surprise');
  // A nested viewport crops the part behind the ledge, with no document-wide clip IDs.
  const behind = (w, h, a) =>
    '<svg x="0" y="0" width="' +
    w +
    '" height="' +
    h +
    '" viewBox="0 0 ' +
    w +
    ' ' +
    h +
    '" overflow="hidden">' +
    put(w / 2, h, a) +
    '</svg>';
  function perch(p = {}) {
    const {
      sleep = 0,
      look = 0,
      pat = 0,
      swat = 0,
      missing = false,
      peek = false,
      blink = 0,
      twitch = 0,
      bounce = 0,
      shift = 0,
    } = p;
    const shut = sleep > 0.56 || missing;
    const eyes = pat > 0.25 ? 'happy' : shut ? 'sleep' : look > 0.4 ? 'open' : 'half';
    let scene = missing
      ? ''
      : star(
          88 - shift * 38 + 6 * swat,
          -13 + shift * 29 - 19 * bounce - 9 * swat,
          12.5,
          '#c5adff',
          9 - 20 * look + 55 * swat,
        );
    scene += head({
      x: 3 * look,
      y: 8 * sleep - 1.6 * pat,
      tilt: -3 * sleep + 4 * look - 7 * pat,
      look: 4 * look,
      down: 1.4 * sleep + 2 * look,
      eyes,
      other: peek ? 'half' : eyes,
      sleep,
      blink,
      earR: twitch,
      cheeks: pat > 0.28,
      mood: shut && pat < 0.3 ? 'sleep' : 'smile',
    });
    if (pat > 0.18) scene += heart(4, -95 - 13 * pat, pat * 0.92, 8);
    let a = behind(240, 132, scene);
    const x = n(36 + 46 * swat),
      y = n(1 - 18 * swat);
    if (swat > 0.01) a += put(120, 132, arm('M36 0Q' + n(x - 11) + ' 2 ' + x + ' ' + y));
    a += paw(83, 132, -4) + paw(120 + x, 132 + y, 4 + 31 * swat);
    return a;
  }
  function connection(p = {}) {
    const {
      awake = 0,
      lean = 0,
      tilt = 0,
      look = 0,
      peek = false,
      hat = false,
      slip = 0,
      grip = 0,
      push = 0,
      lift = 0,
      alarm = false,
      smug = false,
      pet = false,
      bonk = false,
      twitch = 0,
      blink = 0,
      spark = false,
      online = push >= 0.995,
    } = p;
    const x = n(47 + 41 * push),
      y = n(-9 - 3 * push - 12 * lift),
      angle = -18 * (1 - push) - 7 * lift;
    const ex = n(x - 17 * Math.cos((angle * Math.PI) / 180)),
      ey = n(y - 17 * Math.sin((angle * Math.PI) / 180));
    const px = n(3 + (ex - 3) * grip),
      py = n(1 + (ey + 2) * grip);
    const eyes = pet
      ? 'happy'
      : alarm
        ? 'huge'
        : awake < 0.52
          ? 'sleep'
          : smug && spark
            ? 'happy'
            : online && look < 0.2
              ? 'half'
              : 'open';
    let back =
      cable('M130-12C150-13 158-13 159 5') +
      cable(
        'M-151 7C-155-15-153-31-134-31C-114-31-120-11-132-14C-149-18-140-41-119-22Q-104-6-86-4',
      );
    back += head({
      x: -33 + 13 * lean,
      y: 7.2 - 8.2 * awake - (alarm ? 3 : 0),
      tilt: -3 * (1 - awake) + tilt,
      look: look * 5,
      down: 2 * look + 1.2 * (1 - awake),
      sleep: 1 - awake,
      earR: twitch,
      hat,
      crooked: slip,
      blink,
      eyes,
      other: peek ? 'half' : eyes,
      cheeks: pet || spark,
      mood: alarm ? 'o' : online || smug || pet ? 'smile' : grip > 0.25 ? 'sad' : 'sleep',
    });
    if (alarm) back += alert(35, -77, 0.83, 16, gold);
    if (pet) back += heart(-33, -110, 0.95, 10);
    if (spark) back += star(96, -38, 9, gold, 10) + light(116, -48, 0.62, edge);
    let front =
      grip > 0.005
        ? arm('M' + n(2 + 9 * lean) + ' 0 Q' + n(px - 11) + ' 2 ' + px + ' ' + py, 17)
        : '';
    front += cable(
      'M-86-4 C-66-3-48 16-22 8 C0 2 ' + n(ex - 18) + ' ' + n(ey + 6) + ' ' + ex + ' ' + ey,
    );
    front += connector(x, y, 'plug', online, angle) + connector(102, -12, 'socket', online);
    if (push < 0.15 && grip < 0.09) front += marks(88, -22);
    if (bonk) front += marks(100, -30, 9, 1, gold);
    front += paw(-70, 0, -4) + paw(px, py, 4 + 18 * grip);
    return behind(360, 150, back) + put(180, 150, front);
  }
  function svg(width, height, body, klass = 'mod-status-figure-svg', style = '') {
    return (
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' +
      width +
      ' ' +
      height +
      '" aria-hidden="true" class="' +
      klass +
      '">' +
      style +
      '<g stroke-linecap="round" stroke-linejoin="round">' +
      body +
      '</g></svg>'
    );
  }
  return {
    C,
    n,
    at,
    group,
    put,
    path,
    line,
    oval,
    dot,
    rect,
    star,
    light,
    heart,
    helmet,
    paw,
    arm,
    head,
    cable,
    connector,
    marks,
    alert,
    perch,
    connection,
    svg,
  };
});
