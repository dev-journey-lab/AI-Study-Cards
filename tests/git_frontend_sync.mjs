import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const HTML_PATH = path.join(ROOT, "git_mobile_study.html");
const HTML_TEXT = fs.readFileSync(HTML_PATH, "utf8");

function extractInlineScript(html) {
  const matches = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
  assert.ok(matches.length > 0, "Expected inline <script> in git_mobile_study.html");
  return matches[matches.length - 1][1];
}

const SCRIPT_SOURCE = extractInlineScript(HTML_TEXT);

function makeElement(id) {
  const classes = new Set();
  if (
    id === "sync-status-banner" ||
    id === "btn-sync-retry" ||
    id === "explain-panel" ||
    id === "explain-result"
  ) {
    classes.add("hidden");
  }
  return {
    id,
    textContent: "",
    innerHTML: "",
    value: "",
    className: "",
    disabled: false,
    style: {},
    dataset: {},
    classList: {
      add(...names) {
        names.forEach((n) => classes.add(n));
      },
      remove(...names) {
        names.forEach((n) => classes.delete(n));
      },
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) classes.delete(name);
          else classes.add(name);
          return classes.has(name);
        }
        if (force) classes.add(name);
        else classes.delete(name);
        return Boolean(force);
      },
      contains(name) {
        return classes.has(name);
      },
    },
    addEventListener() {},
    setAttribute() {},
    getAttribute() {
      return null;
    },
  };
}

function createHarness({ fetchImpl, initialStorage = {}, confirmResult = true }) {
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  };

  const storageData = new Map(Object.entries(initialStorage));
  const localStorage = {
    getItem(k) {
      return storageData.has(k) ? storageData.get(k) : null;
    },
    setItem(k, v) {
      storageData.set(k, String(v));
    },
    removeItem(k) {
      storageData.delete(k);
    },
  };

  const doc = {
    documentElement: makeElement("html"),
    body: makeElement("body"),
    getElementById: getEl,
    addEventListener() {},
  };

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    Promise,
    JSON,
    Object,
    Array,
    Map,
    Set,
    Number,
    String,
    Boolean,
    Math,
    location: { protocol: "http:" },
    localStorage,
    document: doc,
    window: { matchMedia: () => ({ matches: false }) },
    confirm: () => confirmResult,
    fetch: fetchImpl,
  };
  sandbox.globalThis = sandbox;

  const ctx = vm.createContext(sandbox);
  vm.runInContext(
    `${SCRIPT_SOURCE}
globalThis.__test = {
  getStatusMap: () => JSON.parse(JSON.stringify(statusMap)),
  getCurrentIdx: () => currentIdx,
  getFilteredIds: () => JSON.parse(JSON.stringify(getFiltered().map((c) => c.id))),
  getInitialSyncPromise: () => initialSyncPromise,
  retrySyncProgress,
  markStatus,
  resetAll,
  switchMode,
  nextCard,
  setCategory,
  askExplainCard,
  handleExplainInputKeydown,
};`,
    ctx,
    { filename: "git_mobile_study.html" }
  );

  return {
    api: ctx.__test,
    getEl,
    localStorage,
    storageData,
  };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return body;
    },
  };
}

async function testInitialSyncBlocksEarlyClick() {
  const getGate = deferred();
  const requests = [];
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      requests.push({ method, url });
      if (method === "GET") {
        await getGate.promise;
        return jsonResponse(200, { topic: "git", items: { "2": "mastered" } });
      }
      return jsonResponse(200, { ok: true });
    },
  });

  // Before GET resolves, controls must be disabled and early markStatus must be ignored.
  assert.equal(h.getEl("btn-mark-mastered").disabled, true);
  assert.equal(h.getEl("btn-mark-review").disabled, true);
  assert.equal(h.getEl("btn-reset").disabled, true);
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), false);

  const earlyResult = await h.api.markStatus("mastered");
  assert.equal(earlyResult, false, "Action before initial sync should be blocked");
  assert.deepEqual(requests, [{ method: "GET", url: "/api/progress?topic=git" }]);
  assert.equal(h.localStorage.getItem("agy_git_flashcards_v1"), null);

  // Resolve initial GET with server state.
  getGate.resolve();
  await h.api.getInitialSyncPromise();

  assert.equal(h.getEl("btn-mark-mastered").disabled, false);
  assert.equal(h.getEl("btn-reset").disabled, false);
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), true);
  assert.deepEqual(h.api.getStatusMap(), { "2": "mastered" });
  assert.equal(h.getEl("progress-badge").textContent, "已記住 1 / 10");
}

async function testPutAndDeleteErrorsNotSilentlyCommitted() {
  let putStatus = 500;
  let deleteStatus = 500;

  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET") return jsonResponse(200, { topic: "git", items: {} });
      if (method === "PUT") return jsonResponse(putStatus, { error: "boom" });
      if (method === "DELETE") return jsonResponse(deleteStatus, { error: "boom" });
      throw new Error(`Unexpected method ${method}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");

  // 1. PUT 500 must NOT mark card as mastered and must show error banner.
  const putFailed = await h.api.markStatus("mastered");
  assert.equal(putFailed, false);
  assert.equal(h.api.getStatusMap()[1], undefined);
  assert.equal(h.getEl("progress-badge").textContent, "已記住 0 / 10");
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), false);
  assert.equal(h.getEl("sync-status-banner").classList.contains("sync-banner-error"), true);
  assert.match(h.getEl("sync-status-text").textContent, /500/);

  // 2. Retry with PUT 200 succeeds and clears banner.
  putStatus = 200;
  const putOk = await h.api.markStatus("mastered");
  assert.equal(putOk, true);
  assert.equal(h.api.getStatusMap()[1], "mastered");
  assert.equal(h.getEl("progress-badge").textContent, "已記住 1 / 10");
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), true);

  // 3. DELETE 500 must keep existing progress and show error banner.
  const delFailed = await h.api.resetAll();
  assert.equal(delFailed, false);
  assert.equal(h.api.getStatusMap()[1], "mastered");
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), false);
  assert.equal(h.getEl("sync-status-banner").classList.contains("sync-banner-error"), true);
  assert.match(h.getEl("sync-status-text").textContent, /500/);
}

async function testPutFollowedImmediatelyByDeleteIsSerialized() {
  const putGate = deferred();
  const events = [];
  const serverDb = {};

  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET") return jsonResponse(200, { topic: "git", items: {} });
      if (method === "PUT") {
        events.push("PUT:start");
        const payload = JSON.parse(opts.body);
        await putGate.promise;
        serverDb[String(payload.card_id)] = payload.status;
        events.push("PUT:end");
        return jsonResponse(200, { ok: true });
      }
      if (method === "DELETE") {
        events.push("DELETE:start");
        for (const k of Object.keys(serverDb)) delete serverDb[k];
        events.push("DELETE:end");
        return jsonResponse(200, { ok: true });
      }
      throw new Error(`Unexpected method ${method}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");

  // Trigger PUT and immediately trigger DELETE without awaiting PUT.
  const putPromise = h.api.markStatus("mastered");
  const deletePromise = h.api.resetAll();

  // Flush microtasks so PUT starts; DELETE must wait for PUT to finish first.
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(events, ["PUT:start"], "DELETE must not start before in-flight PUT finishes");

  putGate.resolve();
  const [putOk, delOk] = await Promise.all([putPromise, deletePromise]);
  assert.equal(putOk, true);
  assert.equal(delOk, true);
  assert.deepEqual(events, ["PUT:start", "PUT:end", "DELETE:start", "DELETE:end"]);
  assert.deepEqual(serverDb, {}, "Reset card must not resurrect on server");
  assert.deepEqual(h.api.getStatusMap(), {});
  assert.equal(h.getEl("progress-badge").textContent, "已記住 0 / 10");
}

async function testStaticFallback404KeepsLocalStorageWorking() {
  const requests = [];
  const h = createHarness({
    initialStorage: {
      agy_git_flashcards_v1: JSON.stringify({ "1": "mastered" }),
    },
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      requests.push({ method, url });
      return jsonResponse(404, { error: "not found" });
    },
  });

  await h.api.getInitialSyncPromise();
  assert.equal(h.getEl("btn-mark-mastered").disabled, false);
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), true);
  assert.deepEqual(h.api.getStatusMap(), { "1": "mastered" });

  const ok = await h.api.markStatus("review");
  assert.equal(ok, true);
  assert.equal(h.api.getStatusMap()[1], "review");
  assert.equal(requests.length, 1, "Static mode should not send PUT after 404");
}

async function testInitialGet500PausesMutationsUntilRetrySucceeds() {
  let getStatus = 500;
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET") {
        if (getStatus !== 200) return jsonResponse(getStatus, { error: "db down" });
        return jsonResponse(200, { topic: "git", items: { "3": "mastered" } });
      }
      return jsonResponse(200, { ok: true });
    },
  });

  await h.api.getInitialSyncPromise();

  // After GET 500, controls must remain disabled, retry button visible, mutations blocked.
  assert.equal(h.getEl("btn-mark-mastered").disabled, true);
  assert.equal(h.getEl("btn-mark-review").disabled, true);
  assert.equal(h.getEl("btn-reset").disabled, true);
  assert.equal(h.getEl("btn-sync-retry").classList.contains("hidden"), false);
  assert.match(h.getEl("sync-status-text").textContent, /500/);

  const blockedMark = await h.api.markStatus("mastered");
  const blockedReset = await h.api.resetAll();
  assert.equal(blockedMark, false);
  assert.equal(blockedReset, false);
  assert.equal(h.localStorage.getItem("agy_git_flashcards_v1"), null);

  // Server recovers; user clicks retrySyncProgress().
  getStatus = 200;
  await h.api.retrySyncProgress();
  assert.equal(h.getEl("btn-mark-mastered").disabled, false);
  assert.equal(h.getEl("btn-reset").disabled, false);
  assert.equal(h.getEl("btn-sync-retry").classList.contains("hidden"), true);
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), true);
  assert.deepEqual(h.api.getStatusMap(), { "3": "mastered" });
}

async function testNoDoubleAdvanceWhenUserNavigatesDuringSave() {
  const putGate = deferred();
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET") return jsonResponse(200, { topic: "git", items: {} });
      if (method === "PUT") {
        await putGate.promise;
        return jsonResponse(200, { ok: true });
      }
      throw new Error(`Unexpected method ${method}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");
  assert.equal(h.api.getCurrentIdx(), 0); // Q1

  // Mark Q1 mastered, then immediately navigate manually to Q2 while PUT is still in flight.
  const putPromise = h.api.markStatus("mastered");
  h.api.nextCard();
  assert.equal(h.api.getCurrentIdx(), 1); // Q2

  putGate.resolve();
  const ok = await putPromise;
  assert.equal(ok, true);
  assert.equal(h.api.getStatusMap()[1], "mastered");
  assert.equal(h.api.getCurrentIdx(), 1, "Should stay on Q2 instead of jumping again to Q3");
}

async function testNullItemsPayloadPreservesCacheAndAllowsRetry() {
  let payload = { items: null };
  const h = createHarness({
    initialStorage: {
      agy_git_flashcards_v1: JSON.stringify({ "1": "mastered" }),
    },
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET") return jsonResponse(200, payload);
      return jsonResponse(200, { ok: true });
    },
  });

  await h.api.getInitialSyncPromise();

  // {"items": null} must NOT overwrite localStorage or statusMap, and must keep controls locked with retry.
  assert.deepEqual(h.api.getStatusMap(), { "1": "mastered" });
  assert.equal(h.localStorage.getItem("agy_git_flashcards_v1"), JSON.stringify({ "1": "mastered" }));
  assert.equal(h.getEl("btn-mark-mastered").disabled, true);
  assert.equal(h.getEl("btn-reset").disabled, true);
  assert.equal(h.getEl("btn-sync-retry").classList.contains("hidden"), false);
  assert.equal(h.getEl("sync-status-banner").classList.contains("sync-banner-error"), true);

  // After backend returns valid object, retry recovers cleanly.
  payload = { items: { "1": "mastered", "2": "review" } };
  await h.api.retrySyncProgress();
  assert.equal(h.getEl("btn-mark-mastered").disabled, false);
  assert.equal(h.getEl("btn-sync-retry").classList.contains("hidden"), true);
  assert.deepEqual(h.api.getStatusMap(), { "1": "mastered", "2": "review" });
}

async function testReviewTabUsesApiOrderAndUpdatesOnMastered() {
  const db = { "3": "review", "1": "review", "2": "mastered" };
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: { ...db } });
      }
      if (method === "GET" && url === "/api/progress/review?topic=git") {
        const ids = Object.entries(db)
          .filter(([, st]) => st === "review")
          .map(([id]) => Number(id))
          .sort((a, b) => a - b);
        return jsonResponse(200, { topic: "git", review_card_ids: ids });
      }
      if (method === "PUT" && url === "/api/progress") {
        const payload = JSON.parse(opts.body);
        db[String(payload.card_id)] = payload.status;
        return jsonResponse(200, { ok: true });
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("list");
  await h.api.setCategory("review");

  // Must display Q1 then Q3 (sorted ASC, excluding Q2 mastered)
  assert.deepEqual(h.api.getFilteredIds(), [1, 3]);
  const listHtml = h.getEl("list-container").innerHTML;
  assert.ok(listHtml.indexOf("Q1") !== -1 && listHtml.indexOf("Q3") !== -1);
  assert.ok(listHtml.indexOf("Q1") < listHtml.indexOf("Q3"));
  assert.equal(listHtml.indexOf("Q2"), -1);

  // Mark Q1 as mastered in flashcard mode -> only Q3 remains
  h.api.switchMode("flashcard");
  assert.equal(h.getEl("c-index").textContent, "Q1 (1/2)");
  const ok1 = await h.api.markStatus("mastered");
  assert.equal(ok1, true);
  assert.deepEqual(h.api.getFilteredIds(), [3]);
  assert.equal(h.getEl("c-index").textContent, "Q3 (1/1)");

  // Mark Q3 as mastered -> empty state message in both flashcard and list modes
  const ok3 = await h.api.markStatus("mastered");
  assert.equal(ok3, true);
  assert.deepEqual(h.api.getFilteredIds(), []);
  assert.equal(h.getEl("c-question").textContent, "目前沒有待複習題卡");
  h.api.switchMode("list");
  assert.match(h.getEl("list-container").innerHTML, /目前沒有待複習題卡/);
}

async function testReviewApiErrorShowsErrorNotEmpty() {
  let reviewResponse = jsonResponse(500, { error: "boom" });
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: { "1": "review" } });
      }
      if (method === "GET" && url === "/api/progress/review?topic=git") {
        return reviewResponse;
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");
  await h.api.setCategory("review");

  assert.equal(h.getEl("c-question").textContent, "⚠️ 無法讀取待複習題卡，請稍後重試。");
  assert.equal(h.getEl("sync-status-banner").classList.contains("sync-banner-error"), true);

  // Malformed payload {"review_card_ids": null} must also report error instead of empty
  reviewResponse = jsonResponse(200, { topic: "git", review_card_ids: null });
  await h.api.setCategory("review");
  assert.equal(h.getEl("c-question").textContent, "⚠️ 無法讀取待複習題卡，請稍後重試。");
}

async function testStaticModeReviewUsesLocalStorageAndShowsEmptyMsg() {
  const requests = [];
  const h = createHarness({
    initialStorage: {
      agy_git_flashcards_v1: JSON.stringify({ "3": "review", "1": "review", "2": "mastered" }),
    },
    fetchImpl: async (url, opts = {}) => {
      requests.push({ method: (opts.method || "GET").toUpperCase(), url });
      return jsonResponse(404, { error: "not found" });
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");
  await h.api.setCategory("review");

  // Static mode must NOT call /api/progress/review and must use localStorage
  assert.equal(requests.length, 1);
  assert.deepEqual(h.api.getFilteredIds(), [1, 3]);

  // Mark both mastered locally -> shows empty message
  await h.api.markStatus("mastered");
  await h.api.markStatus("mastered");
  assert.deepEqual(h.api.getFilteredIds(), []);
  assert.equal(h.getEl("c-question").textContent, "目前沒有待複習題卡");
}

async function testReviewFetchSuccessPreservesWriteErrorBanner() {
  const putGate = deferred();
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: { "1": "review" } });
      }
      if (method === "PUT" && url === "/api/progress") {
        await putGate.promise;
        return jsonResponse(500, { error: "write failed" });
      }
      if (method === "GET" && url === "/api/progress/review?topic=git") {
        return jsonResponse(200, { topic: "git", review_card_ids: [1] });
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");

  // Click markStatus (PUT in flight), then immediately switch to review tab
  const putPromise = h.api.markStatus("mastered");
  const reviewPromise = h.api.setCategory("review");

  // PUT fails with 500, then review fetch succeeds with 200
  putGate.resolve();
  const putOk = await putPromise;
  await reviewPromise;

  assert.equal(putOk, false);
  assert.equal(h.getEl("sync-status-banner").classList.contains("hidden"), false);
  assert.equal(h.getEl("sync-status-banner").classList.contains("sync-banner-error"), true);
  assert.match(h.getEl("sync-status-text").textContent, /500/);
}

async function testReviewTabReconcilesBadgesAndCardStatusFromOtherTab() {
  let serverDb = { "1": "mastered" };
  let reviewCalls = 0;
  let progressCallsAfterInit = 0;
  let initialized = false;
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        if (initialized) progressCallsAfterInit++;
        return jsonResponse(200, { topic: "git", items: { ...serverDb } });
      }
      if (method === "GET" && url === "/api/progress/review?topic=git") {
        reviewCalls++;
        const ids = Object.entries(serverDb)
          .filter(([, st]) => st === "review")
          .map(([id]) => Number(id))
          .sort((a, b) => a - b);
        return jsonResponse(200, { topic: "git", review_card_ids: ids, items: { ...serverDb } });
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  initialized = true;
  assert.equal(h.getEl("progress-badge").textContent, "已記住 1 / 10");
  assert.equal(h.getEl("cat-review").textContent, "待複習 (0)");

  // Another tab updates Q1 & Q3 to review; single review GET returns consistent snapshot
  serverDb = { "1": "review", "3": "review" };
  h.api.switchMode("list");
  await h.api.setCategory("review");

  assert.equal(reviewCalls, 1);
  assert.equal(progressCallsAfterInit, 0, "Should use single /api/progress/review snapshot without second GET");
  assert.deepEqual(h.api.getFilteredIds(), [1, 3]);
  assert.equal(h.getEl("cat-review").textContent, "待複習 (2)");
  assert.equal(h.getEl("progress-badge").textContent, "已記住 0 / 10");
  assert.match(h.getEl("list-container").innerHTML, /↻ 待複習/);
  assert.doesNotMatch(h.getEl("list-container").innerHTML, /✓ 已記住/);

  h.api.switchMode("flashcard");
  assert.equal(h.getEl("c-index").textContent, "Q1 (1/2)");
  assert.equal(h.getEl("c-status").textContent, "↻ 待複習");
}

async function testDelayedReviewJsonDoesNotOverwriteNewWriteAfterLeavingTab() {
  const jsonGate = deferred();
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: { "1": "review" } });
      }
      if (method === "GET" && url === "/api/progress/review?topic=git") {
        return {
          ok: true,
          status: 200,
          async json() {
            await jsonGate.promise;
            return { topic: "git", review_card_ids: [1], items: { "1": "review" } };
          },
        };
      }
      if (method === "PUT" && url === "/api/progress") {
        return jsonResponse(200, { ok: true });
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");

  // Enter review tab (res.json() is delayed), then leave for "all" and mark Q1 mastered
  const staleReviewPromise = h.api.setCategory("review");
  await Promise.resolve();
  await h.api.setCategory("all");
  const ok = await h.api.markStatus("mastered");
  assert.equal(ok, true);
  assert.equal(h.api.getStatusMap()[1], "mastered");

  // Delayed stale review JSON finally resolves -> must NOT overwrite Q1 back to review
  jsonGate.resolve();
  await staleReviewPromise;
  assert.equal(h.api.getStatusMap()[1], "mastered");
  assert.equal(JSON.parse(h.localStorage.getItem("agy_git_flashcards_v1"))["1"], "mastered");
}

async function testExplainPanelHiddenInStaticModeAndShownInApiMode() {
  // Static mode (404) -> explain-panel stays hidden
  const hStatic = createHarness({
    fetchImpl: async () => jsonResponse(404, { error: "not found" }),
  });
  await hStatic.api.getInitialSyncPromise();
  hStatic.api.switchMode("flashcard");
  assert.equal(hStatic.getEl("explain-panel").classList.contains("hidden"), true);
  assert.equal(await hStatic.api.askExplainCard(), false);

  // API mode (200) -> explain-panel is visible with Git Q1 pill
  const hApi = createHarness({
    fetchImpl: async () => jsonResponse(200, { topic: "git", items: {} }),
  });
  await hApi.api.getInitialSyncPromise();
  hApi.api.switchMode("flashcard");
  assert.equal(hApi.getEl("explain-panel").classList.contains("hidden"), false);
  assert.equal(hApi.getEl("explain-card-pill").textContent, "Git Q1");
}

async function testExplainCardRendersAnswerCitationsAmbiguousAndTimeout() {
  let nextExplain = jsonResponse(200, {
    status: "answered",
    answer: "根據題卡 git:Q1：git add 會把修改放入暫存區。",
    key_points: ["Staging Area"],
    citations: [{ source_id: "git:Q1", quote: "2. Staging Area（暫存區 / Index）" }],
    follow_up_question: null,
    latency_ms: 0.42,
  });

  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: {} });
      }
      if (method === "POST" && url === "/api/explain") {
        return nextExplain;
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");

  // 1. Answered with citation
  h.getEl("explain-input").value = "git add 放到哪個區域？";
  assert.equal(await h.api.askExplainCard(), true);
  assert.equal(h.getEl("explain-result").classList.contains("hidden"), false);
  assert.match(h.getEl("explain-result").innerHTML, /有依據回答/);
  assert.match(h.getEl("explain-result").innerHTML, /\[git:Q1\]/);

  // 2. Ambiguous question with follow_up_question
  nextExplain = jsonResponse(200, {
    status: "ambiguous_question",
    answer: "請補充想問哪個觀念。",
    key_points: ["Git 四區"],
    citations: [],
    follow_up_question: "你是想問 git add 還是 git commit？",
    latency_ms: 0.1,
  });
  h.getEl("explain-input").value = "這個怎麼用？";
  assert.equal(await h.api.askExplainCard(), true);
  assert.match(h.getEl("explain-result").innerHTML, /需要補充問題/);
  assert.match(h.getEl("explain-result").innerHTML, /建議追問/);

  // 3. 504 provider_timeout renders structured timeout degradation
  nextExplain = jsonResponse(504, {
    status: "provider_timeout",
    answer: "說明服務暫時逾時，請稍後重試。",
    key_points: ["降級"],
    citations: [],
    follow_up_question: null,
    latency_ms: 1.5,
  });
  h.getEl("explain-input").value = "git add 是什麼？";
  assert.equal(await h.api.askExplainCard(), true);
  assert.match(h.getEl("explain-result").innerHTML, /說明服務逾時/);

  // 4. 502 error renders safe error message
  nextExplain = jsonResponse(502, { code: "INVALID_EXPLAIN_CITATIONS", message: "failed" });
  h.getEl("explain-input").value = "git add 是什麼？";
  assert.equal(await h.api.askExplainCard(), false);
  assert.match(h.getEl("explain-result").innerHTML, /HTTP 502/);
}

async function testExplainStaleResponseIgnoredAfterCardSwitch() {
  const explainGate = deferred();
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: {} });
      }
      if (method === "POST" && url === "/api/explain") {
        await explainGate.promise;
        return jsonResponse(200, {
          status: "answered",
          answer: "Q1 的舊回答不該出現在 Q2",
          key_points: ["Q1"],
          citations: [{ source_id: "git:Q1", quote: "Q1 引文" }],
          follow_up_question: null,
          latency_ms: 0.3,
        });
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");
  h.getEl("explain-input").value = "git add 放到哪裡？";

  const stalePromise = h.api.askExplainCard();
  await Promise.resolve();
  // User navigates to Q2 while Q1 explain is still in flight
  h.api.nextCard();
  assert.equal(h.getEl("explain-card-pill").textContent, "Git Q2");
  assert.equal(h.getEl("explain-result").classList.contains("hidden"), true);

  explainGate.resolve();
  assert.equal(await stalePromise, false);
  assert.equal(h.getEl("explain-result").classList.contains("hidden"), true);
  assert.equal(h.getEl("explain-result").innerHTML, "");
}

async function testExplainEscapesHtmlInAnswerAndCitations() {
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: {} });
      }
      if (method === "POST" && url === "/api/explain") {
        return jsonResponse(200, {
          status: "answered",
          answer: "<img src=x onerror=alert(1)> 安全文字",
          key_points: ["ok"],
          citations: [{ source_id: "git:Q1", quote: "<script>evil()</script>" }],
          follow_up_question: "<b>追問</b>",
          latency_ms: 0.2,
        });
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");
  h.getEl("explain-input").value = "測試跳脫";
  assert.equal(await h.api.askExplainCard(), true);
  const html = h.getEl("explain-result").innerHTML;
  assert.doesNotMatch(html, /<img /);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.match(html, /&lt;script&gt;evil\(\)&lt;\/script&gt;/);
}

async function testExplainInputEnterSkipsImeComposingAndSubmitsAfterComposition() {
  let explainCalls = 0;
  const h = createHarness({
    fetchImpl: async (url, opts = {}) => {
      const method = (opts.method || "GET").toUpperCase();
      if (method === "GET" && url === "/api/progress?topic=git") {
        return jsonResponse(200, { topic: "git", items: {} });
      }
      if (method === "POST" && url === "/api/explain") {
        explainCalls++;
        return jsonResponse(200, {
          status: "answered",
          answer: "根據題卡 git:Q1：暫存區說明。",
          key_points: ["Staging Area"],
          citations: [{ source_id: "git:Q1", quote: "2. Staging Area（暫存區 / Index）" }],
          follow_up_question: null,
          latency_ms: 0.2,
        });
      }
      throw new Error(`Unexpected request ${method} ${url}`);
    },
  });

  await h.api.getInitialSyncPromise();
  h.api.switchMode("flashcard");
  h.getEl("explain-input").value = "暫存區是什麼？";

  // 1. IME composing Enter (isComposing: true) must NOT preventDefault or submit
  let prevented1 = false;
  const sent1 = h.api.handleExplainInputKeydown({
    key: "Enter",
    isComposing: true,
    keyCode: 13,
    preventDefault: () => { prevented1 = true; },
  });
  assert.equal(sent1, false);
  assert.equal(prevented1, false);
  assert.equal(explainCalls, 0);

  // 2. Safari/legacy IME keyCode 229 must NOT preventDefault or submit
  let prevented2 = false;
  const sent2 = h.api.handleExplainInputKeydown({
    key: "Enter",
    isComposing: false,
    keyCode: 229,
    preventDefault: () => { prevented2 = true; },
  });
  assert.equal(sent2, false);
  assert.equal(prevented2, false);
  assert.equal(explainCalls, 0);

  // 3. Regular Enter after composition submits exactly once
  let prevented3 = false;
  const sent3 = h.api.handleExplainInputKeydown({
    key: "Enter",
    isComposing: false,
    keyCode: 13,
    preventDefault: () => { prevented3 = true; },
  });
  assert.equal(sent3, true);
  assert.equal(prevented3, true);
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(explainCalls, 1);
}

await testInitialSyncBlocksEarlyClick();
await testPutAndDeleteErrorsNotSilentlyCommitted();
await testPutFollowedImmediatelyByDeleteIsSerialized();
await testStaticFallback404KeepsLocalStorageWorking();
await testInitialGet500PausesMutationsUntilRetrySucceeds();
await testNoDoubleAdvanceWhenUserNavigatesDuringSave();
await testNullItemsPayloadPreservesCacheAndAllowsRetry();
await testReviewTabUsesApiOrderAndUpdatesOnMastered();
await testReviewApiErrorShowsErrorNotEmpty();
await testStaticModeReviewUsesLocalStorageAndShowsEmptyMsg();
await testReviewFetchSuccessPreservesWriteErrorBanner();
await testReviewTabReconcilesBadgesAndCardStatusFromOtherTab();
await testDelayedReviewJsonDoesNotOverwriteNewWriteAfterLeavingTab();
await testExplainPanelHiddenInStaticModeAndShownInApiMode();
await testExplainCardRendersAnswerCitationsAmbiguousAndTimeout();
await testExplainStaleResponseIgnoredAfterCardSwitch();
await testExplainEscapesHtmlInAnswerAndCitations();
await testExplainInputEnterSkipsImeComposingAndSubmitsAfterComposition();
console.log("git_frontend_sync: 18/18 scenarios passed");
