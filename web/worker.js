/*
 * Web Worker of FreeCell Coach: the whole game logic runs here, away from the
 * page, so that the screen never freezes while the solver is working.
 *
 * What this file does, exactly:
 * - loads the WebAssembly solver (fc-solve) and Python (Pyodide), then unpacks
 *   app.zip, which holds the Python code, the lessons and the starter deals;
 * - mounts /data on IndexedDB: the database (games, statistics, lessons,
 *   settings, game in progress) is kept in the visitor's browser, and written
 *   after every change. Nothing is sent to any server;
 * - answers the messages of boot.js: {id, method, url, body} gets
 *   {id, status, data}, and {type: "save"} records the game in progress;
 * - runs the queued solvability checks right after each answer, and adds
 *   verified deals to the pool when the player has been idle for a moment.
 * It is a module worker and expects vendor/ next to it (see tools/build.py).
 */
import createSolver from "./vendor/fc-solve/libfreecell-solver.mjs";
import { loadPyodide } from "./vendor/pyodide/pyodide.mjs";

const IDLE_DELAY = 4000;
// The WebAssembly solver has a fixed memory, which a very long search fills up
// (seen near 270,000 iterations): every search stops before that.
const MAX_ITERATIONS = 150000;

/** Returns solve(board, cells, preset, budgetMs): the moves, as fc-solve prints them. */
async function loadSolver() {
  const create = () => createSolver({
    locateFile: (name) => new URL(`vendor/fc-solve/${name}`, import.meta.url).href,
  });
  let current = wrap(await create());
  // A solver that crashed cannot be used again: a new one is loaded. Meanwhile
  // the Python solver takes over.
  return (...args) => {
    if (!current) return "ERROR solver reloading";
    try {
      return current(...args);
    } catch (error) {
      console.warn("The solver stopped:", error);
      current = null;
      create().then((M) => { current = wrap(M); });
      return "ERROR solver stopped";
    }
  };
}

function wrap(M) {
  const solveBoard = M.cwrap("freecell_solver_user_solve_board", "number", ["number", "string"]);
  const readPreset = M.cwrap("freecell_solver_user_cmd_line_read_cmd_line_preset", "number",
    ["number", "string", "number", "number", "number", "string"]);
  const nextMove = M.cwrap("freecell_solver_user_get_next_move", "number", ["number", "number"]);
  const stringify = M.cwrap("freecell_solver_user_stringify_move_ptr", "number",
    ["number", "number", "number", "number"]);
  const malloc = M.cwrap("malloc", "number", ["number"]);
  const free = M.cwrap("free", null, ["number"]);

  return (board, cells, preset, budgetMs) => {
    const start = performance.now();
    const solver = M._freecell_solver_user_alloc();
    const buffer = malloc(2048);
    try {
      M.setValue(buffer, 0, "i32");
      if (preset !== "default" && readPreset(solver, preset, 0, buffer, 0, null) !== 0) {
        return "ERROR preset";
      }
      M._freecell_solver_user_set_num_freecells(solver, cells);
      // Solve by slices of 1000 iterations to respect the time budget.
      let limit = 1000;
      M._freecell_solver_user_limit_iterations_long(solver, limit);
      let code = solveBoard(solver, board);
      while (code === 5) {
        if (performance.now() - start > budgetMs) return "TIMEOUT";
        if (limit >= MAX_ITERATIONS) return "Iterations count exceeded.";
        limit += 1000;
        M._freecell_solver_user_limit_iterations_long(solver, limit);
        code = M._freecell_solver_user_resume_solution(solver);
      }
      if (code === 1) return "I could not solve this game.";
      if (code !== 0) return "ERROR " + code;
      const moves = [];
      const move = buffer + 1024;
      while (nextMove(solver, move) === 0) {
        const text = stringify(solver, buffer, move, 0);
        moves.push(M.UTF8ToString(text || buffer));
        if (text && text !== buffer) free(text);
      }
      return moves.join("\n");
    } finally {
      M._freecell_solver_user_free(solver);
      free(buffer);
    }
  };
}

const progress = (text) => self.postMessage({ type: "progress", text });

let api = null;
let FS = null;
let syncing = Promise.resolve();
let idleTimer = 0;

const sync = (fromBrowser) => new Promise((resolve, reject) => {
  FS.syncfs(fromBrowser, (error) => (error ? reject(error) : resolve()));
});

/** Write the database to IndexedDB, one write at a time. */
function persist() {
  syncing = syncing.then(() => sync(false)).catch((error) => {
    console.error(error);
    self.postMessage({ type: "storage-error" });
  });
}

function scheduleIdleWork(delay = IDLE_DELAY) {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    if (!api.generate_one()) return;
    persist();
    scheduleIdleWork(1500);
  }, delay);
}

async function start() {
  progress("Loading the solver…");
  const solve = await loadSolver();
  progress("Loading the game engine…");
  const py = await loadPyodide({ indexURL: new URL("vendor/pyodide/", import.meta.url).href });
  const [archive, formats] = await Promise.all([
    fetch("app.zip").then((r) => { if (!r.ok) throw new Error("app.zip"); return r.arrayBuffer(); }),
    fetch("static/cards/formats.json").then((r) => r.text()),
  ]);
  py.unpackArchive(archive, "zip", { extractDir: "/app" });

  progress("Opening your saved games…");
  FS = py.FS;
  FS.mkdirTree("/data");
  FS.mount(FS.filesystems.IDBFS, {}, "/data");
  try {
    await sync(true);
  } catch (error) {
    console.error(error);
    self.postMessage({ type: "storage-error" });
  }
  py.runPython(`
import os, sys
os.environ["FREECELL_DATA_DIR"] = "/data"
os.environ["FREECELL_LOG_PATH"] = "/tmp/freecell_coach.log"
os.environ["FREECELL_LOG_LEVEL"] = "WARNING"
sys.path.insert(0, "/app")
`);
  api = py.pyimport("webapi");
  const boot = JSON.parse(api.start(solve, formats));
  persist();
  self.postMessage({ type: "ready", boot });
  scheduleIdleWork();
}

const ready = start().catch((error) => {
  console.error(error);
  self.postMessage({ type: "failed", text: String(error?.message || error) });
  throw error;
});

self.onmessage = async ({ data: message }) => {
  await ready;
  if (message.type === "save") {
    api.save();
    persist();
    return;
  }
  const answer = JSON.parse(api.handle(message.method, message.url, message.body ?? null));
  self.postMessage({ id: message.id, status: answer.status, data: answer.data });
  setTimeout(() => {
    api.run_pending();
    persist();
  }, 0);
  scheduleIdleWork();
};
