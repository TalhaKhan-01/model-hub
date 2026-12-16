/* Model Hub site: theme, one staged entrance, tiles that follow the tour video, small live demos, copy, memory map. */
(() => {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const root = document.documentElement;
  root.classList.add("js");

  /* ---------- theme: same choice key as the app ---------- */
  const store = t => { try { localStorage.setItem("mh-theme", t); } catch (e) { /* private mode */ } };
  $$("[data-theme-toggle]").forEach(b => b.addEventListener("click", () => {
    const t = root.dataset.theme === "dark" ? "light" : "dark";
    root.dataset.theme = t; store(t);
  }));

  /* ---------- entrance: what is on screen rises once, 70 ms apart; the rest when it arrives ---------- */
  const rises = $$(".rise");
  if (reduced) rises.forEach(el => el.classList.add("in"));
  else {
    const io = new IntersectionObserver(es => es.forEach(e => {
      if (!e.isIntersecting) return;
      e.target.style.transitionDelay = Math.min(rises.indexOf(e.target), 8) * 70 + "ms";
      e.target.classList.add("in"); io.unobserve(e.target);
    }), { threshold: 0.08 });
    rises.forEach(el => io.observe(el));
  }

  /* ---------- tile spotlight follows the pointer ---------- */
  $$(".tile").forEach(t => t.addEventListener("pointermove", e => {
    const r = t.getBoundingClientRect();
    t.style.setProperty("--mx", e.clientX - r.left + "px"); t.style.setProperty("--my", e.clientY - r.top + "px");
  }));

  /* ---------- copy ---------- */
  $$("[data-copy]").forEach(b => b.addEventListener("click", async () => {
    const label = b.textContent;
    try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = "Copied"; }
    catch (e) { b.textContent = "Select and copy"; }
    setTimeout(() => { b.textContent = label; }, 2000);
  }));

  /* ---------- bars grow once when seen ---------- */
  const once = (el, fn) => {
    if (!el) return;
    if (reduced) return fn();
    const o = new IntersectionObserver(([e]) => { if (e.isIntersecting) { fn(); o.disconnect(); } }, { threshold: 0.3 });
    o.observe(el);
  };
  once($(".bars"), () => $(".bars").classList.add("in"));

  /* ---------- the tour: the tile of the feature on screen lights up (cue ids from the captions file) ---------- */
  const video = $("[data-sync] video");
  if (video) {
    const tiles = $$("[data-cue]");
    const light = id => tiles.forEach(t => t.classList.toggle("live", !!id && t.dataset.cue.split(" ").includes(id)));
    const hook = () => {
      const track = video.textTracks[0];
      if (!track) return;
      if (track.mode === "disabled") track.mode = "hidden";  // cues still fire when captions are switched off
      track.addEventListener("cuechange", () => light(track.activeCues[0] ? track.activeCues[0].id : ""));
    };
    video.textTracks.length ? hook() : video.addEventListener("loadedmetadata", hook, { once: true });
    video.addEventListener("ended", () => light(""));
  }

  /* ---------- live demos: loop only while visible, never with reduced motion ---------- */
  const demos = [];
  const demo = (el, every, step) => { if (el) demos.push({ el, every, step, t: 0, seen: false }); };
  const tileOf = el => el.closest(".tile") || el;

  const gpu = $("[data-gpu]"), gpuBar = $("[data-gpu-bar]");
  const GPU = [2.6, 2.6, 3.4, 0.4, 1.9];  // GB of a 4 GB laptop GPU: a model, a render squeezes in, the guard frees it
  let gi = 0;
  demo(gpu, 2600, () => { gi = (gi + 1) % GPU.length; gpu.firstChild.textContent = GPU[gi].toFixed(1) + " "; gpuBar.style.width = GPU[gi] / 4 * 100 + "%"; gpuBar.classList.toggle("amber", GPU[gi] > 3.2); });

  const fit = $("[data-fit]");
  const FITS = [  // weights, context memory (GB), verdict on a 4 GB GPU: (weights + context) x 1.1 against ~3.9 GB
    ["llama3.2:3b at 4k: weights 2.02 GB + context 0.47 GB", 2.02, 0.47, "fits"],
    ["qwen2.5-coder:7b at 8k: weights 4.68 GB + context 0.44 GB", 4.68, 0.44, "spills"]];
  let fi = 1;
  demo(fit, 3200, () => {
    fi = (fi + 1) % FITS.length;
    const [text, w, kv, v] = FITS[fi], scale = Math.max(4, (w + kv) * 1.1);
    fit.style.width = w / scale * 100 + "%"; $("[data-fit-kv]").style.width = kv / scale * 100 + "%";
    $("[data-fit-text]").textContent = text;
    const p = $("[data-fit-verdict]"); p.textContent = v; p.classList.toggle("warn", v !== "fits");
  });

  const count = $("[data-count]");
  let tokens = 2048;
  demo(count, 900, () => { tokens += 40 + Math.round(Math.random() * 180); count.textContent = tokens.toLocaleString("en"); });

  const LOG = [["loaded", "qwen2.5-coder:7b · on call"], ["unloaded", "llama3.2:3b · idle longest"], ["kept", "nomic-embed-text · pinned"],
    ["unloaded", "phi3:mini · idle 10 min"], ["loaded", "llama3.2:3b · called by notes-app"], ["unloaded", "qwen2.5-coder:7b · render needs the GPU"],
    ["restored", "qwen2.5-coder:7b · GPU clear for 30 s"]];
  let li = 3;
  $$("[data-log]").forEach(log => demo(log, 2400, () => {
    const [verb, what] = LOG[li++ % LOG.length], row = document.createElement("li");
    const b = row.appendChild(document.createElement("b")), sp = row.appendChild(document.createElement("span"));
    b.textContent = verb; sp.textContent = what; if (verb === "unloaded") b.className = "out";
    log.prepend(row); while (log.children.length > 3) log.lastElementChild.remove();
  }));

  if (!reduced && demos.length) {
    const vo = new IntersectionObserver(es => es.forEach(e => { const d = demos.find(x => tileOf(x.el) === e.target); if (d) d.seen = e.isIntersecting; }));
    demos.forEach(d => vo.observe(tileOf(d.el)));
    let last = performance.now();
    const tick = now => {
      const dt = now - last; last = now;
      if (!document.hidden) demos.forEach(d => { if (d.seen && (d.t += dt) >= d.every) { d.t = 0; d.step(); } });
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  /* ---------- memory map (How it works) ---------- */
  const track = $(".vram-track");
  if (track) {
    const GB = 4.0, SYS = 0.12;
    const STATES = [{ llm: 0, job: 0 }, { llm: 2.6, job: 0 }, { llm: 2.6, job: 1.28, squeeze: true },
      { llm: 0, job: 1.28 }, { llm: 0, job: 1.8 }, { llm: 2.6, job: 0 }];
    const steps = $$(".mem-steps li"), caption = $("[data-mem-caption]"), counter = $("[data-mem-count]");
    const llm = $('[data-blk="llm"]'), job = $('[data-blk="job"]'), free = $("[data-free]"), freeLabel = $("[data-free-label]");
    let mem = -1;
    const setMem = i => {
      i = Math.max(0, Math.min(STATES.length - 1, i));
      if (i === mem) return;
      mem = i;
      const s = STATES[i], x0 = SYS / GB;
      llm.style.setProperty("--x", x0); llm.style.setProperty("--w", s.llm / GB);
      job.style.setProperty("--x", x0 + s.llm / GB); job.style.setProperty("--w", s.job / GB);
      llm.classList.toggle("on", s.llm > 0); job.classList.toggle("on", s.job > 0.5);
      const left = Math.max(0, GB - SYS - s.llm - s.job);
      freeLabel.textContent = left < 1 ? `${Math.round(left * 1000)} MB free` : `${left.toFixed(1)} GB free`;
      free.classList.toggle("tight", left < 0.5);
      track.classList.toggle("squeeze", !!s.squeeze && !reduced);
      caption.textContent = steps[i].textContent;
      counter.textContent = `${i + 1} of ${STATES.length}`;
    };
    setMem(0);
    $("[data-mem-prev]").addEventListener("click", () => setMem(mem - 1));
    $("[data-mem-next]").addEventListener("click", () => setMem(mem + 1));
    if (!reduced) {
      const so = new IntersectionObserver(es => es.forEach(e => e.isIntersecting && setMem(+e.target.dataset.step)),
        { rootMargin: "-45% 0px -45% 0px" });
      steps.forEach(li => so.observe(li));
    }
  }
})();
