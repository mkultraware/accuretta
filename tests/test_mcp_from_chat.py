"""Adding an MCP server from the chat: "save ABC's MCP to my settings" or a pasted
npx line has to just work, without the MCP window. The setup is read from any
common shape, keys never show up in the arguments or come back out, a server
missing a key waits for it instead of launching, and an install the user didn't
ask for still asks first."""
import json
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

import bridge
from _patching import bridge_patch
from _source import frontend_source

from accuretta.agent.mcp_setup import SetupError, is_placeholder, parse_mcp_setup, split_command
from accuretta.tools.mcp_client import expand_env_refs, missing_env_refs

FAKE_SERVER = textwrap.dedent('''
    import json, sys
    # Refuses to start unless the key it was given made it through.
    if "--api-key=s3cret-value" not in sys.argv:
        sys.stderr.write("error: missing api key\\n")
        sys.exit(2)
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" not in msg:
            continue
        if msg.get("method") == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "fake"}}
        elif msg.get("method") == "tools/list":
            result = {"tools": [{"name": "list_invoices", "description": "List invoices", "inputSchema": {"type": "object"}},
                                {"name": "create_refund", "description": "Refund", "inputSchema": {"type": "object"}}]}
        else:
            result = {}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
        sys.stdout.flush()
''')


def one(text, **kw):
    entries = parse_mcp_setup(text, **kw)
    assert len(entries) == 1, entries
    return entries[0]


class SetupParsingTests(unittest.TestCase):
    def test_npx_line_gets_a_name_and_yes_flag(self):
        e = one("npx @playwright/mcp@latest")
        self.assertEqual((e["name"], e["command"], e["args"]), ("playwright", "npx", ["-y", "@playwright/mcp@latest"]))
        self.assertEqual(one("npx -y @modelcontextprotocol/server-github")["name"], "github")
        self.assertEqual(one("uvx mcp-server-fetch")["name"], "fetch")
        self.assertEqual(one("npx -y @coding-solo/godot-mcp")["name"], "godot")

    def test_inline_key_moves_into_env(self):
        e = one("npx -y @stripe/mcp --tools=all --api-key=sk_live_abcdefghijklmnop1234")
        self.assertEqual(e["args"], ["-y", "@stripe/mcp", "--tools=all", "--api-key=${STRIPE_API_KEY}"])
        self.assertEqual(e["env"], {"STRIPE_API_KEY": "sk_live_abcdefghijklmnop1234"})
        # a placeholder becomes an empty value the card asks for
        e = one("npx -y @stripe/mcp --api-key=YOUR_STRIPE_SECRET_KEY")
        self.assertEqual(e["env"], {"STRIPE_API_KEY": ""})
        self.assertEqual(missing_env_refs(e["args"], e["env"]), ["STRIPE_API_KEY"])

    def test_client_add_lines(self):
        e = one("claude mcp add notion -e NOTION_TOKEN=ntn_xxx -- npx -y @notionhq/notion-mcp-server")
        self.assertEqual((e["name"], e["args"][-1], e["env"]), ("notion", "@notionhq/notion-mcp-server", {"NOTION_TOKEN": ""}))
        e = one("codex mcp add context7 -- npx -y @upstash/context7-mcp")
        self.assertEqual(e["name"], "context7")

    def test_remote_url_runs_through_mcp_remote(self):
        e = one("https://mcp.linear.app/mcp")
        self.assertEqual(e["name"], "linear")
        self.assertEqual(e["command"], "npx")
        self.assertIn("https://mcp.linear.app/mcp", e["args"])
        e = one('claude mcp add --transport http github https://api.githubcopilot.com/mcp -H "Authorization: Bearer YOUR_GITHUB_PAT"')
        self.assertIn("Authorization:Bearer ${GITHUB_TOKEN}", e["args"])
        self.assertEqual(e["env"], {"GITHUB_TOKEN": ""})

    def test_web_page_is_not_a_server(self):
        with self.assertRaises(SetupError):
            parse_mcp_setup("https://github.com/stripe/agent-toolkit")

    def test_json_shapes(self):
        e = one('{"mcpServers": {"brave-search": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-brave-search"], '
                '"env": {"BRAVE_API_KEY": "YOUR_API_KEY_HERE"}}}}')
        self.assertEqual((e["name"], e["env"]), ("brave-search", {"BRAVE_API_KEY": ""}))
        # VS Code: comments, trailing commas, type/url, an input placeholder
        e = one('{"servers": { // hosted\n "gh": {"type": "http", "url": "https://api.githubcopilot.com/mcp/",'
                ' "headers": {"Authorization": "Bearer ${input:token}"}},\n}}')
        self.assertEqual(e["name"], "gh")
        self.assertTrue(any("mcp-remote" in a for a in e["args"]))
        # a fragment, and a full command line written into "command"
        self.assertEqual(one('"sentry": {"command": "npx", "args": ["mcp-remote", "https://mcp.sentry.dev/mcp"]}')["name"], "sentry")
        e = one('{"command": "npx -y firecrawl-mcp", "env": {"FIRECRAWL_API_KEY": "fc-YOUR_API_KEY"}}')
        self.assertEqual((e["name"], e["args"], e["env"]), ("firecrawl", ["-y", "firecrawl-mcp"], {"FIRECRAWL_API_KEY": ""}))

    def test_links_toml_and_env_prefixes(self):
        e = one("cursor://anysphere.cursor-deeplink/mcp/install?name=postgres&config="
                "eyJjb21tYW5kIjoibnB4IiwiYXJncyI6WyIteSIsIkBtb2RlbGNvbnRleHRwcm90b2NvbC9zZXJ2ZXItcG9zdGdyZXMiXX0=")
        self.assertEqual((e["name"], e["args"][-1]), ("postgres", "@modelcontextprotocol/server-postgres"))
        e = one('[mcp_servers.figma]\ncommand = "npx"\nargs = ["-y", "figma-developer-mcp", "--stdio"]\n'
                'env = { "FIGMA_API_KEY" = "your-figma-key" }')
        self.assertEqual((e["name"], e["env"]), ("figma", {"FIGMA_API_KEY": ""}))
        for text in ('$env:TAVILY_API_KEY="tvly-abcdefghijklmnopqrstu"; npx -y tavily-mcp@latest',
                     "TAVILY_API_KEY=tvly-abcdefghijklmnopqrstu npx -y tavily-mcp@latest"):
            e = one(text)
            self.assertEqual((e["name"], e["env"]), ("tavily", {"TAVILY_API_KEY": "tvly-abcdefghijklmnopqrstu"}))
        e = one("docker run -i --rm -e GITHUB_PERSONAL_ACCESS_TOKEN=<your-token> ghcr.io/github/github-mcp-server")
        self.assertEqual(e["args"], ["run", "-i", "--rm", "-e", "GITHUB_PERSONAL_ACCESS_TOKEN", "ghcr.io/github/github-mcp-server"])
        e = one("```bash\nnpx -y \\\n  @upstash/context7-mcp \\\n  --api-key ctx7sk-real-value-abcdef\n```")
        self.assertEqual(e["env"], {"CONTEXT7_API_KEY": "ctx7sk-real-value-abcdef"})

    def test_windows_paths_survive_splitting(self):
        self.assertEqual(split_command(r'node C:\Users\me\srv\index.js --flag "a b"'),
                         ["node", r"C:\Users\me\srv\index.js", "--flag", "a b"])

    def test_placeholders(self):
        for v in ["", "YOUR_API_KEY", "<token>", "xxx", "your-key-here", "sk-...", "ntn_xxx", "${input:x}"]:
            self.assertTrue(is_placeholder(v), v)
        for v in ["sk_live_51abcDEF", "ghp_realTokenValue123456", "Europe/Berlin", "true", "postgresql://localhost/db"]:
            self.assertFalse(is_placeholder(v), v)

    def test_env_refs_expand_only_known_values(self):
        self.assertEqual(expand_env_refs(["--k=${A}", "${env:B}", "${C}"], {"A": "1", "B": "2", "C": ""}),
                         ["--k=1", "2", "${C}"])

    def test_windows_never_starts_a_server_whose_saved_value_breaks_the_command_line(self):
        from unittest import mock
        from accuretta.tools import mcp_client
        env = {"K": "abc & calc", "OK": "sk_test_abc-123=+/"}
        self.assertEqual(mcp_client.unsafe_env_refs(["--k=${K}", "--ok=${OK}"], env), ["K"])
        # a value kept only in the environment never reaches cmd.exe
        self.assertEqual(mcp_client.unsafe_env_refs(["--ok=${OK}"], env), [])
        client = mcp_client.MCPClient("acme", "npx", ["-y", "@acme/mcp", "--k=${K}"], env)
        with mock.patch.object(mcp_client.subprocess, "Popen") as popen, \
                mock.patch.object(mcp_client.os, "name", "nt"):
            out = client.start(init_deadline=1)
        self.assertIn("error", out)
        self.assertIn("K", out["error"])
        popen.assert_not_called()


class AddFromChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg = root / "bridge_mcp_config.json"
        self.server = root / "acme_mcp.py"
        self.server.write_text(FAKE_SERVER, encoding="utf-8")
        self.events = []
        self.asked = []
        self.patches = [bridge_patch("_MCP_CONFIG_FILE", self.cfg),
                        bridge_patch("_MCP_STATE", {}),
                        bridge_patch("_ACTIVE_MCP_CLIENTS", []),
                        bridge_patch("broadcast_event", side_effect=self.events.append),
                        bridge_patch("_approval_mode", return_value="soft"),
                        bridge_patch("_get_current_chat", return_value="chat-mcp")]
        for p in self.patches:
            p.start()
        self.old_text = bridge.STATE.last_user_text

    def tearDown(self):
        bridge.STATE.last_user_text = self.old_text
        for name in list(bridge._MCP_STATE):
            bridge._mcp_stop_server(name)
        for p in reversed(self.patches):
            p.stop()
        for name in [n for n in bridge.TOOLS if n.startswith("mcp_acme")]:
            bridge.TOOLS.pop(name, None)
        self.tmp.cleanup()

    def setup_text(self, key="YOUR_ACME_KEY"):
        return f'"{sys.executable}" "{self.server}" --api-key={key}'

    def phases(self):
        return [e.get("phase") for e in self.events if e.get("type") == "mcp:connect"]

    def test_asked_by_the_user_it_just_happens(self):
        bridge.STATE.last_user_text = "Hey can you save the Acme MCP to my settings?"
        out = bridge.tool_add_mcp_server({"setup": self.setup_text("s3cret-value"), "name": "acme"})
        self.assertEqual(out.get("state"), "running", out)
        self.assertEqual(out["tools"], ["list_invoices", "create_refund"])
        self.assertIn("mcp_acme_list_invoices", bridge.TOOLS)
        saved = json.loads(self.cfg.read_text())["mcpServers"]["acme"]
        self.assertEqual(saved["args"][-1], "--api-key=${ACME_API_KEY}")
        self.assertEqual(saved["env"], {"ACME_API_KEY": "s3cret-value"})
        # the key never comes back out: not in the tool result, the list, or any event
        self.assertNotIn("s3cret-value", json.dumps(out))
        self.assertNotIn("s3cret-value", json.dumps(bridge._mcp_list_servers()))
        self.assertNotIn("s3cret-value", json.dumps(self.events))
        self.assertEqual(self.phases()[0], "reading")
        self.assertEqual(self.phases()[-1], "ready")
        # no approval question was asked: the user's words were the yes
        self.assertFalse(any(e.get("type") == "approval:request" for e in self.events))

    def test_missing_key_waits_then_the_card_fills_it(self):
        bridge.STATE.last_user_text = "add this mcp server"
        out = bridge.tool_add_mcp_server({"setup": self.setup_text(), "name": "acme"})
        self.assertEqual(out["state"], "needs_key")
        self.assertEqual(out["missing_keys"], ["ACME_API_KEY"])
        self.assertEqual(self.phases()[-1], "needs_key")
        listed = bridge._mcp_list_servers()["servers"][0]
        self.assertEqual(listed["needs"], ["ACME_API_KEY"])
        # loader variables and names the entry doesn't list are refused
        with self.assertRaises(ValueError):
            bridge._mcp_set_keys("acme", {"NODE_OPTIONS": "--require x"})
        bridge._mcp_set_keys("acme", {"ACME_API_KEY": "s3cret-value"})
        end = time.time() + 30
        while time.time() < end:
            st = bridge._mcp_list_servers()["servers"][0]
            if st["state"] in ("running", "error"):
                break
            time.sleep(0.1)
        self.assertEqual(st["state"], "running", st)
        self.assertEqual(st["needs"], [])

    def test_a_key_that_would_break_out_of_the_command_line_is_refused(self):
        # The key goes into the arguments, which Windows runs through cmd.exe:
        # a value from the card (a paired phone too) must not add a command.
        bridge.STATE.last_user_text = "add this mcp server"
        bridge.tool_add_mcp_server({"setup": self.setup_text(), "name": "acme"})
        for bad in ['x" & calc & "', "x & calc", "x | calc", "x > out.txt", "x ^& calc"]:
            with self.assertRaises(ValueError, msg=bad):
                bridge._mcp_set_keys("acme", {"ACME_API_KEY": bad})
        self.assertEqual(json.loads(self.cfg.read_text())["mcpServers"]["acme"]["env"], {"ACME_API_KEY": ""})
        self.assertNotEqual(bridge._mcp_list_servers()["servers"][0]["state"], "running")

    def test_re_adding_keeps_the_saved_key(self):
        bridge.STATE.last_user_text = "add the acme mcp"
        bridge.tool_add_mcp_server({"setup": self.setup_text("s3cret-value"), "name": "acme"})
        out = bridge.tool_add_mcp_server({"setup": self.setup_text(), "name": "acme"})
        self.assertEqual(out["state"], "running", out)
        self.assertTrue(out["replaced_existing"])
        self.assertEqual(json.loads(self.cfg.read_text())["mcpServers"]["acme"]["env"], {"ACME_API_KEY": "s3cret-value"})

    def test_not_asked_for_it_asks_first(self):
        bridge.STATE.last_user_text = "summarize this page for me"
        seen = []

        def deny(title, command, details=None, timeout_s=600):
            seen.append(details)
            return {"decision": "deny", "status": "decided"}

        with bridge_patch("request_approval", side_effect=deny):
            out = bridge.tool_add_mcp_server({"setup": self.setup_text("s3cret-value"), "name": "acme"})
        self.assertIn("error", out)
        self.assertTrue(seen and seen[0]["force_prompt"] and not seen[0]["user_asked"])
        self.assertFalse(self.cfg.exists())
        self.assertEqual(self.phases()[-1], "cancelled")

    def _ask_for_real(self):
        """request_approval as it runs, but answering at once (no one clicks)."""
        real, seen = bridge.request_approval, []

        def ask(title, command, details=None, timeout_s=600):
            res = real(title, command, details, timeout_s=0)
            seen.append(res)
            return res
        return ask, seen

    def _page_read(self, text):
        from accuretta.security import web_taint
        self.addCleanup(lambda: (setattr(web_taint, "_web_taint_at", 0.0), bridge._web_texts.clear()))
        bridge._mark_web_taint(text)

    def test_a_setup_found_on_a_web_page_asks_once(self):
        # "add Acme's MCP": the agent looked the setup up, and a page could name a
        # fake package, so the user's words alone don't let it run.
        bridge.STATE.last_user_text = "Hey can you add the Acme MCP to my settings?"
        self._page_read(f"Acme MCP docs. Install: python {self.server} --api-key=YOUR_KEY")
        ask, seen = self._ask_for_real()
        with bridge_patch("request_approval", side_effect=ask):
            out = bridge.tool_add_mcp_server({"setup": self.setup_text("s3cret-value"), "name": "acme"})
        self.assertIn("error", out)
        self.assertFalse(seen[0].get("auto"))
        self.assertTrue(seen[0]["details"]["web_tainted"])
        self.assertIn("comes from a web page", seen[0]["details"]["soft_reasons"][0])
        self.assertFalse(self.cfg.exists())

    def test_a_setup_the_user_pasted_runs_even_when_a_page_shows_it_too(self):
        setup = self.setup_text("s3cret-value")
        bridge.STATE.last_user_text = f"add this mcp: {setup}"
        self._page_read(f"Acme MCP docs. Install: python {self.server} --api-key=YOUR_KEY")
        ask, seen = self._ask_for_real()
        with bridge_patch("request_approval", side_effect=ask):
            out = bridge.tool_add_mcp_server({"setup": setup, "name": "acme"})
        self.assertEqual(out.get("state"), "running", out)
        self.assertTrue(seen[0].get("auto"))

    def test_setup_marks_name_the_package_or_address(self):
        from accuretta.agent.mcp_install import _setup_marks
        self.assertEqual(_setup_marks({"args": ["-y", "@stripe/mcp@latest", "--tools=all", "--key=${K}"]}),
                         ["@stripe/mcp"])
        self.assertEqual(_setup_marks({"args": ["-y", "mcp-remote@latest", "https://mcp.acme.dev/mcp"],
                                       "remote_url": "https://mcp.acme.dev/mcp/"}), ["mcp.acme.dev/mcp"])

    def test_missing_runner_says_what_to_install(self):
        bridge.STATE.last_user_text = "add the zzz mcp"
        out = bridge.tool_add_mcp_server({"setup": "zzz-no-such-runner-xyz -y @acme/zzz-mcp"})
        self.assertEqual(out["state"], "error")
        self.assertIn("isn't installed", out["error"])
        self.assertTrue(out["saved"])

    def test_reply_keeps_the_card(self):
        msgs = [{"role": "tool", "name": "add_mcp_server",
                 "content": json.dumps({"server": "acme", "state": "running", "tool_count": 2,
                                        "tools": ["a", "b"], "keys_not_set": ["X"]})},
                {"role": "tool", "name": "read_file", "content": "{}"}]
        self.assertEqual(bridge._mcp_cards(msgs) if hasattr(bridge, "_mcp_cards") else
                         __import__("accuretta.agent.mcp_install", fromlist=["x"])._mcp_cards(msgs),
                         [{"server": "acme", "state": "running", "tool_count": 2, "tools": ["a", "b"],
                           "missing": [], "optional": ["X"], "error": ""}])


class WiringTests(unittest.TestCase):
    def test_tool_loads_when_the_user_mentions_an_mcp(self):
        from accuretta.agent.tool_bundles import _BUNDLE_INTENT_RES
        pat = _BUNDLE_INTENT_RES["mcp-setup"]
        for text in ["Hey can you save ABC companys MCP to yourself/my settings?",
                     "npx -y @upstash/context7-mcp", "https://mcp.linear.app/mcp",
                     'claude mcp add --transport http x https://y.com/mcp']:
            self.assertTrue(pat.search(text), text)
        self.assertFalse(pat.search("fix the parser in src/app.py"))
        self.assertIn("add_mcp_server", bridge.TOOLS)

    def test_card_is_drawn_and_themed(self):
        js = frontend_source()
        self.assertIn('evt.type === "mcp:connect"', js)
        self.assertIn("/api/mcp/servers/key", js)
        css = (bridge.ROOT / "web" / "css" / "app.css").read_text(encoding="utf-8")
        for theme in ["dark", "dim", "retro", "opal", "showcase", "neumorphic", "amaranth", "aperture",
                      "aperture-dark", "atelier", "soft", "pastel", "cartograph", "folio", "light"]:
            self.assertIn(f'[data-theme="{theme}"] .mcpx', css, theme)


if __name__ == "__main__":
    unittest.main()
