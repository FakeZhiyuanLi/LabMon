// Take the guide's and the website's screenshots from `labmon demo` (made-up nodes, projects and agents).
//
// Needs Node 22+ (built-in WebSocket) and a Chrome or Chromium started with remote debugging, for example:
//
//   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --remote-debugging-port=9222 \
//       --user-data-dir="$(mktemp -d)" --hide-scrollbars about:blank &
//   python3 scripts/demo.py &                  # http://127.0.0.1:8190/; wait ~5 minutes, until its alerts fire
//   node guide/scripts/screenshots.mjs         # writes guide/src/assets/screens/*.jpg and site/*.jpg
//
// LABMON_URL (default http://127.0.0.1:8190) is the demo as that browser reaches it; CHROME_URL (default
// http://127.0.0.1:9222) is the browser's debugging address. Name shots as arguments to take only those.
// Every shot is 1440 x 900 CSS pixels (the node table 1680) in the dark theme. Close-ups are taken at twice the
// resolution and named *-closeup.jpg; the guide's CSS shows them at about their real size. The website's shots
// (site-*, written to site/ and used by the README too) are 1600 x 1000, the size site/index.html declares.

import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const LABMON = (process.env.LABMON_URL || "http://127.0.0.1:8190").replace(/\/$/, "");
const CHROME = (process.env.CHROME_URL || "http://127.0.0.1:9222").replace(/\/$/, "");
const OUT = join(dirname(fileURLToPath(import.meta.url)), "..", "src", "assets", "screens");
const SITE = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "site");
const WIDTH = 1440, HEIGHT = 900;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class Page {
  static async open() {
    const target = await (await fetch(`${CHROME}/json/new?about:blank`, { method: "PUT" })).json();
    const page = new Page(target);
    await page.ready;
    await page.send("Page.enable");
    await page.send("Runtime.enable");
    await page.size(WIDTH, HEIGHT);
    await page.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }, { name: "prefers-reduced-motion", value: "reduce" }] });
    return page;
  }
  constructor(target) {
    this.id = target.id;
    this.next = 1;
    this.waiting = new Map();
    this.socket = new WebSocket(target.webSocketDebuggerUrl);
    this.ready = new Promise((resolve, reject) => {
      this.socket.onopen = resolve;
      this.socket.onerror = () => reject(new Error("cannot reach the browser at " + CHROME));
    });
    this.socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      const pending = this.waiting.get(message.id);
      if (!pending) return;
      this.waiting.delete(message.id);
      message.error ? pending.reject(new Error(message.error.message)) : pending.resolve(message.result);
    };
  }
  async size(width, height) {
    this.width = width;
    this.height = height;
    await this.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
  }
  send(method, params = {}) {
    const id = this.next++;
    this.socket.send(JSON.stringify({ id, method, params }));
    return new Promise((resolve, reject) => this.waiting.set(id, { resolve, reject }));
  }
  async eval(expression) {
    const result = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (result.exceptionDetails) throw new Error(`${expression.slice(0, 80)}: ${result.exceptionDetails.exception?.description || result.exceptionDetails.text}`);
    return result.result.value;
  }
  async waitFor(selector, timeout = 10000) {
    const until = Date.now() + timeout;
    while (Date.now() < until) {
      try {
        if (await this.eval(`!!document.querySelector(${JSON.stringify(selector)})`)) return;
      } catch {
        // the page is still loading
      }
      await sleep(150);
    }
    throw new Error(`no ${selector} after ${timeout} ms`);
  }
  // A fresh load of a route, with the browser's saved view settings cleared, once its data is in.
  async go(route, selector = "#view > *") {
    await this.send("Storage.clearDataForOrigin", { origin: new URL(LABMON).origin, storageTypes: "local_storage,session_storage" });
    await this.send("Page.navigate", { url: `${LABMON}/?shot=${this.next}${route}` });
    await sleep(500);
    await this.waitFor(selector);
    await sleep(1200);
  }
  async rect(selector) {
    const r = await this.eval(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); if (!e) return null;
      const b = e.getBoundingClientRect(); return { x: b.left, y: b.top, width: b.width, height: b.height }; })()`);
    if (!r) throw new Error(`no ${selector}`);
    return r;
  }
  async click(selector) {
    await this.eval(`document.querySelector(${JSON.stringify(selector)}).click(), true`);
    await sleep(700);
  }
  async hover(x, y) {
    await this.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
    await sleep(400);
  }
  // The window as it is, or a close-up of `clip` (window coordinates) at twice the resolution. Nothing keeps focus,
  // so no focus ring shows.
  async shot(name, clip = null, folder = OUT) {
    const params = { format: "jpeg", quality: 84 };
    const scroll = await this.eval("document.activeElement?.blur?.(), [scrollX, scrollY]");
    if (clip) {
      const x = Math.max(0, Math.floor(clip.x)), y = Math.max(0, Math.floor(clip.y));
      params.clip = { x: x + scroll[0], y: y + scroll[1], width: Math.min(this.width - x, Math.ceil(clip.width)),
        height: Math.min(this.height - y, Math.ceil(clip.height)), scale: 2 };
    }
    const { data } = await this.send("Page.captureScreenshot", params);
    await writeFile(join(folder, `${name}.jpg`), Buffer.from(data, "base64"));
    console.log(`${name}.jpg`);
  }
  async close() {
    this.socket.close();
    await fetch(`${CHROME}/json/close/${this.id}`).catch(() => {});
  }
}

const pad = (r, by) => ({ x: r.x - by, y: r.y - by, width: r.width + 2 * by, height: r.height + 2 * by });

const SHOTS = {
  // The home page: status, totals, what needs attention, alerts, charts and nodes.
  home: async (p) => { await p.go("#home", ".stat-open"); await p.shot("home"); },
  // A total opened into its breakdown panel.
  breakdown: async (p) => { await p.go("#home", ".stat-open"); await p.click('[data-total="cpu"]'); await p.waitFor("#detail[open]"); await sleep(800); await p.shot("breakdown"); },
  // A node's chart in the side panel, read with the pointer.
  chart: async (p) => {
    await p.go("#nodes/gpu/cpu", "#detail[open] svg");
    await sleep(800);
    const r = await p.eval(`(() => { const svgs = [...document.querySelectorAll("#detail svg")].map((s) => s.getBoundingClientRect()).sort((a, b) => b.width * b.height - a.width * a.height);
      const b = svgs[0]; return { x: b.left, y: b.top, width: b.width, height: b.height }; })()`);
    await p.hover(r.x + r.width * 0.68, r.y + r.height * 0.5);
    await p.shot("chart");
  },
  // Search in the top bar.
  search: async (p) => {
    await p.go("#home", ".stat-open");
    await p.eval(`(() => { const i = document.querySelector("#jump"); i.focus(); i.value = "media"; i.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`);
    await sleep(600);
    const list = await p.rect("#jump-results");
    await p.shot("search-closeup", { x: list.x - 24, y: 0, width: list.width + 48, height: list.y + list.height + 24 });
  },
  // Customize: this browser's own view settings.
  customize: async (p) => { await p.go("#home", ".stat-open"); await p.click("#settings-open"); await p.waitFor("#settings[open]"); await sleep(500); await p.shot("customize-closeup", pad(await p.rect("#settings"), 16)); },
  // Wider, so the node table shows every column.
  nodes: async (p) => {
    await p.size(1680, HEIGHT);
    try { await p.go("#nodes", "#view table, #view .node-card, #view [data-node]"); await p.shot("nodes"); } finally { await p.size(WIDTH, HEIGHT); }
  },
  node: async (p) => { await p.go("#nodes/gpu", "#view [data-metric]"); await p.shot("node"); },
  services: async (p) => { await p.go("#services", "#view table, #view li"); await p.shot("services"); },
  agents: async (p) => { await p.go("#agents", "[data-agent-open]"); await p.shot("agents"); },
  // An agent card with the hover card of one stretch of its strip.
  "agents-hover": async (p) => {
    await p.go("#agents", "[data-agent-open]");
    const card = '[data-agent-id="gpu:claude:a1f3c9"]';
    await p.eval(`document.querySelector('${card}').scrollIntoView({ block: "center" }), true`);
    await sleep(300);
    const seg = await p.eval(`(() => { const s = [...document.querySelectorAll('${card} .seg-working')].pop().getBoundingClientRect(); return { x: s.left + s.width / 2, y: s.top + s.height / 2 }; })()`);
    await p.hover(seg.x, seg.y);
    const c = await p.rect(card), tip = await p.rect("#agent-tip");
    const top = Math.min(c.y, tip.y), left = Math.min(c.x, tip.x), right = Math.max(c.x + c.width, tip.x + tip.width);
    await p.shot("agents-hover-closeup", pad({ x: left, y: top, width: right - left, height: c.y + c.height - top }, 16));
  },
  "agents-panel": async (p) => { await p.go("#agents", "[data-agent-open]"); await p.click('[data-agent-id="gpu:claude:a1f3c9"]'); await p.waitFor("#detail[open] .agent-events"); await sleep(600); await p.shot("agents-panel"); },
  projects: async (p) => { await p.go("#projects", "[data-project-open]"); await p.shot("projects"); },
  "project-panel": async (p) => { await p.go("#projects", "[data-project-open]"); await p.click("[data-project-open]"); await p.waitFor("#detail[open]"); await sleep(600); await p.shot("project-panel"); },
  layout: async (p) => { await p.go("#layout", "#view [data-layout], #view input"); await sleep(800); await p.shot("layout"); },
  settings: async (p) => { await p.go("#settings/config", "#view [data-setting], #view input"); await sleep(600); await p.shot("settings"); },
};

// The website's two pictures, at the size its page declares.
async function sitewide(p, take) {
  await p.size(1600, 1000);
  try { await take(); } finally { await p.size(WIDTH, HEIGHT); }
}
SHOTS["site-home"] = (p) => sitewide(p, async () => { await p.go("#home", ".stat-open"); await p.shot("screenshot", null, SITE); });
// The CPU breakdown, hovering the busiest node's 24-hour chart.
SHOTS["site-breakdown"] = (p) => sitewide(p, async () => {
  await p.go("#home", ".stat-open");
  await p.click('[data-total="cpu"]');
  await p.waitFor("#detail[open] svg");
  await sleep(800);
  const r = await p.eval(`(() => { const s = [...document.querySelectorAll("#detail svg")].map((e) => e.getBoundingClientRect()).filter((b) => b.width > 300)[0];
    return { x: s.left, y: s.top, width: s.width, height: s.height }; })()`);
  await p.hover(r.x + r.width * 0.62, r.y + r.height * 0.5);
  await p.shot("breakdown", null, SITE);
});

const wanted = process.argv.slice(2);
const unknown = wanted.filter((name) => !SHOTS[name]);
if (unknown.length) {
  console.error(`unknown shots: ${unknown.join(", ")}; known: ${Object.keys(SHOTS).join(", ")}`);
  process.exit(2);
}
await mkdir(OUT, { recursive: true });
const page = await Page.open();
try {
  for (const name of wanted.length ? wanted : Object.keys(SHOTS)) await SHOTS[name](page);
} finally {
  await page.close();
}
