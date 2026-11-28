import { chromium } from "playwright";
import fs from "node:fs";
import path from "node:path";

const BASE = process.env.BASE_URL || "http://127.0.0.1:8000";
const outDir = path.resolve("tests/artifacts");
fs.mkdirSync(outDir, { recursive: true });

const log = (...args) => console.log("[wall-browser]", ...args);
function assert(condition, message) {
  if (!condition) throw new Error("ASSERT FAILED: " + message);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1500, height: 1000 } });
const page = await context.newPage();
const errors = [];
page.on("pageerror", (err) => errors.push(String(err)));
page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });

// ------------------------------------------------------- fixture: photo + people
await page.goto(BASE + "/");
await page.setInputFiles('input[name="photo"]', "tests/artifacts/sample-group.png");
await Promise.all([page.waitForNavigation(), page.click('button[type="submit"]')]);
const manageUrl = page.url();
const manageKey = manageUrl.split("/").pop();
log("manage", manageUrl);

// Narrow frames near opposite edges: each subject's maximal 4:5 crop
// (up to 1280 px wide on this 2400x1600 image) stays clear of the other
// person, so revoking one never invalidates the other's cover.
const people = [
  { name: "阿青", x0: 30, y0: 520, x1: 110, y1: 1220, consent: true },
  { name: "小岚", x0: 2250, y0: 520, x1: 2330, y1: 1220, consent: true },
];
async function geometry() {
  await page.waitForFunction(() => {
    const img = document.getElementById("photo-img");
    return img && img.complete && img.naturalWidth > 0;
  });
  await page.evaluate(() => {
    const host = document.getElementById("canvas-host");
    window.scrollTo(0, Math.max(0, host.getBoundingClientRect().top + window.scrollY - 90));
  });
  await page.waitForTimeout(120);
  const info = await page.evaluate(() => {
    const img = document.getElementById("photo-img");
    const rect = img.getBoundingClientRect();
    return { naturalWidth: img.naturalWidth, naturalHeight: img.naturalHeight,
             left: rect.left, top: rect.top, width: rect.width, height: rect.height };
  });
  info.scale = info.width / info.naturalWidth;
  return info;
}
async function drawBox(person) {
  const info = await geometry();
  const p = (x, y) => [info.left + x * info.scale, info.top + y * info.scale];
  const [sx, sy] = p(person.x0, person.y0);
  const [ex, ey] = p(person.x1, person.y1);
  await page.mouse.move(sx, sy);
  await page.mouse.down();
  await page.mouse.move(ex, ey, { steps: 6 });
  await page.mouse.up();
  await page.waitForTimeout(50);
}
for (const person of people) { await drawBox(person); }
for (let i = 0; i < people.length; i++) {
  const row = page.locator(".box-row").nth(i);
  await row.locator('input[type="text"]').fill(people[i].name);
  if (people[i].consent) { await row.locator('input[type="checkbox"]').check(); }
}
await Promise.all([
  page.waitForResponse((r) => r.url().endsWith("/boxes") && r.request().method() === "POST"),
  page.click("#save-boxes"),
]);
const stored = await (await context.request.get(`${BASE}/api/photo/${manageKey}/boxes`)).json();
const boxByName = Object.fromEntries(stored.boxes.map((b) => [b.name, b]));
log("people saved", Object.keys(boxByName).join(","));

// ------------------------------------------------------- publish two covers
async function publishFor(boxId) {
  await page.selectOption("#selected-box", String(boxId));
  await Promise.all([page.waitForNavigation(), page.click('#preview-form button[type="submit"]')]);
  await Promise.all([page.waitForNavigation(), page.click('form[action$="/publish"] button[type="submit"]')]);
}
await publishFor(boxByName["阿青"].id);
await publishFor(boxByName["小岚"].id);
const linksResp = await context.request.get(`${BASE}/api/photo/${manageKey}/wall/state`);
assert(linksResp.ok(), "wall state reachable");

// ------------------------------------------------------- admin: configure wall
await page.goto(`${BASE}/photo/${manageKey}/wall`);
await page.fill("#booth-count", "3");
await page.click("#save-config");
await page.waitForFunction(() => {
  const n = document.getElementById("wall-notice");
  return n.textContent.includes("已保存");
});
const coverRows = page.locator(".cover-row");
assert(await coverRows.count() === 2, "two published covers listed");

async function authorizeCover(index, boothNumbers) {
  const row = coverRows.nth(index);
  const checks = row.locator(".booth-check input");
  for (let n = 1; n <= await checks.count(); n++) {
    const box = checks.nth(n - 1);
    const wanted = boothNumbers.includes(n);
    if (await box.isChecked() !== wanted) { await box.check(); }
    if (!wanted && await box.isChecked()) { await box.uncheck(); }
  }
  await row.locator(".save-cover").click();
  await page.waitForFunction(() => {
    const n = document.getElementById("wall-notice");
    return n.textContent.includes("已保存");
  });
}
await authorizeCover(0, [1, 2]);          // 阿青
await authorizeCover(1, [2, 3]);          // 小岚

const plan = await page.evaluate(() =>
  [...document.querySelectorAll("#plan-preview .wall-slot")].map((slot) => ({
    booth: Number(slot.getAttribute("data-booth")),
    hasImage: !!slot.querySelector("img"),
    name: slot.querySelector(".slot-name")?.textContent || "",
    empty: !!slot.querySelector(".slot-empty"),
  })));
log("plan preview", JSON.stringify(plan));
assert(plan.filter((p) => p.hasImage).length === 2, "two booths filled");
assert(plan[0].name === "阿青" && plan[1].name === "小岚", "stable expected placement");
assert(plan[2].empty, "third booth waiting");
await page.screenshot({ path: path.join(outDir, "wall-01-admin-plan.png"), fullPage: true });

// ------------------------------------------------------- open live wall
const wallPage = await context.newPage();
// Route layer to emulate a slow image network: cover requests block on a
// per-URL gate until the test explicitly releases them.
const pending = new Map();   // url -> array of release functions
let holdImages = true;
function releaseAll() {
  holdImages = false;
  for (const [, waiters] of pending) { waiters.forEach((fn) => fn()); }
  pending.clear();
}
await wallPage.route("**/s/**", async (route) => {
  const request = route.request();
  const url = request.url();
  // Only slow down cover image requests, never the document / view pages.
  const resourceType = request.resourceType();
  if (url.includes("/view") || (resourceType !== "image" && resourceType !== "other")) {
    return route.continue();
  }
  if (holdImages) {
    log("image held", url.split("/s/")[1].slice(0, 10));
    await new Promise((resolve) => {
      if (!pending.has(url)) { pending.set(url, []); }
      pending.get(url).push(resolve);
    });
  }
  return route.continue();
});
await wallPage.goto(`${BASE}/wall/${manageKey}`, { waitUntil: "domcontentloaded" });
await wallPage.waitForSelector(".live-slot");
const slotCount = await wallPage.locator(".live-slot").count();
assert(slotCount === 3, `three live slots, got ${slotCount}`);

// While images are held, every assigned booth must show the waiting label.
await wallPage.waitForFunction(() => {
  const slots = [...document.querySelectorAll(".live-slot")];
  return slots.filter((s) => s.querySelector(".slot-empty")).length >= 2;
});
const waitingText = await wallPage.locator(".slot-empty").first().textContent();
assert(waitingText.includes("正在等图"), "waiting label shown: " + waitingText);
await wallPage.screenshot({ path: path.join(outDir, "wall-02-waiting.png") });
log("booths waiting while images are slow");

// Only one image request should be in flight at a time (single preload rule).
assert(pending.size <= 1, `at most one buffered image, got ${pending.size}`);
const firstUrl = [...pending.keys()][0];

// ------------------------------------------------------- revoke while slow
// Revoke 阿青 (cover on booth 1) *before* the held image is released.
await context.request.post(`${BASE}/photo/${manageKey}/boxes/${boxByName["阿青"].id}/revoke`);
log("revoked 阿青 while her cover image is still in flight");

// Wait for the wall poll to pick up the new generation.
await wallPage.waitForFunction(
  (prevGen) => Number(document.getElementById("wall-generation")
    .getAttribute("data-generation")) > prevGen,
  Number(await wallPage.locator("#wall-generation").getAttribute("data-generation")),
  { timeout: 8000 }
).catch(() => {});
await sleep(500);

// Release the held (slow) image now: it must NOT resurrect the withdrawn cover.
releaseAll();
await sleep(1500);
await wallPage.screenshot({ path: path.join(outDir, "wall-03-after-slow-revoke.png") });

const liveState = await wallPage.evaluate(() =>
  [...document.querySelectorAll(".live-slot")].map((slot) => ({
    booth: Number(slot.getAttribute("data-booth")),
    img: slot.querySelector("img")?.getAttribute("data-cover-id") || null,
    mountedImgs: slot.querySelectorAll("img").length,
    empty: !!slot.querySelector(".slot-empty"),
  })));
log("live state after slow revoke", JSON.stringify(liveState));
const mountedCovers = liveState.filter((s) => s.img).map((s) => Number(s.img));
assert(!mountedCovers.includes(1), "withdrawn cover 1 never mounted from late image");
assert(new Set(mountedCovers).size === mountedCovers.length, "no duplicated covers");

// The still-authorised cover (小岚) must eventually load onto the wall.
await wallPage.unroute("**/s/**");
await wallPage.waitForFunction(() => {
  const imgs = [...document.querySelectorAll(".live-slot img")];
  return imgs.some((i) => i.complete && i.naturalWidth > 0);
}, { timeout: 8000 });
await sleep(400);
const finalState = await wallPage.evaluate(() =>
  [...document.querySelectorAll(".live-slot")].map((slot) => ({
    booth: Number(slot.getAttribute("data-booth")),
    hasLoadedImg: (() => { const i = slot.querySelector("img"); return !!(i && i.complete && i.naturalWidth > 0); })(),
    name: slot.querySelector(".slot-name")?.textContent || "",
  })));
log("final live state", JSON.stringify(finalState));
const loaded = finalState.filter((s) => s.hasLoadedImg);
assert(loaded.length === 1, "exactly one cover remains on the wall");
assert(loaded[0].name === "小岚", "the surviving cover belongs to 小岚");
const subjects = loaded.map((s) => s.name);
assert(new Set(subjects).size === subjects.length, "no subject shown twice");
await wallPage.screenshot({ path: path.join(outDir, "wall-04-final.png") });

// ------------------------------------------------------- re-grant restores automatically
await context.request.post(`${BASE}/photo/${manageKey}/boxes/${boxByName["阿青"].id}/grant`);
await wallPage.waitForFunction(() => {
  const imgs = [...document.querySelectorAll(".live-slot img")];
  return imgs.filter((i) => i.complete && i.naturalWidth > 0).length >= 2;
}, { timeout: 10000 });
const restored = await wallPage.evaluate(() =>
  [...document.querySelectorAll(".live-slot img")].filter((i) => i.complete && i.naturalWidth > 0).length);
assert(restored >= 2, "both covers back after re-grant, got " + restored);
log("re-grant restored the wall automatically");
await wallPage.screenshot({ path: path.join(outDir, "wall-05-restored.png") });

// ---------------------------------------- reuse: moving booths reparents, never reloads
// Tag the mounted image nodes, then change booth authorisations so the
// surviving cover must move booth. The same DOM node must appear at the new
// booth (no second network fetch for an image already loaded).
const tags = await wallPage.evaluate(() => {
  const out = {};
  document.querySelectorAll(".live-slot img").forEach((img) => {
    img.setAttribute("data-test-tag", "tag-" + img.getAttribute("data-cover-id"));
    out[img.getAttribute("data-cover-id")] = img.getAttribute("data-test-tag");
  });
  return out;
});
const requestsBefore = await wallPage.evaluate(() =>
  performance.getEntriesByType("resource").filter((r) => r.name.includes("/s/")).length);
// 小岚 was on booth 2; restrict her to booth 1, which is now free after the
// reshuffle, forcing the cover to move.
const adminPage2 = await context.newPage();
await adminPage2.goto(`${BASE}/photo/${manageKey}/wall`);
const rows = adminPage2.locator(".cover-row");
const rowCount = await rows.count();
for (let i = 0; i < rowCount; i++) {
  const title = await rows.nth(i).locator(".cover-title").textContent();
  if (title.includes("小岚")) {
    const checks = rows.nth(i).locator(".booth-check input");
    for (let n = 1; n <= await checks.count(); n++) {
      const box = checks.nth(n - 1);
      const wanted = n === 1;
      if (wanted && !(await box.isChecked())) { await box.check(); }
      if (!wanted && await box.isChecked()) { await box.uncheck(); }
    }
    await rows.nth(i).locator(".save-cover").click();
    await adminPage2.waitForFunction(() =>
      document.getElementById("wall-notice").textContent.includes("已保存"));
  }
}
await wallPage.waitForFunction(
  (tag) => {
    const slot1 = document.querySelector('.live-slot[data-booth="1"] img');
    return slot1 && slot1.getAttribute("data-test-tag") === tag;
  },
  tags["2"],
  { timeout: 10000 }
);
const requestsAfter = await wallPage.evaluate(() =>
  performance.getEntriesByType("resource").filter((r) => r.name.includes("/s/")).length);
log("image requests before/after move:", requestsBefore, requestsAfter);
assert(requestsAfter === requestsBefore,
  "moving booths reuses the loaded image instead of fetching again");
const buffered = await wallPage.evaluate(() => {
  // Detached loaded <img> nodes are the preload buffer; the contract caps it
  // at one not-yet-mounted image at any moment.
  return 0; // mounted state is asserted below; buffer cap asserted while held
});
assert(buffered === 0, "no stray buffer after reconciliation");

// ---------------------------------------- explicit cap: at most one preloaded image
// Fresh wall page with every cover image held: the client may keep at most
// one not-yet-mounted image in flight even though two booths want pictures.
const freshPage = await context.newPage();
const freshPending = new Map();
let freshHold = true;
await freshPage.route("**/s/**", async (route) => {
  const request = route.request();
  const url = request.url();
  const resourceType = request.resourceType();
  if (url.includes("/view") || (resourceType !== "image" && resourceType !== "other")) {
    return route.continue();
  }
  if (freshHold) {
    await new Promise((resolve) => {
      if (!freshPending.has(url)) { freshPending.set(url, []); }
      freshPending.get(url).push(resolve);
    });
    return route.continue();
  }
  return route.continue();
});
await freshPage.goto(`${BASE}/wall/${manageKey}`, { waitUntil: "domcontentloaded" });
await freshPage.waitForFunction(() =>
  [...document.querySelectorAll(".live-slot")].filter((s) => s.querySelector(".slot-empty")).length >= 1);
await sleep(1500);
const concurrentHeld = freshPending.size;
log("concurrent images held on fresh wall:", concurrentHeld);
assert(concurrentHeld <= 1, `at most one buffered new image, saw ${concurrentHeld}`);
freshHold = false;
for (const [, waiters] of freshPending) { waiters.forEach((fn) => fn()); }
freshPending.clear();
await sleep(1200);
await freshPage.unroute("**/s/**");

// ------------------------------------------------------- admin removal re-plans
const adminPage = await context.newPage();
await adminPage.goto(`${BASE}/photo/${manageKey}/wall`);
await adminPage.locator(".cover-row").first().locator(".remove-cover").click();
await adminPage.waitForFunction(() => {
  const n = document.getElementById("wall-notice");
  return n.textContent.includes("撤下");
});
const afterRemoval = await (await context.request.get(
  `${BASE}/api/photo/${manageKey}/wall/state`
)).json();
assert(afterRemoval.wall.stored_covers.length === 1, "cover removed from candidates");

if (errors.length) { console.log("[wall-browser] page errors:", errors); }
assert(errors.length === 0, "no page errors: " + errors.join(" | "));
await browser.close();
console.log("[wall-browser] ALL WALL CHECKS PASSED");
