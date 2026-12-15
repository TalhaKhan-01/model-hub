/* Model Hub site: motion, the hero tour video, the memory map and install tabs. */
(() => {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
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
    const top = el.getBoundingClientRect().top + scrollY - 80;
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

  /* ---------- hero tour: "Watch the tour" links play it in place ---------- */
  const tour = $("#tour video");
  $$("[data-play]").forEach(a => a.addEventListener("click", e => {
    e.preventDefault();
    scrollToEl($("#tour"), 1).then(() => tour.play().catch(() => {}));
  }));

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
  if (!reduced) {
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
})();
