// usage: node phonetest.mjs <address of phonetest.html> <locale: de or en> <folder for pictures> [dark]
// Copy phonetest.html and phonetest.mjs to frontend/jetkvm-ui and phonetest.tsx to its src folder, start Vite there
// (npx vite --host 127.0.0.1) and give the address it prints, with /phonetest.html at the end.
// Needs Playwright with its Chromium, or another Chromium named in PB_BROWSER.
import fs from "node:fs";

import { chromium, devices } from "@playwright/test";

const [url, locale, out, theme = "light"] = process.argv.slice(2);
const language = locale.slice(0, 2);
// The page's own texts, so that a new wording does not break the test
const texts = JSON.parse(
  fs.readFileSync(new URL(`localization/messages/${language}.json`, import.meta.url)),
);
const BOARD = { id: "D0:00:00:00:4A:20", kind: "relay", battery: -1 };

let failed = 0;
function check(name, ok, detail = "") {
  if (!ok) failed++;
  console.log(ok ? "ok    " : "FAILED", name, detail);
}

const browser = await chromium.launch(
  process.env.PB_BROWSER ? { executablePath: process.env.PB_BROWSER } : {},
);
const context = await browser.newContext({
  ...devices["Pixel 7"],
  viewport: { width: 390, height: 664 },
  deviceScaleFactor: 3,
  locale,
  colorScheme: theme,
});
await context.addCookies([{ name: "JETKVM_LOCALE", value: language, url }]);
await context.clock.install(); // time runs as usual, and wait() makes it jump
const page = await context.newPage();
page.on("pageerror", e => check("page error", false, e.message));
const cdp = await context.newCDPSession(page);

/** Opens the panel from the menu bar, or the settings, of a Mini in this state. */
async function open(mini = {}, extra = "") {
  // Every case starts in a new tab as far as the page can tell; the very first page has no storage yet
  await page.evaluate(() => sessionStorage.clear()).catch(() => undefined);
  await page.goto(`${url}?mini=${encodeURIComponent(JSON.stringify(mini))}${extra}`);
  if (theme === "dark") await page.evaluate(() => document.documentElement.classList.add("dark"));
  if (!extra) await openPanel();
}
async function openPanel() {
  await button("action_bar_more").tap({ timeout: 25000 });
  await page.getByRole("menuitem", { name: texts.action_bar_extension }).tap();
}
async function wait(ms) {
  await context.clock.runFor(ms);
  await page.waitForTimeout(50); // for React to draw
}
/** Changes something the played Mini goes by, e.g. set("net.delay", 3000). */
const set = (path, value) =>
  page.evaluate(
    ([path, value]) => {
      const [object, name] = path.split(".");
      window[object][name] = value;
    },
    [path, value],
  );
const presses = () => page.evaluate(() => window.mini.presses);
async function shot(name) {
  await page.waitForTimeout(300); // a dialog fades in, and the made-up clock does not reach that
  await page.screenshot({ path: `${out}/${name}.png` });
}
const button = key => page.getByRole("button", { name: texts[key], exact: false });
// The whole text: "Pressed." must not be found in "Not pressed."
const text = key => page.getByText(texts[key], { exact: true }).first();
const seen = key => text(key).isVisible();
const appears = item =>
  item.waitFor({ timeout: 5000 }).then(
    () => true,
    () => false,
  );
const power = button("atx_power_control_power_button").first();
const light = page.getByText(texts.atx_power_control_power_led).locator("svg");
const isGreen = async () => (await light.getAttribute("class")).includes("text-green");

const sent = () => page.evaluate(() => window.sent.join());
const clearSent = () => page.evaluate(() => (window.sent.length = 0));

const finger = type => point => () =>
  cdp.send("Input.dispatchTouchEvent", { type, touchPoints: point ? [point] : [] });
const down = finger("touchStart");
const move = finger("touchMove");
const up = finger("touchEnd");
const cancel = finger("touchCancel")();
const hide = () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));

/** Does the steps one after the other, a number waits. Returns what the page sent. */
async function play(...steps) {
  await clearSent();
  for (const step of steps) await (typeof step === "number" ? wait(step) : step());
  await page.waitForTimeout(50);
  return sent();
}
/** Where fingers can be: on the button, below it, and a second finger beside the first. */
async function places() {
  const box = await power.boundingBox();
  const x = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  return {
    on: { x, y, id: 0 },
    off: { x, y: y + 200, id: 0 },
    second: { x: x + 15, y, id: 1 },
  };
}
async function tap() {
  const { on } = await places();
  return play(down(on), 80, up(on));
}

/* ---- The menu ---- */

await open({ extension: "" });
await button("load").first().waitFor();
check("the menu has the power button", await seen("extensions_atx_power_control"));
check("and nothing else", (await button("load").count()) === 1);
await shot("0-menu");
await button("load").tap();
await power.waitFor();
check("loading it opens the panel", await power.isDisabled());

/* ---- Search and pair ---- */

await open();
await power.waitFor();
check("without a button, Power is locked", await power.isDisabled());
check("and sends nothing", (await tap()) === "");
await shot("1-empty");
await set("next.search", "nothing");
await button("power_button_search").tap();
await wait(2000);
check("an empty search is explained", await seen("power_button_setup_nothing_found"));
await shot("7-nothing-found");
await set("next.search", "found");
await button("power_button_search").tap();
await wait(2000);
check("the search says what to do", await seen("power_button_search_hint_relay"));
const pair = page
  .locator("li")
  .filter({ hasText: texts.power_button_kind_relay })
  .getByRole("button");
check("relay board cannot be tapped before its button was held", await pair.isDisabled());
check("finger with a password is locked", await page.locator("li button").first().isDisabled());
await page.evaluate(() => {
  for (const f of window.mini.found) f.rssi = -40 - Math.round(Math.random() * 40);
});
await wait(1500);
check("the order stays", (await page.locator("li").last().innerText()).includes("4A:20"));
await set("relay.rssi", -48);
await wait(1500);
await shot("2-search");
await set("relay.state", "ready");
await wait(1500);
check("can be tapped after holding", await pair.isEnabled());
await set("next.setup", "not-reached");
await pair.tap();
await wait(500);
check("pairing is shown", await seen("power_button_pairing"));
await wait(4000);
check("a failure is explained", await seen("power_button_setup_not_reached"));
await shot("3-failure");
await set("next.setup", "paired");
await clearSent();
await pair.tap();
await wait(4000);
check("pairing is confirmed", await seen("power_button_setup_paired"));
check("right address sent", (await sent()) === BOARD.id);
await shot("4-paired");
check("list is gone after pairing", (await page.locator("li").count()) === 0);

/* ---- What a finger does ---- */

const { on, off, second } = await places();
const nothing = [
  ["a call takes the touch away", down(on), 300, cancel, 3500],
  ["finger slides off", down(on), 300, move(off), up(off), 3500],
  ["slides off and stays there", down(on), 300, move(off), 3500, up(off)],
  ["slides off and back", down(on), 300, move(off), move(on), up(on), 500],
  ["slides off, back and stays", down(on), 300, move(off), move(on), 3500, up(on)],
  ["page hidden while holding", down(on), 300, hide, 3500, up(on)],
  ["right mouse button", () => power.click({ button: "right" }), 500],
  // The first finger lies beside the button when the second one taps it
  ["two fingers", down(on), 200, move(off), down(second), 200, up(second), 3500, up(off)],
];
for (const [name, ...steps] of nothing) {
  const got = await play(...steps);
  check(`${name}: nothing sent`, got === "", got);
  await wait(4000); // even after a mistake, the next one starts fresh
}
check("nothing of this reached the Mini", (await presses()) === 0);
check("short tap", (await tap()) === "power-short");
await wait(500);
check("pressing is shown", await seen("power_button_pressing"));
check("locked while pressing", await power.isDisabled());
await wait(4000);
check("the press is confirmed", await seen("power_button_pressed"));
await shot("5-pressed");
check("list does not come back after a press", (await page.locator("li").count()) === 0);
await set("next.press", "unclear");
check("held for 4 s: one long press", (await play(down(on), 4000, up(on))) === "power-long");
await wait(4000);
check("an unclear press is explained", await seen("power_button_unclear"));
await shot("6-unclear");
const short = await play(down(on), 200, down(second), 200, up(second), 200, up(on));
check("a second finger changes nothing: short", short === "power-short", short);
await wait(4000);
const long = await play(down(on), 200, down(second), 200, up(second), 3000, up(on));
check("a second finger changes nothing: long", long === "power-long", long);
await wait(4000);
await button("power_button_replace").tap();
await wait(1500);
check("old result is gone while searching", !(await seen("power_button_unclear")));

/* ---- Slow and broken connections ---- */

const OLD = { button: BOARD, presses: 4, lastPress: "pressed" };
await open(OLD);
check("the last result is there on opening", await appears(text("power_button_pressed")));
await set("net.lose", "commands");
await tap();
check("lost command: the old result goes at once", !(await seen("power_button_pressed")));
check("lost command: Power is locked at once", await power.isDisabled());
await wait(8000);
check("lost command: still locked while waiting", await power.isDisabled());
await wait(5000);
check("lost command: says that nothing was pressed", await seen("power_button_not_pressed"));
check("lost command: Power is free again", await power.isEnabled());
await shot("8-not-pressed");
await wait(60000);
check("lost command: the old result stays away", !(await seen("power_button_pressed")));
check("lost command: never sent again by itself", (await sent()) === "power-short");
await set("net.lose", "");
await tap();
await wait(5000);
check("the next tap works", (await seen("power_button_pressed")) && (await presses()) === 5);

await open(OLD);
await appears(text("power_button_pressed"));
await set("net.delay", 3000);
await tap();
check("answers 3 s late: the old result goes at once", !(await seen("power_button_pressed")));
await wait(2500); // the press is over, but the page cannot know it yet
check("answers 3 s late: a second tap sends nothing", (await tap()) === "");
await wait(8000);
check("answers 3 s late: pressed once", (await presses()) === 5);
check("answers 3 s late: the press is confirmed", await seen("power_button_pressed"));
check("answers 3 s late: Power is free again", await power.isEnabled());

await open(OLD);
await appears(text("power_button_pressed"));
await set("net.delay", 12000);
await tap();
await wait(11000);
check("answers 12 s late: unclear at first", await seen("power_button_unclear"));
check("answers 12 s late: locked until the state is known", (await tap()) === "");
await wait(15000);
check("answers 12 s late: then confirmed", await seen("power_button_pressed"));
check("answers 12 s late: pressed once", (await presses()) === 5);

await open(OLD);
await appears(text("power_button_pressed"));
await set("net.lose", "answers");
await tap();
await wait(60000);
check("no answer: unclear", await seen("power_button_unclear"));
check("no answer: stays locked", (await tap()) === "");
await set("net.lose", "");
await wait(35000);
check("no answer: the page kept asking", await seen("power_button_pressed"));
check("no answer: Power is free again", await power.isEnabled());

for (const before of [0, 4]) {
  await open({ ...OLD, presses: before });
  await appears(text("power_button_pressed"));
  await tap();
  await wait(500);
  await page.evaluate(() => window.restart());
  await wait(3000);
  check(`Mini restarts during press ${before + 1}: unclear`, await seen("power_button_unclear"));
  check(`Mini restarts during press ${before + 1}: Power is free again`, await power.isEnabled());
}

await open(OLD);
await appears(text("power_button_pressed"));
await set("mini.phase", "pressing");
await wait(1500);
check("somebody else presses: locked here too", await power.isDisabled());
await set("mini.phase", "idle");
await wait(1500);
const held = (await places()).on;
const other = () => set("mini.phase", "pressing");
check(
  "somebody else presses while a finger is on the button: nothing sent",
  (await play(down(held), 300, other, 3500, up(held))) === "",
);

await open({ button: BOARD });
await power.waitFor();
await set("net.lose", "answers");
await tap();
await set("net.lose", "");
await page.evaluate(() => window.restart());
await wait(12000);
check("restarts before the page heard of the press: unclear", await seen("power_button_unclear"));

await open({ button: BOARD });
await power.waitFor();
await set("net.delay", 1000);
await tap();
await wait(1500);
await page.evaluate(() => window.restart());
await wait(8000);
check("restarts right after it accepted the press: unclear", await seen("power_button_unclear"));

await open(OLD);
await appears(text("power_button_pressed"));
await set("net.lose", "commands");
await tap();
await set("net.lose", "");
await page.evaluate(() => window.restart());
await wait(12000);
check("lost command, then a restart: not pressed", await seen("power_button_not_pressed"));

await open({ button: BOARD });
await power.waitFor();
await tap();
await wait(5000);
await page.evaluate(() => window.restart());
await wait(3000);
check("restarts right after a press: still confirmed", await seen("power_button_pressed"));

await open({ ...OLD, presses: 5 });
await appears(text("power_button_pressed"));
await set("net.lose", "commands");
await tap();
await set("net.lose", "");
await set("mini.presses", 4); // it could not save the last press, and knows the one before
await page.evaluate(() => window.restart());
await wait(12000);
check("the number went back: unclear", await seen("power_button_unclear"));

await open(OLD);
await appears(text("power_button_pressed"));
await set("net.lose", "commands");
await tap();
await wait(12000);
await page.keyboard.press("Escape");
check("the panel is closed", !(await power.isVisible()));
await openPanel();
await wait(1500);
check("lost command, panel closed and opened: not pressed", await seen("power_button_not_pressed"));

for (const [when, ms] of [
  ["while it waits", 3000],
  ["afterwards", 12000],
]) {
  await open(OLD);
  await appears(text("power_button_pressed"));
  await set("net.lose", "commands");
  await tap();
  await wait(ms);
  await page.reload();
  await openPanel();
  await wait(1500);
  check(`lost command, reloaded ${when}: no old result`, !(await seen("power_button_pressed")));
  await wait(12000);
  check(`lost command, reloaded ${when}: not pressed`, await seen("power_button_not_pressed"));
  check(`lost command, reloaded ${when}: Power is free again`, await power.isEnabled());
}

// A laptop slept with the panel open, and somebody pressed from a phone
await open(OLD);
await appears(text("power_button_pressed"));
await set("net.lose", "all");
await wait(8000);
await set("mini.presses", 5);
await tap();
await wait(12000);
check("an old view, no connection: not pressed", await seen("power_button_not_pressed"));
await set("net.lose", "");
await wait(35000);
check("the press of somebody else is not taken for it", await seen("power_button_somebody_else"));
check("nor does the page call to try again after it", !(await seen("power_button_not_pressed")));
await set("mini.presses", 6);
await wait(1500);
check("but the next one of somebody else is shown", await seen("power_button_pressed"));
await set("net.lose", "all");
await wait(8000);
await set("mini.button", { ...BOARD, id: "D0:00:00:00:4A:21" });
await set("net.lose", "");
check("an old view, and another button by now: nothing sent", (await tap()) === "");
check("an old view, and another button by now: says so", await seen("power_button_not_pressed"));
await set("net.lose", "answers");
await wait(8000);
await set("net.lose", "");
await tap();
await wait(35000); // the question from before is given up only then
check("an old view, but a connection: pressed once", (await presses()) === 7);
check("an old view, but a connection: confirmed", await seen("power_button_pressed"));
await set("net.lose", "all");
await wait(8000);
await set("mini.presses", 8);
await set("net.lose", "");
check("an old view, and somebody else has pressed: nothing sent", (await tap()) === "");
check("an old view, and somebody else has pressed: says so", await seen("power_button_somebody_else"));
check("an old view, and somebody else has pressed: no call to try again", !(await seen("power_button_not_pressed")));
check("an old view, and somebody else has pressed: not pressed again", (await presses()) === 8);
await set("net.lose", "all");
await wait(8000);
await set("mini.presses", 7); // the KVM restarted and had not saved the last press
await set("net.lose", "");
check("an old view, and a smaller number: nothing sent", (await tap()) === "");
check("an old view, and a smaller number: unclear", await seen("power_button_unclear"));

// The KVM keeps a result for ten minutes, but counts anew when it restarts, so it may keep it longer than the page
await open(OLD);
await appears(text("power_button_pressed"));
await set("net.lose", "commands");
await tap();
await set("net.lose", "");
await wait(12000);
check("a tap is lost: not pressed", await seen("power_button_not_pressed"));
await wait(300_000);
check("five minutes later: still not pressed", await seen("power_button_not_pressed"));
await wait(300_000);
check("ten minutes later: nothing", !(await seen("power_button_not_pressed")));
check("and not the result of the press before", !(await seen("power_button_pressed")));
await tap();
await wait(5000);
check("the next tap: its own result", await seen("power_button_pressed"));

// Without a connection the menu entry goes away, and the open panel with it
for (const [when, ms] of [
  ["while it waits", 3000],
  ["afterwards", 12000],
]) {
  await open(OLD);
  await appears(text("power_button_pressed"));
  await set("net.lose", "commands");
  await tap();
  await wait(ms);
  await page.evaluate(() => window.disconnect());
  await wait(1000);
  check(`lost command, connection breaks ${when}: panel is gone`, !(await power.isVisible()));
  await set("net.lose", "");
  await page.evaluate(() => window.connect());
  await wait(1500);
  if (!(await power.isVisible())) await openPanel();
  check("connection is back: the old result stays away", !(await seen("power_button_pressed")));
  await wait(12000);
  check("connection is back: not pressed", await seen("power_button_not_pressed"));
}

await open({ button: BOARD });
await power.waitFor();
await wait(1500);
await set("mini.phase", "searching");
await tap();
check(
  "the KVM is busy: says so",
  await appears(page.getByText(texts.power_button_busy, { exact: false }).first()),
);

await open({ button: BOARD });
await power.waitFor();
await set("next.press", "finger-refused");
await tap();
await wait(5000);
check("the finger refuses: explained", await seen("power_button_finger_refused"));
// The words of jetkvm_power_button.c; the simulations check that the KVM says them
for (const [word, key] of [
  ["wrong-mode", "wrong_mode"],
  ["battery-empty", "battery_empty"],
  ["password", "password"],
  ["refused", "refused"],
  ["not-pressed", "not_pressed"],
]) {
  await set("next.press", word);
  await tap();
  await wait(5000);
  check(`a press ends in "${word}": explained`, await seen(`power_button_${key}`));
}
await set("next.press", "a new word");
await tap();
await wait(5000);
check("a word the page does not know: unclear", await seen("power_button_unclear"));

await open();
await power.waitFor();
for (const [word, key] of [
  ["hold-button", "setup_hold_button"],
  ["not-saved", "setup_not_saved"],
  ["no-bluetooth", "setup_no_bluetooth"],
  ["battery-empty", "battery_empty"],
  ["password", "password"],
  ["finger-refused", "setup_finger_refused"],
]) {
  await set("next.setup", word);
  await button("power_button_search").tap();
  await wait(2000);
  await page.locator("li button:enabled").first().tap();
  await wait(4000);
  check(`pairing ends in "${word}": explained`, await seen(`power_button_${key}`));
}

await open(OLD);
await appears(text("power_button_pressed"));
await set("channel.readyState", "closed");
await tap();
check(
  "without a connection, the panel says so",
  await appears(page.getByText(texts.power_button_no_connection).first()),
);
check("and that nothing was pressed", await seen("power_button_not_pressed"));

/* ---- The power light ---- */

await open({ button: BOARD });
await power.waitFor();
check("light is off while the computer is off", !(await isGreen()));
await tap();
await wait(5000);
check(
  "pressed, and the light waits for the computer",
  (await seen("power_button_pressed")) && !(await isGreen()),
);
await wait(15000);
check("light goes on when the computer is up", await isGreen());
await tap();
await wait(5000);
check("light stays on while the computer shuts down", await isGreen());
await wait(15000);
check("light goes off with the computer", !(await isGreen()));

const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
check("nothing sticks out", await fits());
const small = await page.evaluate(
  () =>
    [...document.querySelectorAll("button")].filter(b => b.getBoundingClientRect().height < 24)
      .length,
);
check("all buttons large enough", small === 0);

/* ---- Updates and factory reset ---- */

await open({}, "&settings");
const automatic = page.getByRole("switch").first();
await automatic.waitFor();
check(
  "automatic updates are off and cannot be switched on",
  (await automatic.isDisabled()) && !(await automatic.isChecked()),
);
check("and the page says why", await seen("general_auto_update_power_button"));
const update = page.getByTestId("update-now-button");
await wait(1000);
await update.waitFor();
await shot("9-settings");
const dialog = page.getByRole("dialog");
await update.tap();
await wait(500);
check("an update asks first", (await seen("power_button_update_title")) && (await sent()) === "");
check("and says what it takes away", await seen("power_button_update_description"));
await shot("10-update");
await dialog.getByRole("button", { name: texts.cancel }).tap();
await wait(500);
check("cancelled: no update", (await sent()) === "");
await update.tap();
await wait(500);
await dialog.locator("button[type=submit]").tap();
await wait(500);
check("confirmed: one update", (await sent()) === "tryUpdate");

await open({}, "&settings");
await button("advanced_factory_reset_button").tap();
await wait(500);
check(
  "factory reset says what happens to the relay board",
  await seen("power_button_factory_reset"),
);
await shot("11-factory-reset");
check("nothing sticks out in the settings", await fits());

/* ---- A page that hangs: the finger is lifted long before the page notices. With the real clock. ---- */

const slow = await browser.newContext({ ...devices["Pixel 7"], locale });
await slow.addCookies([{ name: "JETKVM_LOCALE", value: language, url }]);
const hung = await slow.newPage();
await hung.goto(`${url}?mini=${encodeURIComponent(JSON.stringify({ button: BOARD }))}`);
await hung.getByRole("button", { name: texts.action_bar_more }).tap({ timeout: 25000 });
await hung.getByRole("menuitem", { name: texts.action_bar_extension }).tap();
const real = hung.getByRole("button", { name: texts.atx_power_control_power_button });
await real.waitFor();
await hung.waitForTimeout(1000);
const at = await real.boundingBox();
const touch = await slow.newCDPSession(hung);
const point = { x: at.x + at.width / 2, y: at.y + at.height / 2, id: 0 };
await hung.evaluate(() =>
  addEventListener("pointerdown", () =>
    setTimeout(() => {
      const end = performance.now() + 3500;
      while (performance.now() < end);
    }, 20),
  ),
);
void touch.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
await new Promise(done => setTimeout(done, 600));
void touch.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
await new Promise(done => setTimeout(done, 7000));
const afterwards = await hung.evaluate(() => window.sent.join());
check("the page hangs during a tap: no forced shutdown", afterwards === "power-short", afterwards);

await browser.close();
console.log(failed ? `${failed} FAILED` : "all ok");
process.exit(failed ? 1 : 0);
