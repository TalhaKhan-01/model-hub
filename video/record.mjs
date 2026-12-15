// Deterministic 60 fps capture of the running app for the site's narrated hero video.
// A virtual clock is injected before any page script (rAF, performance.now, Date, timers, CSS animations); every
// frame advances it by exactly 1/60 s, waits for two real paints and takes a screenshot, so slow calls (creating a
// model, a test prompt) never show as waiting. Scenes are timed to the narration in build/durations.json.
//
//   python3 -I video/demo_seed.py <demo-home>          # made-up model folder + usage
//   HOME=<demo-home> MH_DATA=<demo-home>/data MH_EXTRA_ROOTS=<demo-home>/projects python3 -I server.py
//   python3 <betadoc>/scripts/narrate.py tts video/     # voice -> video/build/
//   cd video && node record.mjs [--url http://127.0.0.1:8765] && node mix.mjs
import { chromium } from "playwright";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";

const argv = process.argv.slice(2);
const URL_ = argv.includes("--url") ? argv[argv.indexOf("--url") + 1] : "http://127.0.0.1:8765";
const FPS = 60, W = 1280, H = 800;
const DIR = new URL(".", import.meta.url).pathname;
const FRAMES = DIR + "frames/";
const durations = JSON.parse(readFileSync(DIR + "build/durations.json", "utf8"));
const script = JSON.parse(readFileSync(DIR + "script.json", "utf8"));

const CLOCK = () => {
  let now = 0;
  const epoch = Date.now();  // real wall time, so "2 min ago" labels stay true
  const realRAF = window.requestAnimationFrame.bind(window);
  const RealDate = Date;
  let raf = [], rafId = 0, tid = 1;
  const timers = new Map();
  Object.defineProperty(window, "__realRAF", { value: realRAF });
  performance.now = () => now;
  class VDate extends RealDate {
    constructor(...a) { if (a.length) super(...a); else super(epoch + now); }
    static now() { return epoch + now; }
  }
  window.Date = VDate;
  window.requestAnimationFrame = (cb) => { raf.push([++rafId, cb]); return rafId; };
  window.cancelAnimationFrame = (id) => { raf = raf.filter(([i]) => i !== id); };
  window.setTimeout = (fn, ms = 0, ...args) => { const id = tid++; timers.set(id, { at: now + Math.max(0, +ms || 0), fn, args }); return id; };
  window.setInterval = (fn, ms = 0, ...args) => { const id = tid++; timers.set(id, { at: now + Math.max(1, +ms || 0), every: Math.max(1, +ms || 0), fn, args }); return id; };
  window.clearTimeout = window.clearInterval = (id) => timers.delete(id);
  window.__advance = (ms) => {
    const target = now + ms;
    for (;;) {
      let next = null;
      for (const [id, t] of timers) if (t.at <= target && (!next || t.at < next[1].at)) next = [id, t];
      if (!next) break;
      const [id, t] = next;
      now = t.at;
      if (t.every) t.at += t.every; else timers.delete(id);
      try { typeof t.fn === "function" && t.fn(...t.args); } catch (e) { console.error(e); }
    }
    now = target;
    for (const a of document.getAnimations()) {
      if (a.playState === "running") a.pause();
      if (a.playState === "paused") a.currentTime = (Number(a.currentTime) || 0) + ms;
    }
    const q = raf; raf = [];
    for (const [, cb] of q) { try { cb(now); } catch (e) { console.error(e); } }
  };
  window.__cursor = (x, y, down) => {
    let c = document.getElementById("__cur");
    if (!c) {
      c = document.createElement("div");
      c.id = "__cur";
      c.style.cssText = "position:fixed;left:0;top:0;width:26px;height:26px;z-index:2147483647;pointer-events:none;";
      c.innerHTML = '<svg viewBox="0 0 26 26" width="26" height="26"><path d="M3 2 L3 21 L8 16 L12 24 L15.5 22.5 L11.5 14.5 L18.5 14.5 Z" fill="#fff" stroke="#111" stroke-width="1.6" stroke-linejoin="round"/></svg>';
      document.documentElement.appendChild(c);
    }
    c.style.transform = `translate(${x - 3}px, ${y - 2}px) scale(${down ? 0.86 : 1})`;
  };
};

let frame = 0, page;
const cur = { x: W * 0.7, y: H * 0.55, down: false };
async function tick() {
  await page.evaluate(async ({ ms, x, y, down }) => {
    window.__advance(ms);
    window.__cursor(x, y, down);
    await new Promise((r) => window.__realRAF(() => window.__realRAF(r)));
  }, { ms: 1000 / FPS, x: cur.x, y: cur.y, down: cur.down });
  await page.screenshot({ path: `${FRAMES}${String(frame).padStart(6, "0")}.jpg`, type: "jpeg", quality: 90 });
  frame++;
}
const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const n = (sec) => Math.max(1, Math.round(sec * FPS));
async function hold(sec) { for (let i = 0, k = n(sec); i < k; i++) await tick(); }
async function moveTo(x, y, sec = 0.7) {
  const x0 = cur.x, y0 = cur.y, k = n(sec);
  for (let i = 1; i <= k; i++) {
    const e = ease(i / k);
    cur.x = x0 + (x - x0) * e; cur.y = y0 + (y - y0) * e;
    await page.mouse.move(cur.x, cur.y);
    await tick();
  }
}
async function box(sel) {
  const l = page.locator(sel).first();
  await l.waitFor({ state: "visible" });
  await l.scrollIntoViewIfNeeded();
  const b = await l.boundingBox();
  return { x: b.x + Math.min(b.width / 2, 60), y: b.y + b.height / 2 };
}
async function clickOn(sel, sec = 0.6) {
  const p = await box(sel);
  await moveTo(p.x, p.y, sec);
  cur.down = true; await tick(); await tick();
  await page.mouse.click(p.x, p.y);
  cur.down = false; await tick();
}
async function typeIn(sel, text, perChar = 0.05) {
  await clickOn(sel, 0.5);
  await page.locator(sel).fill("");
  for (const ch of text) { await page.keyboard.type(ch); await hold(perChar); }
}
async function scrollTo(y1, sec = 1.0) {
  const y0 = await page.evaluate(() => window.scrollY), k = n(sec);
  for (let i = 1; i <= k; i++) { await page.evaluate((y) => window.scrollTo(0, y), y0 + (y1 - y0) * ease(i / k)); await tick(); }
}
const topOf = (sel, off = 90) => page.evaluate(({ sel, off }) => document.querySelector(sel).getBoundingClientRect().top + scrollY - off, { sel, off });
// real time passes, virtual time doesn't: waits for the app's slow calls without showing them
async function until(fn, arg, sec = 300) {
  for (let i = 0; i < sec * 4; i++) {
    await page.evaluate(() => window.__advance(0));
    if (await page.evaluate(fn, arg)) return;
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error("timed out waiting: " + fn);
}
async function settle(k = 20) { for (let i = 0; i < k; i++) await page.evaluate(() => window.__advance(1000 / 60)); }
async function tab(t) {
  await clickOn(`#tabs button[data-t="${t}"]`, 0.7);
  await page.evaluate(() => scrollTo(0, 0));
  await settle(4);
}

const SCENES = {
  async intro() {
    await page.goto(URL_ + "/#overview", { waitUntil: "load" });
    await until(() => document.querySelector("#gauges .big") && !document.querySelector("#loaded").textContent.includes("collecting"));
    await settle();
    await hold(1.2);
    const g = await box("#gauges");
    await moveTo(g.x + 120, g.y, 1.4);
  },
  async overview(slot) {
    const l = await box("#loaded");
    await moveTo(l.x + 260, l.y, 1.2);
    await hold(Math.max(0.5, slot / 2 - 1.5));
    const g = await box("#gauges");
    await moveTo(g.x + 420, g.y + 10, 1.2);
  },
  async models(slot) {
    await tab("models");
    await until(() => document.querySelectorAll("#inv tr").length > 5);
    await settle(4);
    await hold(0.8);
    await scrollTo(await topOf("#inv", 120), 1.6);
    const rows = await page.locator("#inv tr").count();
    for (const i of [3, 6, rows - 2]) {
      const p = await box(`#inv tr:nth-child(${i}) .path`);
      await moveTo(p.x + 40, p.y, 0.9);
      await hold(0.4);
    }
  },
  async configure() {
    await tab("configure");
    await until(() => document.querySelector("#c_mf").textContent.includes("FROM"));
    await settle(4);
    await clickOn('#c_presets button[data-p="Coding"]', 0.8);
    await typeIn("#p_num_ctx", "16384", 0.08);
    await typeIn("#c_system", "Review Python code. Answer in short bullets.", 0.025);
    await settle(30);
  },
  async fit(slot) {
    await until(() => document.querySelector("#c_memtxt").textContent.includes("16,384"));
    await settle(4);
    await page.evaluate(() => scrollTo(0, 0));
    const m = await box("#c_mem");
    await moveTo(m.x + 300, m.y, 1.0);
    await hold(Math.max(0.6, slot - 3.5));
    const t = await box("#c_memtxt .pill");
    await moveTo(t.x, t.y, 0.8);
  },
  async try() {
    await typeIn("#c_name", "coder-strict", 0.06);
    await clickOn("#c_create", 0.5);
    await until(() => document.querySelector("#c_trym").value === "coder-strict");
    await settle(10);
    await clickOn("#c_try", 0.7);
    await until(() => document.querySelector("#c_trystat").textContent.includes("tokens/s"), undefined, 600);
    await settle(4);
    const s = await box("#c_trystat");
    await moveTo(s.x + 120, s.y, 0.9);
    await hold(0.8);
    const r = await box("#c_reply");
    await moveTo(r.x + 200, r.y + 20, 0.9);
  },
  async usage(slot) {
    await tab("usage");
    await until(() => document.querySelectorAll("#byCaller tr").length > 2);
    await settle(4);
    await scrollTo(await topOf("#byModel", 140), 1.0);
    const c = await box("#byCaller");
    await moveTo(c.x + 160, c.y, 1.0);
    await hold(Math.max(0.5, slot - 3.5));
  },
  async auto() {
    await tab("overview");
    await scrollTo(await topOf("#guardCard", 200), 1.0);
    await clickOn("#autoRow .switch", 0.8);
    await until(() => document.querySelector("#autoState").textContent.includes("on") && document.querySelector("#autoLog").textContent.length > 10);
    await settle(4);
    const a = await box("#autoLog");
    await moveTo(a.x + 200, a.y, 1.0);
  },
  async cleanup() {
    await tab("cleanup");
    await until(() => document.querySelectorAll("#dups tr").length > 1);
    await settle(4);
    const d = await box("#dups");
    await moveTo(d.x + 200, d.y + 10, 1.0);
    await hold(0.8);
    await scrollTo(await topOf("#unused", 160), 1.2);
    const u = await box("#unused");
    await moveTo(u.x + 160, u.y + 20, 0.9);
  },
  async outro() {
    await tab("overview");
    await hold(0.6);
    const g = await box("#gauges");
    await moveTo(g.x + 200, g.y - 60, 1.2);
  },
};

rmSync(FRAMES, { recursive: true, force: true });
mkdirSync(FRAMES, { recursive: true });
const browser = await chromium.launch({ channel: "chrome", headless: true });
const ctx = await browser.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1 });
await ctx.addInitScript(CLOCK);
page = await ctx.newPage();
page.on("pageerror", (e) => console.error("page error:", String(e)));
page.on("console", (m) => m.type() === "error" && console.error("console:", m.text()));
const pad = durations.pad ?? 0.7, timing = [];
for (const sc of script.scenes) {
  const slot = durations.scenes[sc.id] + pad, target = Math.round(slot * FPS), start = frame;
  await SCENES[sc.id](slot);
  if (frame - start > target) console.warn(`scene ${sc.id}: actions took ${((frame - start) / FPS).toFixed(2)} s, voice slot is ${slot.toFixed(2)} s`);
  while (frame - start < target) await tick();
  timing.push({ id: sc.id, frames: frame - start, start: start / FPS });
  console.log(`${sc.id.padEnd(10)} ${String(frame - start).padStart(5)} frames`);
}
await browser.close();
writeFileSync(DIR + "build/timing.json", JSON.stringify({ fps: FPS, scenes: timing }, null, 1));
console.log("frames", frame);
