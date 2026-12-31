# SPDX-License-Identifier: AGPL-3.0-only
"""
Accuretta desktop launcher.

Turns Accuretta into a real windowed application with NO stray console windows:
it starts the existing bridge in-process (a background thread, not a separate
console) and opens the live app in a native OS webview. The window loads the
exact same URL your browser loads, rendered by the same engine (WebView2 =
Chromium on Windows 11), so it looks and behaves pixel-for-pixel identical to
the browser. No frontend or bridge code is reimplemented here.

Run it directly during development (no console window):
    pythonw accuretta_app.py

Package it into a single windowed .exe (no console) with PyInstaller:
    pip install pywebview pyinstaller
    pyinstaller --noconfirm --windowed --name Accuretta ^
        --add-data "index.html;." --add-data "accuretta-notch.html;." ^
        --add-data "web;web" --add-data "assets;assets" ^
        --add-data "ghidra_worker.py;." --add-data "speech_worker.py;." --add-data "manifest.webmanifest;." ^
        --icon assets/icons/accuretta.ico accuretta_app.py

Note: the bridge serves its static files relative to its own directory. When
frozen by PyInstaller (onefile), those live under sys._MEIPASS, so the bridge's
static-file root should resolve there when frozen. That is the one packaging
touch-up; running directly with python needs nothing.
"""

import base64
import os
import re
import socket
import sys
import threading
import time
import json
import urllib.request
from pathlib import Path

# App mode: hide the llama-server console (bridge reads this), and do not let the
# bridge auto-open a browser -- the webview window IS the UI.
os.environ.setdefault("ACCURETTA_APP", "1")
os.environ.setdefault("ACCURETTA_BROWSER", "none")

# When frozen, run from the extracted bundle dir so bridge finds its assets.
if getattr(sys, "frozen", False):
    os.chdir(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))

import webview  # pip install pywebview
import bridge   # the existing server; module-level init runs on import

PORT = int(os.environ.get("ACCURETTA_PORT", "8787"))


def _wait_ready(host: str = "127.0.0.1", port: int = PORT, timeout: float = 180.0) -> bool:
    """Block until the bridge is accepting connections (or give up)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=2) as response:
                if json.load(response).get("application") == "accuretta":
                    return True
                return False
        except (OSError, ValueError):
            time.sleep(0.25)
    return False


def _run_bridge() -> None:
    # bridge.main() creates the HTTP server and blocks in serve_forever(). It runs
    # in a daemon thread so it dies with the app; the bridge's own atexit handlers
    # clean up llama-server on shutdown.
    try:
        bridge.main()
    except Exception as exc:  # keep the window usable even if the bridge stumbles
        print(f"bridge exited: {exc}", file=sys.stderr)


# Single-instance lock: hold a bound socket for the process lifetime so a second
# launch detects the first and bows out, instead of two windows fighting over the
# bridge port (the class of bug behind the earlier "window lingered" shutdown).
_lock_sock = None


def _port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _acquire_single_instance(lock_port: int = 8799) -> bool:
    global _lock_sock
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", lock_port))  # fails if another instance holds it
        s.listen(1)
        _lock_sock = s
        return True
    except OSError:
        try:
            s.close()
        except Exception:
            pass
        return False


# Themes whose splash background needs the dark-ink logo mark. Keep this in
# sync with the actual palette luminance, including the softer and pastel sets.
_LIGHT_THEMES = {"", "light", "soft", "pastel", "retro", "neumorphic", "neobrutalism", "aperture", "folio", "showcase"}
_KNOWN_THEMES = {
    "light", "dark", "dim", "retro", "opal", "showcase",
    "neumorphic", "neobrutalism", "aperture", "aperture-dark", "atelier", "soft",
    "pastel", "cartograph", "amaranth", "folio",
}
_THEME_ALIASES = {
    "neobrutalism": "amaranth",
    "neobrutalism-dark": "amaranth",
    "kinetic": "aperture",
    "aurora": "opal",
    "nebula": "opal",
    "operator": "opal",
    "velvet": "opal",
}


def _read_saved_theme() -> str:
    """The last theme the user saved (settings.json). '' / unknown -> light."""
    try:
        theme = str(bridge.get_settings().get("theme") or "").strip().lower()
        theme = _THEME_ALIASES.get(theme, theme)
        return theme if theme in _KNOWN_THEMES else ""
    except Exception:
        return ""


def _theme_values(theme: str):
    """A lookup for the values `theme` has in colors_and_type.css, so the splash matches the
    app rather than keeping a second copy. `value("--bg")` follows var() to the end; '' when
    the theme or the file does not have it."""
    css = (bridge.ROOT / "web" / "css" / "colors_and_type.css").read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)  # strip comments so [^{}] is safe
    css = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)  # the sizes for small screens
    found = {}
    # light is what no theme looks like; the theme's own block comes last and wins
    for scope in (":root", '[data-theme="light"]') + ((f'[data-theme="{theme}"]',) if theme else ()):
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            if scope in selector:
                found.update((name, val.strip()) for name, val in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))

    def value(name: str, depth: int = 0) -> str:
        out = found.get(name, "")
        m = re.fullmatch(r"var\(\s*(--[\w-]+)\s*\)", out)
        return (value(m.group(1), depth + 1) if depth < 8 else "") if m else out
    return value


def _splash_palette(theme: str) -> dict:
    """The colours of the splash: ground, text, second text tone, hairline and the accent as
    a mark. Falls back to the light theme if the file or a value can't be read."""
    pal = {"bg": "#ffffff", "fg": "#0b0b0d", "muted": "#55555d", "line": "#dedee3", "accent": "#1556f0"}
    try:
        value = _theme_values(theme)
        for key, name in (("bg", "--bg"), ("fg", "--fg"), ("muted", "--fg-muted"),
                          ("line", "--line"), ("accent", "--accent-ink")):
            if re.fullmatch(r"#[0-9a-fA-F]{6}", value(name)):
                pal[key] = value(name)
    except Exception:
        pass
    try:
        colors = bridge.get_settings().get("custom_palettes", {}).get(theme)
        if isinstance(colors, dict) and all(isinstance(colors.get(k), str) and re.fullmatch(r"#[0-9a-fA-F]{6}", colors[k]) for k in ("background", "surface", "accent")):
            pal["bg"] = colors["background"]
            pal["accent"] = colors["accent"]
            rgb = [int(pal["bg"][i:i + 2], 16) / 255 for i in (1, 3, 5)]
            linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
            pal["fg"] = "#202024" if sum(v * w for v, w in zip(linear, (0.2126, 0.7152, 0.0722))) > 0.179 else "#faf9f6"
            mix = lambda part: "#" + "".join(format(int(int(pal["bg"][i:i + 2], 16) * (1 - part) + int(pal["fg"][i:i + 2], 16) * part + 0.5), "02x") for i in (1, 3, 5))
            pal["muted"], pal["line"] = mix(.72), mix(.16)
    except (AttributeError, TypeError, ValueError):
        pass
    return pal


# The typefaces the splash carries with it: it has no address to load a file from. Inter Tight
# is cut down to plain letters and digits (assets/vendor/fonts/splash); Georgia is on every PC.
_SPLASH_FONTS = (
    ("Inter Tight", "400", "splash/inter-tight-400.woff"),
    ("Inter Tight", "600", "splash/inter-tight-600.woff"),
    ("Schibsted Grotesk", "400 700", "atelier/schibsted-grotesk-variable.woff2"),
    ("Newsreader", "400 700", "atelier/newsreader-variable.woff2"),
)


def _splash_type(theme: str) -> dict:
    """The theme's typefaces: `sans` for text, `head` and `weight` for the name, and `faces`,
    the @font-face rules for those of them that Windows does not have."""
    out = {"sans": "'Segoe UI', system-ui, sans-serif", "head": "'Segoe UI', system-ui, sans-serif", "weight": "600", "faces": ""}
    try:
        value = _theme_values(theme)
        out.update(sans=value("--font-sans") or out["sans"], head=value("--font-head") or out["head"],
                   weight=value("--w-head") or out["weight"])
        for family, weight, name in _SPLASH_FONTS:
            path = bridge.ROOT / "assets" / "vendor" / "fonts" / name
            if f"'{family}'" in out["sans"] + out["head"] and path.is_file():
                data = base64.b64encode(path.read_bytes()).decode("ascii")
                out["faces"] += (f"@font-face {{ font-family: '{family}'; font-weight: {weight}; "
                                 f"src: url(data:font/{path.suffix[1:]};base64,{data}); }}\n    ")
    except Exception:
        pass
    return out


def _logo_data_uri(theme: str) -> str:
    """Base64-embed the theme-appropriate logo. The splash renders before the
    bridge serves files, so an HTTP asset path cannot load here."""
    fname = Path("assets/brand") / ("logo-mark-light.png" if theme in _LIGHT_THEMES else "logo-mark-dark.png")
    try:
        raw = (bridge.ROOT / fname).read_bytes()
        return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    except Exception:
        return ""


def _read_app_version() -> str:
    """The release number shown in the app (index.html #brand-v). The splash
    footer displays it, so index.html stays the single source of truth.
    Falls back to the last shipped version if the file can't be read."""
    try:
        html = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        m = re.search(r'id="brand-v">v(\d+\.\d+\.\d+)<', html)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "2.1.1"


def _build_splash_html(failed: bool = False) -> str:
    """The first thing on screen, in the theme the app was last closed in: its ground, its text
    tones, its typefaces.

    The logo draws itself once in its two strokes, then stands still. Under it the name with the
    version, a hairline that fills as the start goes on, and one line that says what is happening,
    with the arrow and the lit words the chat uses while a model thinks (sayThinking in
    ui-send-stream.js). Nothing changes place after it has appeared.
    window.__splashStage(label, pct) moves it on. `failed` is the same page, still, saying that
    the start did not work.
    """
    theme = _read_saved_theme()
    pal, type_ = _splash_palette(theme), _splash_type(theme)
    logo = _logo_data_uri(theme)
    strokes = f'<i><b style="background-image:url({logo})"></b></i>' * 2 if logo else ""
    says = "The engine did not start" if failed else "Starting"
    more = (f"<p>Nothing answered on port {PORT}. The reason is in the logs. "
            "Close this window and start Accuretta again.</p>") if failed else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Accuretta</title>
  <style>
    {type_["faces"]}:root {{ --ground: {pal["bg"]}; --ink: {pal["fg"]}; --quiet: {pal["muted"]}; --line: {pal["line"]}; --mark: {pal["accent"]}; }}
    * {{ box-sizing: border-box; margin: 0; }}
    html, body {{ height: 100%; overflow: hidden; background: var(--ground); }}
    body {{ display: grid; place-content: center; color: var(--ink); font: 400 14px/20px {type_["sans"]};
      -webkit-font-smoothing: antialiased; user-select: none; cursor: default; }}
    main {{ width: 288px; margin-top: -32px; }}

    /* the logo, one stroke after the other: each part is a window on the same picture */
    .mark {{ position: relative; width: 128px; height: 93px; }}
    .mark i {{ position: absolute; inset: 0; clip-path: polygon(0 0, 100% 0, 100% 49.4%, 51.6% 49.4%, 51.6% 54%, 60% 81%, 60% 100%, 0 100%); }}
    .mark i + i {{ clip-path: polygon(51.6% 49.4%, 100% 49.4%, 100% 100%, 60% 100%, 60% 81%, 51.6% 54%); }}
    .mark b {{ position: absolute; inset: 0; background: 0 0 / 100% 100% no-repeat; animation: up 520ms cubic-bezier(.4, 0, .2, 1) 80ms both; }}
    .mark i + i b {{ animation: down 340ms cubic-bezier(.4, 0, .2, 1) 520ms both; }}
    @keyframes up {{ from {{ clip-path: inset(100% 0 0); }} to {{ clip-path: inset(0); }} }}
    @keyframes down {{ from {{ clip-path: inset(49% 0 51%); }} to {{ clip-path: inset(49% 0 0); }} }}

    h1 {{ margin-top: 24px; font: {type_["weight"]} 28px/36px {type_["head"]}; letter-spacing: -.02em; white-space: nowrap; }}
    h1 span {{ margin-left: 8px; color: var(--quiet); font-weight: 400; font-variant-numeric: tabular-nums lining-nums; }}
    .bar {{ height: 1px; margin: 16px 0 12px; background: var(--line); }}
    .bar i {{ display: block; height: 1px; background: var(--mark); transform: scaleX(0); transform-origin: 0 0; transition: transform 700ms cubic-bezier(.2, .8, .2, 1); }}
    .now {{ display: flex; align-items: center; gap: 8px; height: 20px; margin-left: -4px; color: var(--quiet); letter-spacing: -.02em; }}
    h1, .bar, .now, p {{ animation: in 320ms ease-out 420ms both; }}
    @keyframes in {{ from {{ opacity: 0; }} }}

    .now svg {{ position: relative; top: 1px; flex: none; width: 16px; height: 16px; overflow: visible; fill: none; stroke-width: 16; stroke-linecap: round; stroke-linejoin: round; }}
    .now svg path {{ stroke: var(--quiet); opacity: .4; }}
    .now svg path + path {{ stroke: var(--ink); stroke-width: 22; opacity: 1; stroke-dasharray: 100 300; stroke-dashoffset: 110; animation: draw 2600ms infinite; }}
    @keyframes draw {{ 0% {{ stroke-dashoffset: 110; animation-timing-function: cubic-bezier(.4, 0, .2, 1); }} 26% {{ stroke-dashoffset: 0; }}
      62% {{ stroke-dashoffset: 0; animation-timing-function: cubic-bezier(.4, 0, .2, 1); }} 88%, 100% {{ stroke-dashoffset: -110; }} }}
    #says {{ position: relative; white-space: pre; transition: opacity 140ms; }}
    #says.out {{ opacity: 0; }}
    #says span {{ animation: lit 2600ms infinite; animation-delay: var(--at); }}
    @keyframes lit {{ 0%, 10% {{ color: var(--quiet); }} 13%, 54% {{ color: var(--ink); }} 76%, 100% {{ color: var(--quiet); }} }}
    .still .now {{ color: var(--ink); margin-left: 0; }}
    .still :is(.now svg, .bar i) {{ display: none; }}
    p {{ margin-top: 4px; color: var(--quiet); }}
    @media (prefers-reduced-motion: reduce) {{ *, * + * {{ animation: none !important; transition: none !important; }} .now svg path + path {{ stroke-dashoffset: 0; }} }}
  </style>
</head>
<body{' class="still"' if failed else ""}>
  <main>
    <div class="mark" role="img" aria-label="Accuretta logo">{strokes}</div>
    <h1>Accuretta<span id="version">{_read_app_version()}</span></h1>
    <div class="bar" aria-hidden="true"><i></i></div>
    <div class="now" role="status"><svg viewBox="0 0 256 256" aria-hidden="true"><path d="M96 48l80 80-80 80"/><path pathLength="100" d="M96 48l80 80-80 80"/></svg><span id="says">{says}</span></div>
    {more}
  </main>
  <script>
    (function () {{
      var says = document.getElementById('says'), fill = document.querySelector('.bar i');
      var began = performance.now(), stood = 0, next = null, waiting = 0;
      // The words light up one letter after the other, on the same beat as the arrow.
      function write(text) {{
        says.setAttribute('aria-label', text);
        says.textContent = '';
        var beat = (performance.now() - began) % 2600;
        text.split('').forEach(function (letter, n) {{
          var one = document.createElement('span');
          one.textContent = letter;
          one.style.setProperty('--at', (n * 42 - beat) + 'ms');
          says.appendChild(one);
        }});
        stood = performance.now();
      }}
      // A quick start goes through its stages faster than anyone reads: each one stands long
      // enough, and only the newest is shown after it.
      function change() {{
        waiting = 0;
        says.classList.add('out');
        setTimeout(function () {{ write(next); says.classList.remove('out'); }}, 140);
      }}
      window.__splashStage = function (label, pct) {{
        if (label && label !== (next || says.textContent)) {{
          next = label;
          if (!waiting) waiting = setTimeout(change, Math.max(0, 600 - (performance.now() - stood)));
        }}
        if (typeof pct === 'number') fill.style.transform = 'scaleX(' + Math.max(0, Math.min(100, pct)) / 100 + ')';
      }};
      window.__splashReadyAt = began;
      if (!document.body.classList.contains('still')) write(says.textContent);
    }})();
  </script>
</body></html>"""


class DesktopWindowApi:
    def __init__(self):
        self._window = None
        # A close goes straight through once the app means it (the shutdown
        # dialog's buttons, the bridge stopping) or before the app's UI is up.
        self._allow_close = False
        self._app_loaded = False
        self._microphone_ok = False

    def allow_microphone(self):
        """The page asked in Accuretta's own words and the user said yes: the
        window's own popup ("127.0.0.1:8787 wants to ...") has nothing left to ask."""
        self._microphone_ok = True
        return True

    def close_window(self):
        if self._window is not None:
            self._allow_close = True
            # Destroying synchronously inside the WebView2 bridge callback can
            # leave the callback waiting on the window it is trying to close.
            # Let the callback return, then close on the GUI thread.
            threading.Timer(0.05, self._window.destroy).start()
        return True


def _session_ending() -> bool:
    """True while Windows is shutting down or signing out. Closing must not
    wait on the in-app dialog then, or the app would hold up the shutdown."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))  # SM_SHUTTINGDOWN
    except Exception:
        return False


def _ask_before_closing(win, api: DesktopWindowApi) -> bool:
    """The window's X (or Alt+F4) opens the in-app shutdown dialog: save the
    session or close without saving. Returning False cancels this close, and
    the dialog's buttons close the window themselves. The page is asked from
    another thread (this handler runs on the GUI thread, which evaluate_js
    needs); if it can't show the dialog within two seconds (still on the
    splash, frozen, failed to start) the window closes as it always did."""
    if api._allow_close or not api._app_loaded or _session_ending():
        return True

    def ask() -> None:
        answer: list = []

        def probe() -> None:
            try:
                answer.append(win.evaluate_js(
                    "window.accurettaRequestQuit ? window.accurettaRequestQuit() : false"))
            except Exception:
                pass  # no answer: close below

        waiter = threading.Thread(target=probe, daemon=True)
        waiter.start()
        waiter.join(2.0)
        if not answer or answer[0] is not True:
            api._allow_close = True
            try:
                win.destroy()
            except Exception:
                pass

    threading.Thread(target=ask, daemon=True).start()
    return False


def _microphone_answer(api: DesktopWindowApi, kind: str, address: str) -> bool:
    """True when the window may hand over the microphone without its own popup:
    the user allowed it in the app, and it is the app's own page that asks."""
    return (api._microphone_ok and kind == "Microphone"
            and address.rstrip("/") == f"http://127.0.0.1:{PORT}")


def _answer_microphone(win, api: DesktopWindowApi) -> None:
    """Windows: answer WebView2's microphone question for the app's own page.
    Everything else (another page, the camera) keeps the window's own popup."""
    if sys.platform != "win32":
        return
    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState
        from System import Action

        def asked(_sender, args) -> None:
            if _microphone_answer(api, str(args.PermissionKind), str(args.Uri)):
                args.State = CoreWebView2PermissionState.Allow
                # The page asks again after every start, so nothing is kept in the profile.
                args.SavesInProfile = False

        def attach() -> None:
            view = win.native.browser.webview
            view.CoreWebView2.PermissionRequested += asked

        win.native.Invoke(Action(attach))      # WebView2 only talks to the window's thread
    except Exception as exc:
        # The window's own popup asks instead.
        print(f"  microphone: using the window's own question ({type(exc).__name__}: {exc})", flush=True)


def _watch_bridge(win, api: DesktopWindowApi) -> None:
    """Close the window (exit the app) once the bridge stops responding, e.g.
    right after the in-app shutdown dialog stops it."""
    time.sleep(3)
    misses = 0
    while True:
        if bridge._shutdown_ready.is_set():
            api._allow_close = True
            try:
                win.destroy()
            except Exception:
                pass
            return
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=1):
                misses = 0
        except OSError:
            misses += 1
            if misses >= 2:
                api._allow_close = True
                try:
                    win.destroy()
                except Exception:
                    pass
                return
        time.sleep(1)


_APP_ICON = str(bridge.ROOT / "assets" / "icons" / "accuretta.ico")


def _set_app_identity() -> None:
    """Windows: give the process its own taskbar identity so it doesn't group
    under python/pythonw (which also shows Python's icon). Must run before the
    first window is created or the taskbar has already bound it to python."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        aumid = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        aumid.argtypes = [ctypes.c_wchar_p]
        aumid("Accuretta.Desktop")
    except Exception:
        pass


def main() -> int:
    if not _acquire_single_instance():
        if sys.platform == "win32":
            import ctypes
            user32 = ctypes.windll.user32
            user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            user32.FindWindowW.restype = ctypes.c_void_p
            user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            hwnd = user32.FindWindowW(None, "Accuretta")
            if hwnd:
                user32.ShowWindow(hwnd, 9)
                user32.SetForegroundWindow(hwnd)
        return 0

    # Show the branded splash immediately; boot the bridge in the background and
    # swap to the live app the moment it's ready.
    # text_select=True: pywebview disables page text selection by default, which
    # meant you couldn't highlight-and-copy part of a reply in the desktop app
    # (only the whole message via the copy button). Turning it on restores normal
    # selection + Ctrl+C + right-click copy. UI chrome stays unselectable via the
    # `user-select: none` CSS on buttons, the sidebar, and code line numbers.
    _set_app_identity()
    splash_created_at = time.monotonic()
    desktop_api = DesktopWindowApi()
    win = webview.create_window("Accuretta", html=_build_splash_html(), js_api=desktop_api,
                                width=1440, height=920, min_size=(960, 640),
                                # no white window before the splash, nor between it and the app
                                background_color=_splash_palette(_read_saved_theme())["bg"],
                                text_select=True)
    desktop_api._window = win
    win.events.closing += lambda: _ask_before_closing(win, desktop_api)

    def _boot() -> None:
        def _stage(label: str, pct: int) -> None:
            # Push a live boot stage into the splash (label + progress fill).
            try:
                win.evaluate_js(f"window.__splashStage && window.__splashStage({label!r}, {pct})")
            except Exception:
                pass

        if not _port_in_use(PORT):
            _stage("Starting", 20)
            threading.Thread(target=_run_bridge, daemon=True).start()
        else:
            _stage("Already running, connecting", 40)
        _stage("Starting", 60)
        if _wait_ready():
            _stage("Opening", 100)
            # Measure from the splash document's final script, not from Python's
            # pre-window setup. That keeps the guaranteed warm-launch interval
            # tied to content the user could actually see.
            try:
                elapsed_ms = win.evaluate_js(
                    "window.__splashReadyAt == null ? null : "
                    "performance.now() - window.__splashReadyAt"
                )
                elapsed = float(elapsed_ms) / 1000.0
                if not 0.0 <= elapsed < 3600.0:
                    raise ValueError("invalid splash clock")
            except Exception:
                elapsed = time.monotonic() - splash_created_at
            time.sleep(max(0.38, 1.45 - elapsed))
            _answer_microphone(win, desktop_api)
            win.load_url(f"http://127.0.0.1:{PORT}")
            desktop_api._app_loaded = True
            threading.Thread(target=_watch_bridge, args=(win, desktop_api), daemon=True).start()
        else:
            win.load_html(_build_splash_html(failed=True))

    # gui='edgechromium' forces WebView2 on Windows for identical Chromium rendering.
    # private_mode=False + a stable storage_path: pywebview defaults to private
    # mode, which tells WebView2 to DISCARD localStorage/cookies between launches
    # — that wiped the cost widget's all-time token counters every restart (the
    # card read $0.00 until you chatted again). Pin the profile under the app's
    # own data dir (same place chats.json lives) so it persists like everything else.
    _storage = str(bridge.DATA / "webview")
    try:
        os.makedirs(_storage, exist_ok=True)
    except Exception:
        _storage = None
    webview.start(_boot, gui="edgechromium" if sys.platform == "win32" else None,
                  private_mode=False, storage_path=_storage,
                  # Without this pywebview stamps python.exe's icon on the window.
                  icon=_APP_ICON if os.path.isfile(_APP_ICON) else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
