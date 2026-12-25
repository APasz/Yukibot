/* Rebuild all SVGs with Node.js. No packages or network access required. */
'use strict';
const fs = require('node:fs'),
  file = require('node:path');
const A = require('../live/art.js');
const {
  C,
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
} = A;
const { coat, crown, edge, ear, white, whisk, rose, gold, mint, teal } = C;
const root = file.join(__dirname, '..');
const index = [];
function save(folder, name, label, source) {
  const dest = file.join(root, folder);
  fs.mkdirSync(dest, { recursive: true });
  // Inkscape and browsers apply nested viewport clipping differently. Use a
  // named, per-asset rim for the static files and native viewports for live scenes.
  let rim = 0;
  source = source.replace(
    /<svg x="0" y="0" width="(\d+)" height="(\d+)"[^>]*>([\s\S]*?)<\/svg>/g,
    (_, w, h, body) => {
      const id = 'yk-' + folder + '-' + name + '-rim-' + ++rim;
      return (
        '<defs><clipPath id="' +
        id +
        '"><rect width="' +
        w +
        '" height="' +
        h +
        '"/></clipPath></defs><g clip-path="url(#' +
        id +
        ')">' +
        body +
        '</g>'
      );
    },
  );
  let depth = 0;
  const pretty =
    source
      .replace(/></g, '>\n<')
      .split('\n')
      .map((s) => {
        if (s.startsWith('</')) depth--;
        const pad = '  '.repeat(depth);
        if (s.startsWith('<') && !s.startsWith('</') && !s.endsWith('/>') && !s.includes('</'))
          depth++;
        return pad + s;
      })
      .join('\n') + '\n';
  fs.writeFileSync(file.join(dest, name + '.svg'), pretty);
  index.push({ folder, name, label });
}
function square(name, label, content, folder = 'states') {
  save(folder, name, label, svg(80, 80, put(40, 40, content, 0, 0.5, 'illustration')));
}
const page = (name, label, content) => square(name, label, content, 'pages');
const ground = (x = 0, y = 60, rx = 51) =>
  oval(x, y, rx, 5.4, '#8271bc').replace('/>', ' opacity=".2"/>');
const zed = (x, y, s = 1, angle = 0) =>
  put(x, y, line('M-7 -7 H7 L-7 7 H7', edge, 3.9), angle, s, 'snore');
function about(variant = 0) {
  const tail = group(
    'tail',
    '',
    arm('M11 52 Q61 63 53 28Q50 18 57 10', 15) + line('M53 28 Q50 18 57 10', ear, 14),
  );
  const body =
    path('M-32 7 C-41 25-45 51-36 58 Q-11 66 19 58 Q32 48 15 6Z', coat, edge, 4.2) +
    path('M-28 23 Q-5 31 10 21 Q9 37-9 42 Q-24 37-28 23Z', crown) +
    line('M-22 38V51M3 37l1 14', whisk, 3.5);
  return (
    ground(-6, 66, 56) +
    tail +
    group('body', '', body) +
    paw(-23, 56, -4, 0.83) +
    paw(6, 56, 3, 0.83) +
    head({
      x: -9,
      y: 15,
      tilt: -4,
      size: 0.84,
      eyes: 'open',
      other: variant ? 'wink' : 'half',
      mood: 'smile',
    }) +
    arm('M-33 36 Q-48 32-50 16', 12) +
    paw(-52 + variant * 3, 10 - variant * 4, -21 + variant * 37, 1.05, true) +
    star(54, -46, 13, edge, 8) +
    light(59, -20, 0.51, gold)
  );
}
function lock() {
  return (
    line('M-15 2V-8A15 15 0 0 1 15-8V2', '#664431', 11) +
    line('M-15 2V-8A15 15 0 0 1 15-8V2', '#ffdc92', 6.5) +
    rect(-26, -3, 52, 36, 8, gold, '#795037', 3.8) +
    dot(0, 10, 5.3, '#5d412f') +
    line('M0 11V21', '#5d412f', 5)
  );
}
function access() {
  return (
    ground(0, 65) +
    arm('M-32 14L-27 49M32 14L27 49', 13) +
    head({ y: 23, eyes: 'flat', mood: 'flat', earL: 0.37, earR: 0.18, down: -3 }) +
    put(0, 37, lock(), 0, 0.88, 'lock') +
    paw(-26, 50, -21, 1.02) +
    paw(26, 50, 21, 1.02)
  );
}
function pageMissing() {
  const sheet =
    path('M-28-31H9L28-12V31H-28Z', '#f6ebfe', '#9f89d4', 3.6) +
    path('M9-31V-12H28Z', '#c7b6f3', '#9f89d4', 3.4) +
    line('M-12-6 C-12-18 9-18 9-6 C9 1 -2 1 -2 8', '#944562', 5.9) +
    dot(-2, 18, 3.1, '#944562');
  return (
    ground(1, 67) +
    head({
      x: -3,
      y: 21,
      tilt: -10,
      earL: 0.25,
      earR: 0.25,
      eyes: 'open',
      look: 4,
      down: 2,
      mood: 'hidden',
    }) +
    put(10, 36, sheet, 9, 0.94, 'missing-page') +
    paw(-16, 42, -18, 0.97) +
    paw(37, 49, 24, 0.96)
  );
}
function chat() {
  const bubble =
    path(
      'M-26-24H24Q33-24 33-15V8Q33 17 24 17H7L-9 29V17H-24Q-33 17-33 8V-15Q-33-24-26-24Z',
      '#532e47',
      rose,
      4.4,
    ) +
    line('M-17-9H-4M5-9H17M-17 3H-10M-2 3H12', '#eeabb9', 3.8) +
    line('M15-21-16 14', '#532e47', 10) +
    line('M15-21-16 14', rose, 5.5);
  return (
    ground(1, 61) +
    head({ x: -4, y: 24, tilt: 4, eyes: 'worried', mood: 'sad', earL: 0.79, earR: 0.64, look: 2 }) +
    put(12, 39, bubble, -4, 0.96, 'muted-chat') +
    paw(-30, 43, -10, 1) +
    paw(45, 48, 19, 0.95)
  );
}
function generic() {
  const smoke =
    path(
      'M-39-36Q-57-45-46-55Q-48-65-37-66Q-33-76-22-68Q-12-67-16-57Q-9-45-25-47Q-36-49-33-39Z',
      '#8980a6',
    ) +
    dot(-6, -63, 4.7, '#afa3cb') +
    dot(-16, -43, 3.4, '#b6accd');
  return (
    ground(1, 62, 44) +
    smoke +
    head({ x: -4, y: 46, tilt: -5, eyes: 'huge', earL: 0.24, earR: 0.63, mood: 'o', soot: true }) +
    paw(-35, 49, -16, 0.94) +
    paw(35, 49, 11, 0.94) +
    alert(57, -45, 1.23, 12) +
    line('M67-45l6-4', rose, 4.2)
  );
}
// In the square version, the cable runs across the paws and the two ends meet in front.
function tinyCable(mode) {
  const trying = mode === 'repair' || mode === 'reach',
    reaching = mode === 'reach',
    caught = mode === 'caught',
    online = mode === 'online';
  const body = head({
    y: 30,
    tilt: trying ? 5 : caught ? -4 : -2,
    sleep: trying || online ? 0 : 1,
    eyes: trying ? 'open' : online ? 'happy' : 'sleep',
    other: caught || mode === 'peek' ? 'half' : trying ? 'open' : online ? 'happy' : 'sleep',
    look: trying ? 4 : 0,
    down: trying ? 3 : 0,
    mood: trying ? 'sad' : online ? 'smile' : 'sleep',
    hat: trying || caught,
    crooked: caught ? 1 : 0,
    cheeks: online,
  });
  const plugX = online ? -6 : trying ? (reaching ? -21 : -15) : -28,
    plugY = trying ? (reaching ? 49 : 41) : 52;
  return (
    ground(0, 67, 58) +
    body +
    cable('M-38 32 Q-71 14-65 45 Q-59 57 ' + (plugX - 10) + ' ' + plugY, 6) +
    cable('M36 52 Q68 54 67 38 Q65 22 46 29', 6) +
    connector(plugX, plugY, 'plug', online, online ? 0 : trying ? -9 : -13, 0.93) +
    connector(online ? 6 : 13, 52, 'socket', online, 2, 0.93) +
    (online ? light(10, 31, 0.78, mint) : marks(7, 39, 0, 0.77, trying ? gold : rose)) +
    paw(46, 29, 19, 0.91) +
    paw(
      trying ? (reaching ? -38 : -32) : -47,
      trying ? (reaching ? 42 : 38) : 31,
      trying ? 21 : -18,
      0.9,
    )
  );
}
page('about', 'About', about());
page('access_denied', 'Access denied', access());
page('chat_unavailable', 'Chat unavailable', chat());
page('generic_error', 'Something broke', generic());
page('page_unavailable', 'Page unavailable', pageMissing());
page('framework_error', 'Framework error', tinyCable('offline'));
square('framework_repair', 'Attempting repairs', tinyCable('repair'));
square('framework_caught', 'Caught in the act', tinyCable('caught'));
square('framework_online', 'Back online', tinyCable('online'));
square(
  'maintenance',
  'Maintenance',
  ground(0, 61, 49) +
    head({ y: 37, hat: true, tilt: -3, eyes: 'half', mood: 'smile' }) +
    put(
      21,
      42,
      path(
        'M-6 25V-6Q-21-16-9-28V-16L0-11 9-16V-28Q21-16 6-6V25Q0 32-6 25Z',
        '#c2cae3',
        '#5e5880',
        3,
      ) + dot(0, 21, 3.2, '#5e5880'),
      32,
      1.09,
      'spanner',
    ) +
    paw(14, 53, 16, 0.92) +
    paw(-33, 42, -9, 1.03),
);
function badge(kind) {
  if (kind === 'warning')
    return put(
      0,
      40,
      path('M-6-22Q0-32 6-22L31 18Q36 27 26 27H-26Q-36 27-31 18Z', gold, '#795037', 3.3) +
        line('M0-8V6', '#563b33', 6) +
        dot(0, 16, 3.5, '#563b33'),
      0,
      0.99,
      'warning',
    );
  return put(
    0,
    40,
    oval(0, 0, 26, 26, mint, teal, 3.8) + line('M-13 0-4 10 14-10', '#164c46', 6.2),
    0,
    1,
    'tick',
  );
}
square(
  'success',
  'Success',
  ground(0, 65) +
    head({ y: 27, eyes: 'happy', cheeks: true, tilt: -3 }) +
    badge('success') +
    paw(-28, 44, -24) +
    paw(28, 44, 24) +
    light(62, -40, 0.94, mint) +
    light(-64, -31, 0.6, gold),
);
square(
  'warning',
  'Warning',
  ground(0, 66) +
    arm('M-32 13L-31 47M32 13L31 47', 14) +
    head({ y: 21, earL: 0.83, earR: 0.76, eyes: 'open', mood: 'o', tilt: 6 }) +
    badge('warning') +
    paw(-31, 48, -17) +
    paw(31, 48, 19),
);
function cardboard() {
  const box = path('M-56 14-40-12H40L56 14V51L0 68-56 51Z', '#9d5f48', '#704342', 3.6);
  const front =
    path('M-56 10 0 20 56 10V52L0 69-56 52Z', '#e8aa68', '#764845', 3.5) +
    path('M0 20 56 10V52L0 69Z', '#cd8554', '#764845', 2.9) +
    path('M-56 10 0 20-13 40-69 27Z M0 20 56 10 68 28 14 40Z', '#ffd295', '#885449', 3.3);
  return (
    ground(0, 68, 40) +
    box +
    head({ y: 16, size: 0.8, tilt: 4, eyes: 'open', look: -3, down: 3 }) +
    front +
    paw(-34, 15, -5, 0.83) +
    paw(27, 17, 6, 0.83)
  );
}
square('no_results', 'Nothing here', cardboard());
square(
  'resting',
  'All quiet',
  ground(1, 54, 62) +
    path('M-30 40Q-37-10 12-8 C69-11 81 47 46 53H-14Z', coat, edge, 4.2) +
    head({ x: -14, y: 35, size: 0.85, sleep: 1, eyes: 'sleep', tilt: -6, mood: 'sleep' }) +
    paw(-43, 44, 1, 0.87) +
    arm('M54 24Q66 53 29 49L-14 47', 16) +
    line('M-14 47 0 48', ear, 15) +
    zed(40, -27, 0.74, 10) +
    zed(54, -49, 1, -9),
);
square(
  'love',
  'Pats appreciated',
  ground(0, 61) +
    head({ y: 40, tilt: -7, eyes: 'happy', cheeks: true }) +
    paw(-35, 44, -9) +
    paw(35, 44, 9) +
    heart(-6, -57, 1.15, 8) +
    heart(20, -66, 0.56, -11),
);
const loading =
  ground(0, 61, 56) +
  head({ y: 33, look: -4, down: 3, eyes: 'open', tilt: -5, mood: 'o' }) +
  paw(-37, 39, -12, 0.93) +
  paw(37, 39, 12, 0.93) +
  [-1, 0, 1]
    .map((i, j) => put(i * 17, 54, dot(0, 0, 5.7, [white, edge, ear][j]), 0, 1, 'dot-' + j))
    .join('');
square('loading', 'Loading', loading);

// Keep the compact thumbnail legible by dropping the grid and simplifying the catwalk.
function blueprintCat(variant) {
  const compact = variant === 'compact';
  const foreman = variant === 'foreman';
  const missing = variant === 'unavailable';
  const paper = '#214f99';
  const rim = '#92cdff';
  const ink = '#effaff';
  const grid = compact
    ? ''
    : line(
        'M-36-26V26 M-24-26V26 M-12-26V26 M0-26V26 M12-26V26 M24-26V26 M36-26V26 ' +
          'M-42-18H46 M-42-6H46 M-42 6H46 M-42 18H46',
        '#3970b2',
        1.35,
      );
  const deck = compact
    ? path('M-25 1 0-12 25 1 0 14Z', '#346ab7', ink, 4.8) +
      line('M-25 1V9L0 22 25 9V1M0 14V22', ink, 4.1) +
      line('M-12-5 12 7 M12-5-12 7', '#aedbff', 3.4)
    : line('M-24-1V-12L0-24 24-12V-1 M0-24V-13 M-12-18V-7 M12-18V-7', ink, 2.75) +
      path('M-24-1 0-13 24-1 0 12Z', '#2763af', ink, 3.35) +
      line('M-24-1V5L0 18 24 5V-1 M0 12V18 M-12-7 12 5.5 M12-7-12 5.5', ink, 2.45);
  const diagram = missing
    ? line('M-13-9C-13-23 11-23 11-10C11-1-2-1-2 7', ink, 6.6) + dot(-2, 17, 3.7, ink)
    : put(1, compact ? -4 : 2, deck, 0, 1, 'platform');
  const sheet =
    rect(-48, -27, 96, 54, 3, paper, rim, compact ? 5 : 3.7) +
    grid +
    (compact ? '' : line('M31-15 36-21 41-15 M36-20V-10', '#a1d5ff', 2.6)) +
    diagram +
    path('M-50-25Q-50-33-39-30L-38 25Q-51 21-50 30Z', '#397ec9', rim, 3.5) +
    path('M-50 30Q-50 21-38 25Q-37 33-50 30Z', '#1d386a', rim, 2.7);
  const face = head({
    x: -3,
    y: foreman ? 24 : 21,
    tilt: foreman ? 6 : -10,
    earL: 0.25,
    earR: 0.25,
    eyes: foreman ? 'half' : 'open',
    look: foreman ? -3 : 4,
    down: 2,
    mood: 'hidden',
    compact,
    hat: foreman,
    crooked: foreman ? 0.2 : 0,
  });
  const turn = foreman ? 174 : compact ? 4 : 7;
  const paws = compact ? 1.13 : 1;
  return (
    ground(1, 70, 53) +
    face +
    put(3, 35, sheet, turn, 1, 'blueprint') +
    paw(foreman ? -39 : -37, foreman ? 28 : 42, -18, paws) +
    paw(43, foreman ? 42 : 50, 23, paws)
  );
}
for (const [name, label, variant] of [
  ['blueprint', 'Reading the plans', 'default'],
  ['blueprint_compact', 'Blueprint thumbnail', 'compact'],
  ['blueprint_upside_down', 'Expert supervision', 'foreman'],
  ['blueprint_unavailable', 'Blueprint unavailable', 'unavailable'],
]) {
  square(name, label, blueprintCat(variant), 'blueprints');
}

const faces = [
  ['sleepy', 'Sleepy', { eyes: 'half' }],
  ['happy', 'Happy', { eyes: 'happy', cheeks: true }],
  ['suspicious', 'Suspicious', { eyes: 'sleep', other: 'half', mood: 'sleep', tilt: -4, sleep: 1 }],
  ['surprised', 'Surprised', { eyes: 'huge', mood: 'o', earL: 0.4, earR: 0.32 }],
  ['unimpressed', 'Unimpressed', { eyes: 'flat', mood: 'flat', earL: 0.5, earR: 0.5 }],
  ['blep', 'Blep', { eyes: 'open', other: 'wink', mood: 'blep', tilt: 6 }],
];
for (const [name, label, o] of faces)
  square(name, label, head({ y: 42, size: 1.06, compact: true, ...o }), 'faces');
const poses = [
  ['idle', 'On the lookout', {}],
  ['asleep', 'Napping', { sleep: 1 }],
  ['curious', 'Interested', { look: 1, twitch: 0.68 }],
  ['patted', 'Head pats', { pat: 1 }],
  ['swipe', 'Star thief', { swat: 1, look: 1, bounce: 0.29 }],
  ['innocent', 'Who, me?', { missing: true, peek: true, sleep: 0.7 }],
];
for (const [name, label, p] of poses)
  save('perches', name, label, svg(240, 160, perch(p), 'yk-perch'));
const cords = [
  ['offline', 'Definitely asleep', {}],
  ['peek', 'Checking the coast', { peek: true, look: 0.87 }],
  [
    'repair',
    'Doing maintenance',
    {
      awake: 1,
      lean: 1.05,
      look: 1,
      hat: true,
      tilt: 8,
      push: 0.71,
      lift: 0.87,
      grip: 1,
      bonk: true,
    },
  ],
  ['caught', 'Perfect alibi', { hat: true, slip: 1, peek: true }],
  ['online', 'Connected', { awake: 1, push: 1, smug: true, spark: true }],
  [
    'unplug',
    'Sabotage',
    { awake: 1, push: 0.91, smug: true, look: 0.84, grip: 1, tilt: 7, lean: 1.14 },
  ],
];
for (const [name, label, p] of cords)
  save('cable', name, label, svg(360, 180, connection(p), 'yk-cable'));
const motion = (css) =>
  '<style>@media (prefers-reduced-motion: no-preference){' + css + '}</style>';
const dots = motion(
  '.yk-loading [data-part^="dot-"] circle{animation:ykHop 1.4s ease-in-out infinite}.yk-loading [data-part="dot-1"] circle{animation-delay:.16s}.yk-loading [data-part="dot-2"] circle{animation-delay:.32s}@keyframes ykHop{0%,45%,100%{transform:translateY(0)}21%{transform:translateY(-9px)}}',
);

save(
  'animated',
  'loading',
  'Loading dots',
  svg(80, 80, put(40, 40, loading, 0, 0.5), 'mod-status-figure-svg yk-loading', dots),
);
const snore = motion(
  '.yk-nap [data-part="snore"] path{animation:ykFloat 3.6s ease-in-out infinite}.yk-nap [data-part="snore"]:last-child path{animation-delay:-1.1s}@keyframes ykFloat{0%,100%{opacity:.65;transform:translateY(1px)}50%{opacity:1;transform:translateY(-6px)}}',
);
const sleepy = fs.readFileSync(file.join(root, 'states/resting.svg'), 'utf8');
fs.writeFileSync(
  file.join(root, 'animated/resting.svg'),
  sleepy
    .replace('mod-status-figure-svg', 'mod-status-figure-svg yk-nap')
    .replace('>\n', '>\n  ' + snore + '\n'),
);
index.push({ folder: 'animated', name: 'resting', label: 'Dozing off' });
// All motion is optional. With CSS disabled or reduced motion, only the first pose renders.
// The key frames only exchange matching vector groups. No raster animation or JavaScript in files.
function sequence(id, label, duration, frames, timeline, wide = false, extra = '') {
  const name = 'yk-motion-' + id.replaceAll('_', '-');
  let styles = extra;
  const art = frames
    .map((frame, i) => {
      const key = name + '-p' + i;
      const track = timeline
        .map(([when, pose]) => when + '%{opacity:' + (pose === i ? 1 : 0) + '}')
        .join('');
      styles +=
        '.' +
        name +
        ' .' +
        key +
        '{animation:' +
        key +
        ' ' +
        duration +
        's steps(1,end) infinite}@keyframes ' +
        key +
        '{' +
        track +
        '}';
      return (
        '<g class="' +
        key +
        '" opacity="' +
        (i === 0 ? '1' : '0') +
        '">' +
        (wide ? frame : put(40, 40, frame, 0, 0.5)) +
        '</g>'
      );
    })
    .join('');
  save(
    'animated',
    id,
    label,
    svg(
      wide ? 240 : 80,
      wide ? 160 : 80,
      art,
      (wide ? 'yk-perch' : 'mod-status-figure-svg') + ' ' + name,
      motion(styles),
    ),
  );
}
sequence(
  'about',
  'A little wave',
  8.5,
  [about(), about(1)],
  [
    [0, 0],
    [18, 1],
    [21, 0],
    [24, 1],
    [27, 0],
    [100, 0],
  ],
);
sequence(
  'framework_error',
  'Checking the coast',
  8,
  [tinyCable('offline'), tinyCable('peek')],
  [
    [0, 0],
    [31, 1],
    [41, 0],
    [45, 1],
    [49, 0],
    [100, 0],
  ],
);
sequence(
  'framework_repair',
  'A rare repair attempt',
  12,
  [tinyCable('repair'), tinyCable('reach'), tinyCable('caught'), tinyCable('offline')],
  [
    [0, 0],
    [4, 1],
    [8, 0],
    [12, 1],
    [15, 0],
    [21, 2],
    [36, 3],
    [100, 3],
  ],
);
sequence(
  'perch',
  'Blink and ear twitch',
  8.8,
  [perch(), perch({ twitch: 0.56 }), perch({ twitch: 0.22 })],
  [
    [0, 0],
    [13, 2],
    [14, 1],
    [15, 2],
    [16, 0],
    [18, 2],
    [19, 0],
    [100, 0],
  ],
  true,
  '.yk-motion-perch [data-part="lid"]{animation:ykLids 6.8s linear infinite}@keyframes ykLids{0%,38%,41%,89%,93%,100%{transform:scaleY(1)}39.5%,91%{transform:scaleY(.08)}}',
);
fs.writeFileSync(
  file.join(root, 'source', 'index.js'),
  'window.catFiles = ' + JSON.stringify(index, null, 2) + ';\n',
);
console.log('Built ' + index.length + ' SVG files.');
