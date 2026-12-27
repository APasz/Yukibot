/* Optional browser controller. Load art.js first. No network, storage or framework. */
(function () {
  'use strict';
  const art = window.YukibotCatArt;
  if (!art) throw new Error('Load live/art.js before live/cats.js');
  const clamp = (x) => Math.min(1, Math.max(0, x));
  const slide = (t, a, b) => {
    const x = clamp((t - a) / (b - a));
    return x * x * (3 - 2 * x);
  };
  const arc = (t, a, b) => (t > a && t < b ? Math.sin((Math.PI * (t - a)) / (b - a)) : 0);
  const hold = (t, a, b, c, d) => slide(t, a, b) * (1 - slide(t, c, d));
  const mix = (a, b, x) => a + (b - a) * x;
  const lengths = {
    peek: 1200,
    pat: 1280,
    swipe: 2350,
    repair: 4910,
    caught: 1400,
    connect: 1840,
    unplug: 1680,
    doze: 530,
    wake: 530,
    idle: 760,
  };
  const poses = {
    peek: 380,
    pat: 570,
    swipe: 1200,
    repair: 1600,
    caught: 1100,
    connect: 1030,
    unplug: 1300,
    doze: 510,
    wake: 510,
    idle: 0,
  };
  const roll = (chance = 0.05) => Math.random() < clamp(chance);
  function samePose(next, previous) {
    for (const key in next) if (next[key] !== previous[key]) return false;
    // Changing actions can drop a property, such as the heart after a pat.
    for (const key in previous) if (!(key in next)) return false;
    return true;
  }
  const active = new WeakMap();
  function mount(host, options = {}) {
    if (active.has(host)) active.get(host).destroy();
    const cable = options.scene === 'cable',
      reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const shell = document.createElement('span'),
      picture = document.createElement('span');
    const pat = document.createElement('button'),
      prop = document.createElement('button');
    shell.className = 'yb-friend ' + (cable ? 'yb-cord' : 'yb-star');
    picture.className = 'yb-drawing';
    pat.type = prop.type = 'button';
    pat.className = 'yb-head';
    prop.className = 'yb-toy';
    pat.setAttribute('aria-label', options.patLabel || 'Pat the cat');
    prop.setAttribute(
      'aria-label',
      options.propLabel || (cable ? 'Play with the cable' : 'Nudge the star'),
    );
    shell.append(picture, pat, prop);
    host.append(shell);
    let sleeping = !!options.asleep,
      online = !!options.online,
      caught = false;
    let action = '',
      start = 0,
      raf = 0,
      timer = 0,
      idle = 0,
      last = {},
      before = {},
      disposed = false;
    const chance = options.repairChance ?? 0.05;
    function pose(t) {
      const h = (a, b, c, d) => hold(t, a, b, c, d),
        w = (a, b) => arc(t, a, b),
        s = (a, b) => slide(t, a, b);
      const twitch =
        reduced.matches || !action ? 0 : 0.65 * w(0, 185) - 0.26 * w(185, 305) + 0.28 * w(335, 455);
      if (!cable) {
        const p = { sleep: +sleeping, twitch };
        if (action === 'pat') {
          p.pat = h(0, 160, 840, 1230);
          p.sleep *= 1 - p.pat;
        }
        if (action === 'peek') {
          p.look = h(0, 140, 500, 770);
          p.sleep *= 1 - p.look;
          p.blink = w(365, 565);
        }
        if (action === 'idle') {
          p.blink = sleeping ? 0 : w(235, 450);
        }
        if (action === 'swipe') {
          p.swat = h(135, 310, 345, 537);
          p.look = h(0, 120, 420, 605) + h(1730, 1900, 2000, 2300);
          p.sleep = Math.max(p.sleep, h(510, 690, 1610, 1860)) * (1 - p.look);
          p.bounce = 0.7 * w(0, 285) + 1.2 * w(1670, 1970) + 0.2 * w(1970, 2090);
          p.shift = h(330, 535, 1665, 1970);
          p.missing = t >= 530 && t < 1670;
          p.peek = t > 950 && t < 1380;
        }
        if (action === 'doze') p.sleep = s(0, 360);
        if (action === 'wake') p.sleep = 1 - s(0, 280);
        return p;
      }
      const p = {
        awake: online ? 1 : 0,
        hat: caught,
        slip: +caught,
        grip: 0,
        lift: 0,
        lean: 0,
        push: +online,
        tilt: 0,
        look: 0,
        twitch,
      };
      if (action === 'repair') {
        p.peek = t > 105 && t < 585;
        p.awake = h(410, 720, 4300, 4650);
        p.hat = t > 645 && t < 4310;
        p.slip = 0.27 * s(2710, 2840);
        p.grip = h(840, 1180, 3350, 3670);
        p.look = h(230, 630, 3380, 3680);
        p.push = 0.8 * h(1300, 1630, 1680, 2020) + 0.87 * h(2220, 2630, 2700, 2990);
        p.lift = 0.93 * h(1120, 1540, 1720, 2050) + 0.6 * h(2040, 2510, 2730, 3100);
        p.bonk = !!(w(1590, 1870) + w(2600, 2920));
        p.lean = 0.5 * p.grip + 0.7 * p.push;
        p.tilt = 6 * p.grip + 5 * Number(p.bonk) - 4 * h(3580, 3760, 4160, 4340);
        p.blink = w(1630, 1850) + w(2620, 2870) + w(3800, 3990);
        p.alarm = t > 3510 && t < 4060;
      }
      if (action === 'caught') {
        const u = s(0, 140),
          v = s(50, 350);
        p.awake = mix(before.awake, 1, u) * (1 - s(400, 590));
        for (const key of ['grip', 'lean', 'push', 'lift']) p[key] = before[key] * (1 - v);
        p.slip = s(380, 795) + 0.18 * w(780, 990);
        p.alarm = t < 445;
        p.peek = t > 930 && t < 1250;
      }
      if (action === 'pat') {
        p.awake = mix(p.awake, 0.76, h(0, 150, 900, 1200));
        p.pet = t > 90 && t < 1120;
        p.tilt = -7 * h(0, 165, 875, 1200);
      }
      if (action === 'peek' || action === 'idle') {
        p.peek = !online && t > 130 && t < 675;
        p.look = online ? 0 : h(55, 190, 580, 785);
        p.blink = online ? w(230, 470) : 0;
      }
      if (action === 'connect') {
        const u = s(0, 280);
        p.push = mix(before.push, 1, u);
        p.awake = mix(before.awake, 1, s(90, 380));
        p.grip = before.grip * (1 - u);
        p.lift = before.lift * (1 - u);
        p.lean = before.lean * (1 - u);
        p.alarm = t > 175 && t < 640;
        p.spark = t > 680 && t < 1400;
        p.smug = p.spark;
        p.tilt = -6 * w(215, 770);
      }
      if (action === 'unplug') {
        p.awake = 1 - s(880, 1060);
        p.push = 1 - s(475, 665);
        p.grip = h(100, 440, 690, 870);
        p.look = h(0, 130, 510, 775);
        p.lean = p.grip * (0.45 + p.push * 0.75);
        p.lift = 0.44 * w(465, 765);
        p.tilt = 7 * p.grip;
        p.peek = t > 1260 && t < 1540;
        p.smug = t > 420 && t < 1080;
      }
      return p;
    }
    function draw(t) {
      const next = pose(t);
      if (samePose(next, last)) return;
      last = next;
      picture.innerHTML = cable
        ? art.svg(360, 180, art.connection(last), 'yk-cable')
        : art.svg(240, 160, art.perch(last), 'yk-perch');
    }
    function clear() {
      cancelAnimationFrame(raf);
      clearTimeout(timer);
      clearTimeout(idle);
      action = '';
    }
    function rest() {
      clear();
      if (disposed) return;
      draw(0);
      if (!reduced.matches && options.idle !== false)
        idle = setTimeout(
          () => {
            if (!host.isConnected) {
              destroy();
              return;
            }
            if (!document.hidden && shell.getClientRects().length) begin('idle');
            else rest();
          },
          6000 + Math.random() * 7000,
        );
    }
    function begin(name) {
      if (disposed) return;
      before = last;
      clear();
      action = name;
      start = performance.now();
      if (reduced.matches) {
        draw(poses[name]);
        timer = setTimeout(rest, name === 'repair' ? 4400 : 1100);
        return;
      }
      function frame(now) {
        const t = Math.max(0, now - start);
        if (t >= lengths[name]) return rest();
        draw(t);
        raf = requestAnimationFrame(frame);
      }
      frame(start);
    }
    function nudge() {
      if (!cable) return begin('swipe');
      if (online) {
        // Only the sandbox demo opts into visual disconnection by a cat.
        if (options.allowUnplug !== true) return begin('peek');
        online = false;
        caught = false;
        begin('unplug');
        options.onUnplug?.();
        return;
      }
      caught = false;
      begin('repair');
    }
    function pet() {
      if (action === 'repair') {
        caught = true;
        begin('caught');
      } else begin('pat');
    }
    function setOnline(value) {
      if (!cable || disposed) return;
      const prev = online;
      online = !!value;
      caught = false;
      if (online) {
        begin('connect');
        return;
      }
      if (prev && roll(chance)) begin('repair');
      else rest();
    }
    function setAsleep(value) {
      if (cable || disposed) return;
      sleeping = !!value;
      begin(sleeping ? 'doze' : 'wake');
    }
    function destroy() {
      clear();
      disposed = true;
      shell.remove();
      active.delete(host);
      reduced.removeEventListener('change', rest);
    }
    pat.addEventListener('pointerenter', (event) => {
      if ((!action || action === 'idle') && !reduced.matches && event.pointerType === 'mouse')
        begin('peek');
    });
    pat.addEventListener('click', pet);
    prop.addEventListener('click', nudge);
    reduced.addEventListener('change', rest);
    const api = { pat: pet, nudge, setOnline, setAsleep, destroy };
    active.set(host, api);
    rest();
    if (cable && !online && roll(chance)) begin('repair');
    return api;
  }
  window.YukibotCats = { mount, roll };
})();
