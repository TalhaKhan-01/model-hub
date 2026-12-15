/* Model Hub site: motion, the memory map, install tabs and the showreel mode (?reel). */
(() => {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const params = new URLSearchParams(location.search);
  const REEL = params.has("reel");
  document.documentElement.classList.add("js");

  /* ---------- repo links (set in config.js before publishing) ---------- */
  const repo = ((window.MH_SITE || {}).repo || "").replace(/\/$/, "");
  const repoShown = repo ? repo.replace(/^https?:\/\//, "") : "github.com/…/model-hub";
  $$("[data-repo]").forEach(a => { a.href = repo || "#install"; });
  $$("[data-repo-path]").forEach(a => { a.href = repo ? repo + a.dataset.repoPath : "#fineprint"; });
  $$("[data-repo-text]").forEach(e => { e.textContent = repo || repoShown; });
  $$("[data-copy]").forEach(b => { b.dataset.copy = b.dataset.copy.replace("REPO", repo || "<repo-url>"); });

  /* ---------- smooth scroll ---------- */
  let lenis = null;
  if (!reduced && window.Lenis) {
    lenis = new window.Lenis({ lerp: 0.09, smoothWheel: true, anchors: { offset: -80 } });
    const raf = t => { lenis.raf(t); requestAnimationFrame(raf); };
    requestAnimationFrame(raf);
  }
  const scrollToEl = (el, duration = 2) => new Promise(done => {
    const top = el.getBoundingClientRect().top + scrollY - (REEL ? 24 : 80);
    if (lenis) lenis.scrollTo(top, { duration, easing: t => 1 - Math.pow(1 - t, 4), force: true, lock: true, onComplete: done });
    else { scrollTo(0, top); done(); }
  });

  /* ---------- reveals: siblings arrive 60 ms apart ---------- */
  const io = new IntersectionObserver(entries => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      const sibs = $$(".reveal", e.target.parentElement);
      e.target.style.transitionDelay = Math.max(0, sibs.indexOf(e.target)) * 60 + "ms";
      e.target.classList.add("in");
      io.unobserve(e.target);
    }
  }, { rootMargin: "0px 0px -8% 0px", threshold: 0.12 });
  $$(".reveal").forEach(el => (reduced ? el.classList.add("in") : io.observe(el)));

  /* bars are data: they grow once when seen */
  const once = (el, fn, threshold = 0.35) => {
    const o = new IntersectionObserver(([e]) => { if (e.isIntersecting) { fn(); o.disconnect(); } }, { threshold });
    o.observe(el);
  };
  const bars = $(".bars");
  if (bars) reduced ? bars.classList.add("in") : once(bars, () => bars.classList.add("in"));

  /* counter in the usage example */
  const counter = $("[data-count]");
  if (counter) {
    const target = +counter.dataset.count;
    const run = () => {
      if (reduced) { counter.textContent = target; return; }
      const t0 = performance.now();
      const step = t => { const k = Math.min(1, (t - t0) / 1400); counter.textContent = Math.round(target * (1 - Math.pow(1 - k, 3))); if (k < 1) requestAnimationFrame(step); };
      requestAnimationFrame(step);
    };
    once(counter, run, 0.6);
  }

  /* ---------- hero: a dashboard that is visibly alive ---------- */
  const feed = $("[data-feed]");
  const calls = [
    ["test-runner", "204", "10.0/s"], ["notes-app", "38", "12.4/s"], ["editor", "512", "9.6/s"],
    ["test-runner", "226", "9.4/s"], ["search-index", "embed", "0.4 s"], ["editor", "91", "11.8/s"]];
  let ci = 0;
  const addCall = () => {
    const [app, tok, spd] = calls[ci++ % calls.length];
    const li = document.createElement("li");
    li.innerHTML = `<span></span><span></span><span></span>`;
    li.children[0].textContent = app; li.children[1].textContent = tok; li.children[2].textContent = spd;
    feed.prepend(li);
    while (feed.children.length > 4) feed.lastElementChild.remove();
  };
  const nums = { vram: $('[data-num="vram"]'), util: $('[data-num="util"]'), ram: $('[data-num="ram"]'), ttl: $('[data-num="ttl"]') };
  const barsOf = { vram: $('[data-bar="vram"]'), util: $('[data-bar="util"]'), ram: $('[data-bar="ram"]') };
  let ttl = 298;
  const tick = () => {
    const util = Math.round(18 + Math.random() * 40), ram = (7.2 + Math.random() * 0.5).toFixed(1);
    nums.util.textContent = util; barsOf.util.style.setProperty("--v", util / 100);
    nums.ram.textContent = ram; barsOf.ram.style.setProperty("--v", ram / 15);
  };
  if (feed) {
    for (let i = 0; i < 3; i++) addCall();
    if (!reduced) {
      setInterval(addCall, 2600);
      setInterval(tick, 1800);
      setInterval(() => { ttl = ttl > 1 ? ttl - 1 : 300; nums.ttl.textContent = `${Math.floor(ttl / 60)}:${String(ttl % 60).padStart(2, "0")}`; }, 1000);
    }
  }

  /* ---------- memory map ---------- */
  const GB = 4.0, SYS = 0.12;           // a 4 GB GPU; the desktop keeps ~120 MB
  const STATES = [                        // gigabytes held by the model and the render
    { llm: 0, job: 0 }, { llm: 2.6, job: 0 }, { llm: 2.6, job: 1.28, squeeze: true },
    { llm: 0, job: 1.28 }, { llm: 0, job: 1.8 }, { llm: 2.6, job: 0 }];
  const steps = $$(".mem-steps li");
  const caption = $("[data-mem-caption]"), count = $("[data-mem-count]");
  const llm = $('[data-blk="llm"]'), job = $('[data-blk="job"]'), free = $("[data-free]"), freeLabel = $("[data-free-label]");
  const track = $(".vram-track");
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
    count.textContent = `${i + 1} of ${STATES.length}`;
  };
  setMem(0);
  $("[data-mem-prev]").addEventListener("click", () => setMem(mem - 1));
  $("[data-mem-next]").addEventListener("click", () => setMem(mem + 1));
  if (!reduced && !REEL) {
    const so = new IntersectionObserver(es => es.forEach(e => e.isIntersecting && setMem(+e.target.dataset.step)),
      { rootMargin: "-45% 0px -45% 0px" });
    steps.forEach(li => so.observe(li));
  }

  /* ---------- install tabs (arrow keys move between them) ---------- */
  const tabs = $$('[role="tab"]');
  const select = t => {
    tabs.forEach(o => { const on = o === t; o.setAttribute("aria-selected", on); o.tabIndex = on ? 0 : -1; $("#" + o.getAttribute("aria-controls")).hidden = !on; });
    t.focus();
  };
  tabs.forEach((t, i) => {
    t.addEventListener("click", () => select(t));
    t.addEventListener("keydown", e => {
      const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (d) { e.preventDefault(); select(tabs[(i + d + tabs.length) % tabs.length]); }
    });
  });

  /* ---------- copy ---------- */
  $$("[data-copy]").forEach(b => b.addEventListener("click", async () => {
    const label = b.textContent;
    try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = "Copied"; }
    catch { b.textContent = "Select and copy the command"; }
    setTimeout(() => { b.textContent = label; }, 2200);
  }));

  /* ---------- showreel: the page plays itself as a timed film ---------- */
  if (!REEL) return;
  document.body.classList.add("reel");
  scrollTo(0, 0);
  const sleep = ms => new Promise(r => setTimeout(r, reduced ? Math.min(ms, 1200) : ms));
  const cap = $("[data-reel-caption]"), prog = $("[data-reel-progress]");
  const openCard = $(".reel-open"), endCard = $(".reel-end");
  const say = async (text, ms) => { cap.textContent = text; cap.classList.add("show"); await sleep(ms); cap.classList.remove("show"); await sleep(350); };
  const exit = () => { location.href = location.pathname; };
  addEventListener("keydown", e => { if (e.key === "Escape") exit(); });
  addEventListener("click", exit);

  const SCENES = [
    async () => { openCard.classList.add("show"); await sleep(3400); openCard.classList.remove("show"); await sleep(700); },
    async () => { await say("Every model on your machine, live: memory, load, and who is calling.", 5200); },
    async () => { await scrollToEl($("#problem"), 2.2); await say("Models hide in five places.", 4200); },
    async () => {
      await scrollToEl($("#memory"), 2.2); await sleep(900);
      for (let i = 1; i < STATES.length; i++) { setMem(i); await sleep(i === 2 ? 3400 : 2900); }
    },
    async () => { await scrollToEl($("#features"), 2.4); await say("A list of every model, wherever it lives.", 3600); },
    async () => { await scrollToEl($(".feat:nth-of-type(2)"), 1.6); await say("Which app called which model, and what you can delete.", 4000); },
    async () => { await scrollToEl($("#install"), 2.2); await say("Three steps. No package manager.", 3800); },
    async () => { await scrollToEl($("#fineprint"), 2); await say("Loopback only. Trash, not delete.", 3600); },
    async () => { endCard.classList.add("show"); await sleep(5200); },
  ];
  const TOTAL = 66000; // one pass measured headless at about 66 s, for the progress line
  const play = async () => {
    const t0 = performance.now();
    const p = setInterval(() => prog.style.transform = `scaleX(${Math.min(1, (performance.now() - t0) / TOTAL)})`, 100);
    setMem(0);
    for (const scene of SCENES) await scene();
    clearInterval(p); prog.style.transform = "scaleX(1)";
    document.documentElement.dataset.reelDone = "1";
    if (params.has("loop")) { endCard.classList.remove("show"); scrollTo(0, 0); lenis && lenis.scrollTo(0, { immediate: true, force: true }); await sleep(800); play(); }
  };
  addEventListener("load", () => setTimeout(play, 500));
})();
