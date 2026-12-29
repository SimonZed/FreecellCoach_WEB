/*
 * Start-up of the web version of FreeCell Coach.
 *
 * What this file does, exactly:
 * - refuses to run the game in a second tab, as two tabs would overwrite each
 *   other's saved games;
 * - starts the worker (worker.js), shows what is being loaded, and puts the
 *   data the desktop server used to write into the page (texts, lessons,
 *   settings, card formats) into the same window.FC_* variables;
 * - only then loads the interface scripts (music, tutorial, layout, app);
 * - offers window.FCBackend.request(url, options), which app.js calls instead
 *   of fetch(): the request goes to the worker and the answer comes back;
 * - asks the worker to record the game in progress when the page is hidden.
 *   It does not ask for "persistent" storage: Firefox would show a permission
 *   question on opening, and saving works without it.
 */
(() => {
  "use strict";

  const SCRIPTS = ["music", "tutorial", "layout", "app"];
  const waiting = new Map();
  let lastId = 0;
  let worker = null;

  const overlay = () => document.getElementById("loading-overlay");
  const message = (text) => {
    overlay().hidden = false;
    document.getElementById("loading-text").textContent = text;
  };
  const fail = (text) => {
    message(text);
    overlay().querySelector(".spinner").hidden = true;
  };

  window.FCBackend = {
    request(url, options = {}) {
      return new Promise((resolve) => {
        lastId += 1;
        waiting.set(lastId, resolve);
        worker.postMessage({ id: lastId, url, method: options.method || "GET", body: options.body });
      });
    },
  };

  function loadInterface(boot) {
    window.FC_TEXTS = boot.texts;
    window.FC_LESSONS = boot.lessons;
    window.FC_BOOT = boot.config;
    window.FC_PREFS = boot.preferences;
    window.FC_CARD_FORMATS = boot.card_formats;
    document.documentElement.dataset.theme = boot.preferences.theme;
    overlay().hidden = true;
    for (const name of SCRIPTS) {
      const script = document.createElement("script");
      script.src = `static/js/${name}.js`;
      script.async = false; // keep the order
      document.body.appendChild(script);
    }
  }

  function startWorker() {
    worker = new Worker("worker.js", { type: "module" });
    worker.onerror = () => fail("FreeCell Coach could not start. Please reload the page.");
    worker.onmessage = ({ data }) => {
      if (data.type === "progress") message(data.text);
      else if (data.type === "ready") loadInterface(data.boot);
      else if (data.type === "failed") fail(`FreeCell Coach could not start: ${data.text}`);
      else if (data.type === "storage-error") {
        console.warn("This browser does not keep the saved games.");
      } else {
        waiting.get(data.id)?.(data);
        waiting.delete(data.id);
      }
    };
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") worker.postMessage({ type: "save" });
    });
  }

  message("Loading FreeCell Coach… The first visit downloads a few megabytes.");
  if (!navigator.locks) {
    startWorker();
    return;
  }
  navigator.locks.request("freecell-coach", { ifAvailable: true }, (lock) => {
    if (!lock) {
      fail("FreeCell Coach is already open in another tab. Close it, then reload this page.");
      return undefined;
    }
    startWorker();
    return new Promise(() => {}); // held as long as the page lives
  });
})();
