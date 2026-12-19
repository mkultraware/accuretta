"""MCP servers show their service's own logo: Simple Icons (CC0) or the lobe-icons
set the model menu uses, picked by the bridge from the server's name, the package or
image its command runs, or its web address. A server with no logo of its own gets
the Model Context Protocol mark, never a look-alike, and a brand that is also an
everyday word ("linear", "box") counts only when it is the whole name or the address.
"""
import hashlib
import json
import re
import unittest

import bridge
from accuretta.agent import mcp_install
from accuretta.runtime.logos import MCP_LOGO_FALLBACK, mcp_server_logo

VENDOR = bridge.ROOT / "assets" / "vendor"


class MatchTests(unittest.TestCase):
    CASES = [
        # name, command, args, url -> logo
        ("github", "npx", ["-y", "@modelcontextprotocol/server-github"], "", "simple-icons/github"),
        ("gh", "docker", ["run", "-i", "--rm", "-e", "GITHUB_PERSONAL_ACCESS_TOKEN",
                          "ghcr.io/github/github-mcp-server"], "", "simple-icons/github"),
        ("work", "", [], "https://api.githubcopilot.com/mcp/", "simple-icons/github"),
        ("payments", "", [], "https://mcp.stripe.com", "simple-icons/stripe"),
        ("stripe", "npx", ["-y", "@stripe/mcp", "--tools=all"], "", "simple-icons/stripe"),
        ("linear", "npx", ["-y", "mcp-remote", "https://mcp.linear.app/sse"], "", "simple-icons/linear"),
        ("brave-search", "npx", ["-y", "@modelcontextprotocol/server-brave-search"], "", "simple-icons/brave"),
        ("google-drive", "npx", ["-y", "@modelcontextprotocol/server-gdrive"], "", "simple-icons/googledrive"),
        ("postgres", "docker", ["run", "-i", "--rm", "mcp/postgres", "postgresql://db"], "", "simple-icons/postgresql"),
        ("git", "uvx", ["mcp-server-git", "--repository", "."], "", "simple-icons/git"),
        ("aws-docs", "uvx", ["awslabs.aws-documentation-mcp-server@latest"], "", "lobe-icons/aws"),
        ("exa", "npx", ["-y", "exa-mcp-server"], "", "lobe-icons/exa"),
        ("hf", "", [], "https://huggingface.co/mcp", "lobe-icons/huggingface"),
        ("docker", "docker", ["mcp", "gateway", "run"], "", "simple-icons/docker"),
        # any shipped brand, when it is the whole name, package or address
        ("godot", "npx", ["-y", "godot-mcp"], "", "simple-icons/godotengine"),
        ("pythonanywhere-mcp-server", "uvx", ["pythonanywhere-mcp-server"], "", "simple-icons/pythonanywhere"),
        ("blender", "uvx", ["blender-mcp"], "", "simple-icons/blender"),
        ("kali", "docker", ["run", "-i", "kali-mcp"], "", "simple-icons/kalilinux"),
    ]

    def test_known_services_get_their_logo(self):
        for name, command, args, url, want in self.CASES:
            with self.subTest(name=name):
                self.assertEqual(mcp_server_logo(name, command, args, url), want)

    def test_no_logo_of_its_own_gets_the_mcp_mark(self):
        for name, command, args in (("filesystem", "npx", ["-y", "@modelcontextprotocol/server-filesystem", "C:/x"]),
                                    ("playwright", "npx", ["@playwright/mcp@latest"]),
                                    ("slack", "npx", ["-y", "@modelcontextprotocol/server-slack"]),
                                    ("my-tools", "python", ["server.py"]),
                                    # a script the command runs is not a package ("x.py" is no X)
                                    ("osint", "python", ["x.py"]), ("vulns", "node", ["C:/tools/box/run.js"]),
                                    ("osint", "python", ["osint_server.py"]),
                                    ("vulns", "python", ["vulns.py"]),
                                    # everyday server names that are also brand names
                                    ("shell", "npx", ["shell-mcp"]), ("files", "node", ["files.js"]),
                                    ("time", "uvx", ["mcp-server-time"]),
                                    ("memory", "npx", ["-y", "@modelcontextprotocol/server-memory"]),
                                    # a brand inside a longer name of another kind
                                    ("unity-editor-tools", "npx", ["unity-editor-tools"])):
            with self.subTest(name=name):
                self.assertEqual(mcp_server_logo(name, command, args), MCP_LOGO_FALLBACK)

    def test_everyday_words_need_the_whole_name(self):
        self.assertEqual(mcp_server_logo("linear-algebra", "uvx", ["linear-algebra-mcp"]), MCP_LOGO_FALLBACK)
        self.assertEqual(mcp_server_logo("make-notes", "node", ["notes.js"]), MCP_LOGO_FALLBACK)
        self.assertEqual(mcp_server_logo("box", "npx", ["box-mcp"]), "simple-icons/box")

    def test_the_runner_is_not_the_brand(self):
        # docker / npx only start the server: a dockerized GitHub server is GitHub's
        self.assertEqual(mcp_server_logo("", "docker", ["run", "mcp/github"]), "simple-icons/github")

    def test_every_pick_is_a_shipped_file(self):
        for name, command, args, url, want in self.CASES:
            self.assertTrue((VENDOR / f"{want}.svg").is_file(), want)
        self.assertTrue((VENDOR / f"{MCP_LOGO_FALLBACK}.svg").is_file())

    def test_the_connect_card_gets_it_too(self):
        shown = mcp_install._display({"name": "stripe", "command": "npx", "args": ["-y", "@stripe/mcp"],
                                      "env": {"STRIPE_SECRET_KEY": "sk_test_x"}})
        self.assertEqual(shown["logo"], "simple-icons/stripe")
        self.assertNotIn("sk_test_x", repr(shown))


class FileTests(unittest.TestCase):
    def test_simple_icons_are_plain_glyphs(self):
        files = list((VENDOR / "simple-icons").glob("*.svg"))
        self.assertGreater(len(files), 3000)
        for svg in files:
            with self.subTest(svg=svg.name):
                text = svg.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?i)<script|\son\w+\s*=|href\s*=|<image|<use\b|<foreignobject|url\(|<style")
                self.assertEqual({t.lower() for t in re.findall(r"<\s*([A-Za-z][\w:-]*)", text)} - {"svg", "title", "path"}, set())

    def test_licenses_and_credits_ship_with_them(self):
        for name in ("LICENSE.md", "DISCLAIMER.md", "NOTICE.md"):
            self.assertTrue((VENDOR / "simple-icons" / name).is_file(), name)
        # icons under their own license were left out, except git (CC BY 3.0, credited)
        notice = (VENDOR / "simple-icons" / "NOTICE.md").read_text(encoding="utf-8")
        self.assertIn("git.svg", notice)
        self.assertIn("CC BY 3.0", notice)
        self.assertIn("godotengine.svg", notice)
        # share-alike, MIT/Apache-style and custom licenses stay out
        for left_out in ("jenkins", "deno", "sanity", "storybook", "rust"):
            self.assertFalse((VENDOR / "simple-icons" / f"{left_out}.svg").exists(), left_out)

    def test_every_icon_matches_its_recorded_checksum(self):
        sums = {}
        for line in (VENDOR / "simple-icons" / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, name = line.split("  ", 1)
            sums[name] = digest
        files = {p.name: p for p in (VENDOR / "simple-icons").glob("*.svg")}
        self.assertEqual(set(sums), set(files))
        for name, path in files.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), sums[name], name)

    def test_the_index_only_points_at_shipped_icons(self):
        keys = json.loads((VENDOR / "simple-icons" / "index.json").read_text(encoding="utf-8"))["keys"]
        self.assertEqual(keys["godot"], "godotengine")
        for word in ("shell", "files", "task", "time", "memory"):
            self.assertNotIn(word, keys)
        for slug in set(keys.values()):
            self.assertTrue((VENDOR / "simple-icons" / f"{slug}.svg").is_file(), slug)

    def test_the_pages_check_the_logo_name_before_using_it(self):
        for js in ("ui-mcp-servers.js", "ui-mcp-connect.js", "ui-mcp-quick-look.js"):
            src = (bridge.ROOT / "web" / "ui" / js).read_text(encoding="utf-8")
            with self.subTest(js=js):
                self.assertIn(r"/^(?:simple-icons|lobe-icons)\/[\w-]+$/.test(", src)


if __name__ == "__main__":
    unittest.main()
