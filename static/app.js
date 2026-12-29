// Motion shared by every page. Everything still works and reads fine without it.
(() => {
  const root = document.documentElement;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let still = false;
  try { still = localStorage.getItem("still") === "1"; } catch { /* storage can be blocked */ }
  const isStill = () => still || reduced.matches;

  // ---------- The moving background. Each theme has its own drawing, with the theme's colours. ----------
  const canvas = document.getElementById("backdrop");
  const ctx = canvas.getContext("2d");
  // The same gem icons as in the pages.
  const gems = {};
  for (const name of ["pass", "fail", "error"]) {
    gems[name] = new Image();
    gems[name].onload = () => { stamps = {}; if (isStill()) draw(0); };
  }
  const random = (from, to) => from + Math.random() * (to - from);
  const many = (count, make) => Array.from({ length: Math.round(count) }, make);
  let width, height, ratio, colors, scene, frame = 0, last = 0, covered = false;

  // On the dashboard the marks follow the real results; elsewhere it is mostly ticks.
  const share = (name) => Number(canvas.dataset[name] || 0);
  const real = share("pass") + share("fail") + share("error");
  function outcome() {
    if (!real) return Math.random() < 0.12 ? "fail" : "pass";
    const pick = Math.random() * real;
    return pick < share("pass") ? "pass" : pick < share("pass") + share("fail") ? "fail" : "error";
  }

  function readColors() {
    const css = getComputedStyle(root);
    const get = (name) => css.getPropertyValue(`--${name}`).trim();
    colors = {
      glow: (alpha) => `rgb(${get("glow")} / ${alpha})`,
      solid: get("solid"),
      accent: get("accent"),
      silk: [get("glow"), get("silk-b"), get("silk-c")],
      pass: get("pass"),
      fail: get("fail"),
      error: get("error"),
    };
    // Reading styles is slow, so the few strengths used are worked out once.
    const cache = {};
    const glow = colors.glow;
    colors.glow = (alpha) => (cache[alpha.toFixed(2)] ??= glow(alpha.toFixed(2)));
  }

  // Glows and letters are slow to draw, so each look is drawn once and then copied like a stamp.
  let stamps = {};
  const PAD = 18; // room for the glow around a mark
  function stamp(size, round, result) {
    return (stamps[`${size} ${round} ${result}`] ??= (() => {
      const image = document.createElement("canvas");
      const pen = image.getContext("2d");
      image.width = image.height = Math.ceil((size + PAD * 2) * ratio);
      pen.scale(ratio, ratio);
      pen.translate(size / 2 + PAD, size / 2 + PAD);
      if (result) {
        pen.shadowColor = colors[result];
        pen.shadowBlur = 12 * ratio;
        if (gems[result].naturalWidth) pen.drawImage(gems[result], -size / 2 - 2, -size / 2 - 2, size + 4, size + 4);
      } else {
        pen.beginPath();
        pen.roundRect(-size / 2, -size / 2, size, size, round);
        pen.fillStyle = colors.solid;
        pen.fill();
        pen.strokeStyle = colors.glow(0.7);
        pen.stroke();
      }
      return image;
    })());
  }
  // A small soft light.
  function light(color) {
    return (stamps[`light ${color}`] ??= (() => {
      const image = document.createElement("canvas");
      const pen = image.getContext("2d");
      image.width = image.height = 64;
      // Full colour first, then cut to a soft shape: fading a colour to "transparent" would turn it grey.
      pen.fillStyle = color;
      pen.fillRect(0, 0, 64, 64);
      const shape = pen.createRadialGradient(32, 32, 0, 32, 32, 32);
      [[0, 1], [0.16, 1], [0.24, 0.42], [0.55, 0.13], [1, 0]].forEach(([at, alpha]) => shape.addColorStop(at, `rgb(0 0 0 / ${alpha})`));
      pen.globalCompositeOperation = "destination-in";
      pen.fillStyle = shape;
      pen.fillRect(0, 0, 64, 64);
      pen.globalCompositeOperation = "source-over";
      pen.fillStyle = "#fff";
      pen.beginPath(); pen.arc(32, 32, 4, 0, 7); pen.fill();
      return image;
    })());
  }

  // One test: an empty outline that turns into a mark. `done` runs from 0 to 1.
  function drawTest({ x, y, size, result }, done, turn = 0, round = 4) {
    const whole = Math.round(size), corner = Math.round(round), side = whole + PAD * 2;
    if (x < -side || y < -side || x > width + side || y > height + side) return;
    ctx.save();
    ctx.translate(x, y);
    if (turn) ctx.rotate(turn);
    ctx.drawImage(stamp(whole, corner, ""), -side / 2, -side / 2, side, side);
    if (done > 0) {
      ctx.globalAlpha *= done * 0.85;
      ctx.drawImage(stamp(whole, corner, result), -side / 2, -side / 2, side, side);
    }
    ctx.restore();
  }

  const SCENES = {
    // Silk: ribbons of fine lines that bend and twist slowly, with small lights gliding along them.
    // On the dashboard the lights have the colours of the real results.
    violet() {
      const LINES = 26, STEP = 46, points = Math.ceil(width / STEP) + 3;
      const [a, b, c] = colors.silk;
      const paint = (list) => {
        const shade = ctx.createLinearGradient(0, 0, width, 0);
        list.forEach(([at, color, alpha]) => shade.addColorStop(at, `rgb(${color} / ${alpha})`));
        return shade;
      };
      const ribbons = [
        { y: 0.36, lean: -0.24, spread: 0.36, speed: 0.17, phase: 0.4, shade: paint([[0, b, 0.1], [0.3, b, 0.6], [0.65, a, 0.62], [1, a, 0.25]]) },
        { y: 0.74, lean: 0.16, spread: 0.3, speed: 0.13, phase: 2.9, shade: paint([[0, a, 0.5], [0.4, a, 0.5], [0.75, c, 0.75], [1, b, 0.35]]) },
      ];
      // A ribbon's shape at one place: its middle, its twist and a small ripple.
      const shape = (r, x, t) => {
        const s = x / 900, ripple = s * 2.6 + t * r.speed;
        return [
          height * (r.y + r.lean * (x / width - 0.5) + Math.sin(s * 1.9 + t * r.speed + r.phase) * 0.1 + Math.sin(s * 3.7 - t * r.speed * 1.4) * 0.03),
          height * r.spread * (0.22 + 0.78 * Math.sin(s * 1.45 - t * r.speed * 0.9 + r.phase * 1.7)),
          height * 0.03 * Math.sin(ripple), height * 0.03 * Math.cos(ripple),
        ];
      };
      const at = ([middle, twist, sin, cos], u) => middle + (u - 0.5) * twist + sin * Math.cos(u * 2.2) + cos * Math.sin(u * 2.2);
      const lines = many(LINES, (_, line) => {
        const u = line / (LINES - 1);
        return { u: u - 0.5, sin: Math.sin(u * 2.2), cos: Math.cos(u * 2.2), alpha: 0.32 + 0.9 * Math.abs(u - 0.5) }; // the edges are a little stronger
      });
      const tones = [colors.accent, `rgb(${b})`, `rgb(${c})`];
      const color = () => (real ? colors[outcome()] : tones[Math.floor(random(0, 3))]);
      const lights = many(Math.max(6, Math.min(14, width / 95)), () => ({
        r: ribbons[Math.random() < 0.55 ? 0 : 1], u: random(0.05, 0.95), x: random(0, width), speed: random(38, 80), size: random(17, 30), color: color(),
      }));
      let time = random(0, 60);
      return (seconds) => {
        time += seconds;
        for (const r of ribbons) {
          const spots = Array.from({ length: points }, (_, i) => shape(r, (i - 1) * STEP, time));
          ctx.strokeStyle = r.shade;
          ctx.lineWidth = 1 / ratio; // one real pixel: graphics cards draw such lines far faster than wider ones
          for (const n of lines) {
            const height = (s) => s[0] + n.u * s[1] + s[2] * n.cos + s[3] * n.sin;
            let y = height(spots[0]);
            ctx.globalAlpha = n.alpha;
            ctx.beginPath();
            ctx.moveTo(-STEP, y);
            for (let i = 1; i < points; i++) {
              const next = height(spots[i]);
              ctx.quadraticCurveTo((i - 2) * STEP, y, (i - 1.5) * STEP, (y + next) / 2);
              y = next;
            }
            ctx.stroke();
          }
        }
        for (const l of lights) {
          l.x += l.speed * seconds;
          if (l.x > width + 60) Object.assign(l, { x: -20, u: random(0.05, 0.95), color: color() });
          const image = light(l.color);
          for (let tail = 7; tail >= 0; tail--) {
            const x = l.x - tail * 7, size = l.size * (1 - tail * 0.095);
            ctx.globalAlpha = tail ? 0.2 * (1 - tail / 8) : 1;
            ctx.drawImage(image, x - size / 2, at(shape(l.r, x, time), l.u) - size / 2, size, size);
          }
        }
        ctx.globalAlpha = 1;
      };
    },

    // Tests ride along lanes and get their mark when they pass the checker.
    gold() {
      const LANES = 6, gate = width * 0.56;
      const laneY = (lane, x) =>
        height * ((lane + 0.6) / LANES) + Math.sin(x / 260 + lane * 1.7) * 26 + Math.sin(x / 610 + lane) * 22;
      const make = (x) => ({ x, lane: Math.floor(random(0, LANES)), speed: random(26, 56), size: random(15, 22), result: outcome() });
      const tests = many(Math.min(34, width / 42), () => make(random(0, width)));
      return (seconds) => {
        ctx.strokeStyle = colors.glow(0.28);
        for (let lane = 0; lane < LANES; lane++) {
          ctx.beginPath();
          for (let x = -20; x <= width + 20; x += 20) ctx.lineTo(x, laneY(lane, x));
          ctx.stroke();
        }
        const light = ctx.createLinearGradient(gate - 70, 0, gate + 70, 0);
        light.addColorStop(0, colors.glow(0));
        light.addColorStop(0.5, colors.glow(0.2));
        light.addColorStop(1, colors.glow(0));
        ctx.fillStyle = light;
        ctx.fillRect(gate - 70, 0, 140, height);
        for (const test of tests) {
          test.x += test.speed * seconds;
          if (test.x > width + 30) Object.assign(test, make(-30));
          test.y = laneY(test.lane, test.x);
          drawTest(test, Math.max(0, Math.min(1, (test.x - gate) / 60)), Math.sin(test.x / 90) * 0.12);
        }
      };
    },

    // Sonar rings spread from the top right. A ring that reaches a test gives it a mark, which fades again.
    ocean() {
      const from = { x: width * 0.86, y: height * 0.16 };
      const reach = Math.hypot(width, height), GAP = 420, SPEED = 85;
      let travelled = GAP * 0.7;
      const tests = many(Math.min(38, (width * height) / 26000), () => ({
        x: random(0, width), y: random(0, height), size: random(16, 23), drift: random(0, 6.3), result: outcome(), age: random(0, 9),
      }));
      return (seconds) => {
        travelled = (travelled + SPEED * seconds) % GAP;
        ctx.strokeStyle = colors.glow(0.16);
        for (let r = 105; r < reach; r += 105) { ctx.beginPath(); ctx.arc(from.x, from.y, r, 0, 7); ctx.stroke(); }
        for (let r = travelled; r < reach; r += GAP) {
          const strength = 1 - r / reach;
          for (const [back, alpha, line] of [[0, 0.75, 2], [9, 0.3, 7], [24, 0.14, 18]]) {
            if (r <= back) continue;
            ctx.lineWidth = line;
            ctx.strokeStyle = colors.glow(alpha * strength);
            ctx.beginPath(); ctx.arc(from.x, from.y, r - back, 0, 7); ctx.stroke();
          }
        }
        ctx.lineWidth = 1;
        for (const test of tests) {
          test.drift += seconds * 0.6;
          test.age += seconds;
          const spot = { ...test, y: test.y + Math.sin(test.drift) * 9 };
          const distance = (Math.hypot(test.x - from.x, test.y - from.y) - travelled + GAP * 9) % GAP;
          if (seconds && distance > GAP - SPEED * seconds - 0.5) { test.age = 0; test.result = outcome(); }
          drawTest(spot, test.age < 0.3 ? test.age / 0.3 : Math.max(0, Math.min(1, (3.6 - test.age) / 1.2)), 0, test.size / 2);
        }
      };
    },

    // Stars joined in a network. Signals run along the lines and test the star they reach.
    midnight() {
      const NEAR = 170;
      const stars = many(Math.min(64, (width * height) / 17000), () => ({
        x: random(0, width), y: random(0, height), vx: random(-7, 7), vy: random(-7, 7), dot: random(1.2, 2.6), size: random(15, 21), result: outcome(), age: 99,
      }));
      const signals = many(Math.max(3, stars.length / 7), () => ({ at: null, to: null, way: 0 }));
      const near = (star) => stars.filter((s) => s !== star && Math.hypot(s.x - star.x, s.y - star.y) < NEAR);
      const pick = (list) => list[Math.floor(Math.random() * list.length)];
      return (seconds) => {
        for (const star of stars) {
          star.x += star.vx * seconds; star.y += star.vy * seconds; star.age += seconds;
          if (star.x < 0 || star.x > width) star.vx = Math.abs(star.vx) * (star.x < 0 ? 1 : -1);
          if (star.y < 0 || star.y > height) star.vy = Math.abs(star.vy) * (star.y < 0 ? 1 : -1);
        }
        stars.forEach((a, i) => {
          for (const b of stars.slice(i + 1)) {
            const d = Math.hypot(a.x - b.x, a.y - b.y);
            if (d >= NEAR) continue;
            ctx.strokeStyle = colors.glow(0.3 * (1 - d / NEAR));
            ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
          }
        });
        for (const signal of signals) {
          if (!signal.to) {
            signal.at = pick(stars);
            signal.to = pick(near(signal.at)) || null;
            signal.way = 0;
            continue;
          }
          signal.way += seconds * 0.75;
          if (signal.way >= 1) {
            Object.assign(signal.to, { age: 0, result: outcome() });
            Object.assign(signal, { at: signal.to, to: pick(near(signal.to)) || null, way: 0 });
            continue;
          }
          const { at, to, way } = signal;
          const x = at.x + (to.x - at.x) * way, y = at.y + (to.y - at.y) * way;
          ctx.fillStyle = colors.glow(0.25);
          ctx.beginPath(); ctx.arc(x, y, 6.5, 0, 7); ctx.fill();
          ctx.fillStyle = colors.accent;
          ctx.beginPath(); ctx.arc(x, y, 2.6, 0, 7); ctx.fill();
        }
        for (const star of stars) {
          if (star.age < 2.6) {
            ctx.globalAlpha = Math.min(1, (2.6 - star.age) / 0.8);
            drawTest(star, 1, Math.PI / 4 * Math.max(0, 1 - star.age * 4), 3);
            ctx.globalAlpha = 1;
          } else {
            ctx.fillStyle = colors.glow(0.7);
            ctx.beginPath(); ctx.arc(star.x, star.y, star.dot, 0, 7); ctx.fill();
          }
        }
      };
    },
  };

  function draw(seconds) {
    ctx.clearRect(0, 0, width, height);
    ctx.lineWidth = 1;
    scene(seconds);
  }

  function setUp() {
    ratio = Math.min(devicePixelRatio || 1, 1.5); // sharp enough for a background, and much less to draw
    width = canvas.clientWidth; height = canvas.clientHeight;
    canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    readColors();
    stamps = {};
    scene = SCENES[root.dataset.theme]();
    draw(0);
  }
  // Phones report a new size when the address bar slides away. The drawing only restarts for a real change.
  function resize() {
    if (canvas.clientWidth !== width || canvas.clientHeight !== height) setUp();
  }

  // ---------- Theme menu ----------
  const menu = document.getElementById("themes");
  const choices = [...menu.querySelectorAll("button")];
  const showChoice = () => choices.forEach((b) => b.setAttribute("aria-pressed", b.dataset.theme === root.dataset.theme));
  choices.forEach((button) => button.addEventListener("click", () => {
    root.dataset.theme = button.dataset.theme;
    try { localStorage.setItem("look", button.dataset.theme); } catch { /* it just is not remembered */ }
    showChoice();
    setUp();
  }));
  showChoice();
  document.addEventListener("click", (e) => { if (!menu.contains(e.target)) menu.open = false; });
  menu.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { menu.open = false; menu.querySelector("summary").focus(); }
  });

  // Runs at the full speed of the screen. Each step is short, and a late picture never makes a jump.
  function tick(now) {
    draw(Math.max(0, Math.min(0.05, (now - last) / 1000)));
    last = now;
    frame = requestAnimationFrame(tick);
  }
  function setMotion() {
    cancelAnimationFrame(frame);
    root.classList.toggle("still", isStill());
    if (!isStill() && !document.hidden && !covered) { last = performance.now(); frame = requestAnimationFrame(tick); }
    const button = document.getElementById("motion");
    if (button) {
      button.hidden = reduced.matches;
      button.textContent = still ? "Turn animation on" : "Turn animation off";
    }
  }
  addEventListener("resize", resize);
  document.addEventListener("visibilitychange", setMotion);
  reduced.addEventListener("change", setMotion);
  document.getElementById("motion")?.addEventListener("click", () => {
    still = !still;
    try { localStorage.setItem("still", still ? "1" : "0"); } catch { /* it just is not remembered */ }
    setMotion();
  });
  setUp();
  setMotion();
  for (const name in gems) gems[name].src = `${canvas.dataset.icons}${name}.svg`;

  // On the home page the white part hides the background, so it rests there.
  const hero = document.querySelector(".hero");
  if (hero) new IntersectionObserver(([entry]) => { covered = !entry.isIntersecting; setMotion(); }).observe(hero);

  // Endless effects (rings, floating tiles) only run while their part of the page is on screen.
  const rest = new IntersectionObserver((entries) => entries.forEach((e) => e.target.toggleAttribute("data-away", !e.isIntersecting)), { rootMargin: "80px" });
  document.querySelectorAll(".hero, .how, .stack-inner, .statement, .score").forEach((el) => rest.observe(el));

  // ---------- Things that start when they are scrolled to ----------
  // These use data-seen and a text node on purpose. The Tailwind script reworks all its styles
  // whenever a class or an element changes, and that made scrolling stutter.
  // Counts up to the number already in the page: <span data-count>48</span>
  function countUp(el) {
    const text = el.firstChild, end = Number(text.data);
    if (isStill() || !(end > 0)) return;
    const start = performance.now();
    (function step(now) {
      const part = Math.min(1, Math.max(0, now - start) / 1100);
      const shown = String(Math.round(end * (1 - (1 - part) ** 3)));
      if (text.data !== shown) text.data = shown;
      if (part < 1) requestAnimationFrame(step);
    })(start);
  }
  const seen = new IntersectionObserver(
    (entries) => entries.forEach(({ isIntersecting, target }) => {
      if (!isIntersecting) return;
      seen.unobserve(target);
      if ("count" in target.dataset) countUp(target); else target.dataset.seen = "";
    }),
  );
  document.querySelectorAll(".reveal, .line, .pop, [data-count]").forEach((el) => seen.observe(el));

  // ---------- A friendly cover while Gemini works: <form data-wait="Title|Explanation"> ----------
  const cover = document.getElementById("wait");
  document.addEventListener("submit", (event) => {
    const button = event.submitter;
    const text = button?.dataset.wait || event.target.dataset.wait;
    if (event.defaultPrevented || !text) return;
    [cover.querySelector("h2").textContent, cover.querySelector("p").textContent] = text.split("|");
    cover.hidden = false;
  });
  addEventListener("pageshow", () => { cover.hidden = true; }); // when coming back with the Back button
})();
