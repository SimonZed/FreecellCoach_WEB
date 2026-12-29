# FreeCell Coach — web version

The web version of [FreeCell Coach](https://github.com/SimonZed/FreecellCoach),
made to be published at `https://solvableklondike.com/freecell/`.

Everything runs in the visitor's browser: the Python game engine (with
[Pyodide](https://pyodide.org)) and the
[Freecell Solver](https://fc-solve.shlomifish.org/) compiled to WebAssembly.
The server only sends files. Games, statistics and settings stay in the
browser. It is made for a computer screen.

## Build and try

Python 3.11 or later, nothing to install:

```powershell
python tools/build.py
python tools/serve.py
```

Then open <http://127.0.0.1:8123/freecell/>.

## Publish

Copy the content of `dist/` to the `freecell/` folder of the site. The server
must send this Content-Security-Policy for `/freecell/`:

```
default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'
```

## Layout

| Folder | Content |
|---|---|
| `web/` | Page, interface scripts, cards, music. `boot.js` and `worker.js` are specific to the web. |
| `app/` | Python code. Copied unchanged from the desktop version 1.2.0, except `webapi.py`, which takes the place of the Flask server. |
| `vendor/` | Pyodide 314.0.8 and the WebAssembly solver, as downloaded. |
| `tools/` | Build and local test server. |

## Differences from the desktop version

- The optional AI narration is not included (no button ever used it, and an API
  key cannot be kept secret in a web page).
- The pool of verified deals grows only while the page is open, and is limited.
- One tab at a time, so that two tabs do not overwrite each other's games.
- The desktop tests (`tests/`) stay in the desktop repository.

## License

MIT, see `LICENSE`. Third-party components: `THIRD-PARTY-LICENSES.txt`.
