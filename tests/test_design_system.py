"""One design system for the whole window.

colors_and_type.css is the only file that writes down a size, a typeface or a
colour; design.css, phone.css, looks.css and showcase.css name them. These checks
hold the rules that are easy to break by accident: one spacing scale, six text
sizes, a full set of colours in every theme, and text that can be read."""
import re
import unittest

import bridge

CSS = bridge.ROOT / "web" / "css"
_read = lambda name: re.sub(r"/\*.*?\*/", "", (CSS / name).read_text(encoding="utf-8"), flags=re.S)
TOKENS = _read("colors_and_type.css")
SHARED = ("design.css", "phone.css", "looks.css")
SPACE = {0, 1, 2, 4, 8, 12, 16, 24, 32, 48, 64}
TEXT = {12, 14, 16, 20, 28, 40}
COLOURS = ("ground", "side", "float", "ink", "quiet", "line", "edge", "hover", "on", "accent", "accent-hover",
           "accent-ink", "on-accent", "mine", "mine-ink", "good", "warn", "bad", "m-run", "m-ask", "m-good", "m-bad", "rev", "alarm")


def _themes():
    """{theme: {name: value}} from the blocks that hold a theme's colours."""
    found = {}
    for name, body in re.findall(r'(?m)^\[data-theme="([\w-]+)"\] \{([^}]*)\}', TOKENS):
        found.setdefault(name, {}).update(re.findall(r"--([\w-]+):\s*([^;]+);", body))
    return found


def _light(hex_colour):
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a, b):
    x, y = sorted((_light(a), _light(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


class OneScale(unittest.TestCase):
    def test_spaces_come_from_the_scale(self):
        for name in SHARED:
            for prop, value in re.findall(r"[;{\s](padding(?:-\w+)?|margin(?:-\w+)?|gap|row-gap|column-gap):\s*([^;}]+)", _read(name)):
                if "calc(" in value or "env(" in value:
                    continue
                for number in re.findall(r"(?<![\w.])-?(\d+(?:\.\d+)?)px", value):
                    self.assertIn(float(number), SPACE, f"{name}: {prop}: {value}")

    def test_text_comes_in_six_sizes(self):
        for name in SHARED:
            for size in re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", _read(name)):
                self.assertIn(float(size), TEXT | {24}, name)      # 24 is an icon's

    def test_shared_files_write_down_no_theme_colours(self):
        for name in ("design.css", "phone.css"):
            left = [c for c in re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", re.sub(r'url\([^)]*\)', "", _read(name))) if c.lower() not in ("#000", "#fff")]
            left = [c for c in left if not re.fullmatch(r"#[a-f]{3}|#[a-f]{6}", c)]    # an id such as #add
            self.assertEqual(left, [], name)


class EveryTheme(unittest.TestCase):
    def setUp(self):
        self.themes = _themes()

    def test_all_themes_are_there_with_every_colour(self):
        picker = re.search(r"const THEME_CYCLE = \[(.*?)\]", (bridge.ROOT / "web/ui/ui-draft-picker.js").read_text(encoding="utf-8"), re.S).group(1)
        names = set(re.findall(r'"([\w-]+)"', picker))
        self.assertGreaterEqual(len(names), 15)
        self.assertEqual(names, set(self.themes))
        for theme, colours in self.themes.items():
            self.assertEqual([c for c in COLOURS if c not in colours], [], theme)

    def test_text_can_be_read_and_edges_seen(self):
        for theme, c in self.themes.items():
            for ground in ("ground", "side", "float"):
                for ink in ("ink", "quiet"):
                    with self.subTest(theme=theme, on=ground, text=ink):
                        self.assertGreaterEqual(_contrast(c[ink], c[ground]), 4.5)
            with self.subTest(theme=theme):
                for text in ("accent-ink", "good", "warn", "bad"):
                    self.assertGreaterEqual(_contrast(c[text], c["ground"]), 4.5, text)
                self.assertGreaterEqual(_contrast(c["on-accent"], c["accent"]), 4.5)
                self.assertGreaterEqual(_contrast(c["mine-ink"], c["mine"]), 4.5)
                self.assertGreaterEqual(_contrast(c["edge"], c["ground"]), 3)

    def test_the_hidden_instruction_card_can_be_read(self):
        """The one card with the text and background colours swapped, and its crimson heading."""
        self.assertIn("--rev-ink: var(--ground); --rev-quiet: color-mix(in srgb, var(--ground) 84%, var(--rev));", TOKENS)
        for theme, c in self.themes.items():
            quiet = "#" + "".join(f"{round(int(c['ground'][i:i + 2], 16) * .84 + int(c['rev'][i:i + 2], 16) * .16):02x}" for i in (1, 3, 5))
            with self.subTest(theme=theme):
                for text in (c["ground"], quiet, c["alarm"]):
                    self.assertGreaterEqual(_contrast(text, c["rev"]), 4.5)
                self.assertGreaterEqual(_contrast(c["rev"], c["ground"]), 4.5)      # not like any card around it

    def test_the_older_names_follow_the_new_ones(self):
        for old, new in (("bg", "ground"), ("fg", "ink"), ("fg-muted", "quiet")):
            self.assertIn(f"--{old}: var(--{new});", TOKENS)


class LastWord(unittest.TestCase):
    def test_the_older_sheets_give_way(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        links = re.findall(r'<link rel="stylesheet" href="/web/css/([\w-]+\.css)', index)
        last = links.index("design.css")
        self.assertEqual(links[last:], ["design.css", "phone.css", "showcase.css", "looks.css"])
        for name in links[:last]:
            if name != "colors_and_type.css":
                self.assertIn("@layer app", (CSS / name).read_text(encoding="utf-8"), name)
        self.assertNotIn("opal.css", links)
        for name in links:
            self.assertIn(f"web/css/{name}", bridge.STATIC_WHITELIST)

    def test_the_model_log_scrolls_behind_its_status_line(self):
        # The line stays put while the log scrolls: without a ground of its own the
        # log's text shows through it. The last rule that says so must be a colour.
        design = _read("design.css")
        grounds = re.findall(r"\.backend-status\)? \{[^}]*?background: ([^;]+);", design)
        self.assertEqual(grounds[-1], "var(--ground)")

    def test_a_warning_count_leaves_the_security_label_whole(self):
        # The count took half the row, so its label read "Security over..." with room to spare.
        rule = re.search(r"#sidebar \.sb-sec-count \{([^}]*)\}", _read("design.css")).group(1)
        self.assertIn("flex: 0 0 auto", rule)


if __name__ == "__main__":
    unittest.main()
