/* Works a hidden Chrome for test_browser.py, with nothing but Node's own modules.

   node tests/browser.mjs <Chrome's program> <empty folder for its settings>

   Each line in is a JSON list, such as ["press", "KeyW", "w"]. Each gets one line back:
   {"answer": …} or {"error": …}. Chrome closes when there are no more lines. */
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";

const [program, folder] = process.argv.slice(2);
const chrome = spawn(program, [
  "--headless", "--remote-debugging-pipe", "--user-data-dir=" + folder, "--window-size=1000,700",
  "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--use-mock-keychain",
  "--disable-breakpad", "--disable-crash-reporter", "--disable-background-networking", "--disable-component-update",
  "about:blank",
], { stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"] });

/* Chrome listens on one pipe and answers on another, with a zero byte after each message. */
const waiting = new Map();
let number = 0, session, heard = Buffer.alloc(0), complaints = "";
chrome.stderr.on("data", data => { complaints = (complaints + data).slice(-2000); });
chrome.on("error", error => { complaints += error.message; giveUp(); });
chrome.on("exit", giveUp);
chrome.stdio[3].on("error", () => {});
chrome.stdio[4].on("data", data => {
  heard = Buffer.concat([heard, data]);
  for (let end; (end = heard.indexOf(0)) >= 0; heard = heard.subarray(end + 1)) {
    const { id, result, error } = JSON.parse(heard.subarray(0, end));
    if (!waiting.has(id)) continue;
    const { done, fail } = waiting.get(id);
    waiting.delete(id);
    error ? fail(Error(error.message)) : done(result);
  }
});
function giveUp() {
  for (const { fail } of waiting.values()) fail(Error("Chrome stopped: " + complaints));
  waiting.clear();
}
function ask(method, params = {}) {
  return new Promise((done, fail) => {
    const id = ++number, timer = setTimeout(() => fail(Error(`Chrome didn't answer ${method}. ${complaints}`)), 30000);
    waiting.set(id, {
      done: result => { clearTimeout(timer); done(result); },
      fail: error => { clearTimeout(timer); fail(error); },
    });
    chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId: session }) + "\0");
  });
}

async function evaluate(expression) {
  const { result, exceptionDetails } = await ask("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}
/* A place on the page: across and up from the middle of something, where 1 is its edge. */
const spot = (selector, across = 0, up = 0) => evaluate(`(() => {
  const box = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();
  return { x: box.left + box.width / 2 * (1 + ${across}), y: box.top + box.height / 2 * (1 - ${up}) };
})()`);

const MODIFIERS = { Alt: 1, Control: 2, Meta: 4, Shift: 8 };
let modifiers = 0;
function key(type, code, name, more) {
  const letter = name.length === 1 && !(modifiers & 7);
  return ask("Input.dispatchKeyEvent", {
    type, code, key: name, modifiers, ...(letter && type === "keyDown" ? { text: name } : {}),
    windowsVirtualKeyCode: { Tab: 9, Space: 32, Escape: 27, ArrowLeft: 37, ArrowUp: 38, ArrowRight: 39, ArrowDown: 40 }[code]
      || (code.startsWith("Key") ? code.charCodeAt(3) : 0), ...more,
  });
}
const mouse = (type, at, buttons) => ask("Input.dispatchMouseEvent", { type, ...at, button: "left", buttons, clickCount: 1 });
let finger, scripts = []; // Where the finger is, and what runs before the page's own scripts.
const touch = (type, touchPoints) => ask("Input.dispatchTouchEvent", { type, touchPoints });

const actions = {
  async open(url, cookie) {
    if (!session) {
      const { targetInfos } = await ask("Target.getTargets");
      const { targetId } = targetInfos.find(target => target.type === "page");
      session = (await ask("Target.attachToTarget", { targetId, flatten: true })).sessionId;
      await ask("Emulation.setFocusEmulationEnabled", { enabled: true });
      await ask("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
    }
    modifiers = 0;
    await ask("Network.setCookie", { url, name: "rover", value: cookie });
    await ask("Page.navigate", { url });
    for (let tries = 0; tries < 200; tries++) {
      if (await evaluate(`location.href === ${JSON.stringify(url)} && document.readyState === "complete"`)) return;
      await new Promise(done => setTimeout(done, 50));
    }
    throw Error("The page didn't open");
  },
  press(code, name, repeat = false) {
    modifiers |= MODIFIERS[name] || 0;
    return key("keyDown", code, name, { autoRepeat: repeat });
  },
  release(code, name) {
    modifiers &= ~(MODIFIERS[name] || 0);
    return key("keyUp", code, name);
  },
  async click(selector) {
    const at = await spot(selector);
    await mouse("mousePressed", at, 1);
    await mouse("mouseReleased", at, 0);
  },
  touch: async (...at) => touch("touchStart", [finger = await spot(...at)]),
  slide: async (...at) => touch("touchMove", [finger = await spot(...at)]),
  async tapWithAnotherFinger(...at) { // While the first one stays down.
    const other = { ...await spot(...at), id: 1 };
    await touch("touchStart", [{ ...finger, id: 0 }, other]);
    await touch("touchEnd", [other]);
  },
  lift: () => touch("touchEnd", []),
  size: (width, height) => width
    ? ask("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: true })
    : ask("Emulation.clearDeviceMetricsOverride"),
  // Whether it has a touchscreen, and so no mouse, as in most tests. Without one it is like a laptop.
  touchscreen: on => ask("Emulation.setTouchEmulationEnabled", { enabled: on, ...(on ? { maxTouchPoints: 5 } : {}) }),
  // Whether the device asks for less motion.
  lessMotion: on => ask("Emulation.setEmulatedMedia", { features: on ? [{ name: "prefers-reduced-motion", value: "reduce" }] : [] }),
  // Part of the screen as a PNG, in base64, with this many dots for each of the page's own.
  photograph: async (x, y, width, height, scale) =>
    (await ask("Page.captureScreenshot", { clip: { x, y, width, height, scale } })).data,
  async runFirst(source) { // Before the page's own scripts, whenever it loads. Nothing: stop doing that.
    await ask("Page.enable");
    if (source) return scripts.push((await ask("Page.addScriptToEvaluateOnNewDocument", { source })).identifier);
    for (const identifier of scripts.splice(0)) await ask("Page.removeScriptToEvaluateOnNewDocument", { identifier });
  },
  evaluate,
};

for await (const line of createInterface({ input: process.stdin })) {
  const [action, ...rest] = JSON.parse(line);
  let reply;
  try { reply = { answer: await actions[action](...rest) ?? null }; } catch (error) { reply = { error: error.message }; }
  console.log(JSON.stringify(reply));
}
if (chrome.exitCode === null && chrome.signalCode === null) {
  setTimeout(() => chrome.kill("SIGKILL"), 3000).unref(); // It is sometimes slow to leave.
  chrome.kill();
  await once(chrome, "exit");
}
process.exit(); // Even if something that Chrome started is still holding a pipe open.
