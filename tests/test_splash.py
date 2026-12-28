"""The first thing on screen (accuretta_app.py): the splash in the theme the app was last
closed in, with the version in sight, and the line the shutdown window shows while it saves.
accuretta_app.py is read as source, not imported (see test_desktop_close.py)."""
import ast
import base64
import re
import unittest
from pathlib import Path

import bridge
from _source import frontend_source

SOURCE = (bridge.ROOT / "accuretta_app.py").read_text(encoding="utf-8")
HTML = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
CSS = (bridge.ROOT / "web" / "css" / "colors_and_type.css").read_text(encoding="utf-8")
DESIGN = (bridge.ROOT / "web" / "css" / "design.css").read_text(encoding="utf-8")
THEMES = sorted(set(re.findall(r'<option value="([\w-]+)"', HTML[HTML.index('id="set-theme"'):].split("</select>")[0])))


def splash(theme, failed=False):
    names = {"_theme_values", "_splash_palette", "_splash_type", "_logo_data_uri", "_read_app_version", "_build_splash_html"}
    nodes = []
    for node in ast.parse(SOURCE).body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("_LIGHT_THEMES", "_SPLASH_FONTS"):
            nodes.append(node)
    ns = {"bridge": bridge, "re": re, "base64": base64, "Path": Path, "PORT": 8787, "_read_saved_theme": lambda: theme}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "accuretta_app.py", "exec"), ns)
    return ns["_build_splash_html"](failed), ns


class SplashTests(unittest.TestCase):
    def test_every_theme_has_its_own_ground_and_the_version(self):
        version = re.search(r'id="brand-v">v([\d.]+)<', HTML).group(1)
        self.assertGreaterEqual(len(THEMES), 10)
        for theme in THEMES:
            for failed in (False, True):
                with self.subTest(theme=theme, failed=failed):
                    html, ns = splash(theme, failed)
                    self.assertIn(f'<span id="version">{version}</span>', html)
                    self.assertIn(f"--ground: {ns['_theme_values'](theme)('--bg')};", html)
                    self.assertNotRegex(html, r"#version[^{}]*\{[^}]*(display: none|opacity: 0)")
                    # it is shown before the server runs, so nothing in it may need an address
                    self.assertNotRegex(html, r"(src|href)=[\"'](?!data:)|url\((?!data:)")

    def test_the_logo_is_the_real_one(self):
        for theme, name in (("light", "logo-mark-light.png"), ("dark", "logo-mark-dark.png")):
            raw = base64.b64encode((bridge.ROOT / "assets" / "brand" / name).read_bytes()).decode("ascii")
            self.assertEqual(splash(theme)[0].count(raw), 2, "one picture for each stroke")

    def test_the_theme_brings_its_typefaces(self):
        self.assertIn("font-family: 'Inter Tight'", splash("light")[0])
        atelier = splash("atelier")[0]
        self.assertIn("font-family: 'Newsreader'", atelier)
        self.assertNotIn("font-family: 'Inter Tight'", atelier)
        for name in re.findall(r'"([\w/-]+\.woff2?)"\)', SOURCE):
            self.assertTrue((bridge.ROOT / "assets" / "vendor" / "fonts" / name).is_file(), name)

    def test_a_theme_nobody_knows_still_starts(self):
        html, ns = splash("no-such-theme")
        self.assertIn(f"--ground: {ns['_theme_values']('light')('--bg')};", html)

    def test_the_window_opens_in_the_splash_colour(self):
        self.assertIn('background_color=_splash_palette(_read_saved_theme())["bg"]', SOURCE)

    def test_a_failed_start_stands_still_and_says_why(self):
        html = splash("dark", failed=True)[0]
        self.assertIn('<body class="still">', html)
        self.assertIn("The engine did not start", html)
        self.assertIn("8787", html)
        self.assertNotIn('class="still"', splash("dark")[0])

    def test_the_old_dot_splash_is_gone(self):
        self.assertNotIn("glyph", SOURCE)
        self.assertFalse((bridge.ROOT / "web" / "js" / "glyph-field.js").exists())
        self.assertNotIn("glyph-field", (bridge.ROOT / "accuretta" / "server" / "http_handler.py").read_text(encoding="utf-8"))


class ShutdownLineTests(unittest.TestCase):
    def test_one_line_stands_where_the_buttons_were(self):
        block = HTML[HTML.index('id="shutdown-actions"'):][:900]
        self.assertLess(block.index('id="shutdown-state"'), block.index("<button"))
        self.assertIn('role="status"', block)
        self.assertNotIn("apple-loader", HTML + frontend_source())
        self.assertRegex(DESIGN, r'#shutdown-state:not\(\[data-state="failed"\]\) \{ position: absolute;')
        self.assertRegex(DESIGN, r"#shutdown-actions \{ position: relative; \}")

    def test_a_failed_shutdown_gives_the_button_back(self):
        code = frontend_source()
        code = code[code.index("function shutdownState("):][:1900]
        self.assertIn('btn.disabled = line.dataset.state !== "failed"', code)
        self.assertLess(code.index("Couldn't shut down"), code.index("window.__allowClose = true"))


class SidebarNameTests(unittest.TestCase):
    def test_the_name_has_the_row_to_itself(self):
        self.assertRegex(DESIGN, r"@media \(min-width: 600px\) \{ #sidebar \.sb-profile ~ \.grow \{ display: none; \} \}")


class ReadmeTests(unittest.TestCase):
    def test_every_picture_is_there(self):
        text = (bridge.ROOT / "README.md").read_text(encoding="utf-8")
        names = re.findall(r'src="(assets/[^"]+)"', text)
        self.assertIn("assets/docs/accuretta-windows.png", names)
        self.assertIn("assets/docs/accuretta-at-work.gif", names)
        for name in names:
            self.assertTrue((bridge.ROOT / name).is_file(), name)

    def test_the_film_loops(self):
        raw = (bridge.ROOT / "assets" / "docs" / "accuretta-at-work.gif").read_bytes()
        at = raw.index(b"NETSCAPE2.0") + 11
        self.assertEqual(raw[at:at + 5], b"\x03\x01\x00\x00\x00", "0 means for ever")
        self.assertLess(len(raw), 10_000_000, "GitHub's limit for a picture in a page")


if __name__ == "__main__":
    unittest.main()
