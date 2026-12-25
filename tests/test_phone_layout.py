"""The layout with less room (web/css/phone.css and the scripts beside it).

Under 1200px the sidebar is a rail, under 840 controls grow for fingers, and
under 600 there is one place at a time: Sessions, Files, Security and Settings
on a bar at the bottom, and a chat that covers it. The chat's header is a back
arrow, its title over one status line, and More. The folder sits in the message
box, menus come up from the bottom edge, and Settings is a list, then a page."""
import re
import unittest

import bridge
from _source import frontend_source
from accuretta.agent.chat_index import _chat_preview


def _braced(css: str, head: str) -> str:
    """The body of the block that starts at `head` (brace-matched)."""
    start = css.index("{", css.index(head))
    depth = 0
    for i in range(start, len(css)):
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                return css[start + 1:i]
    raise AssertionError(f"unclosed block: {head}")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


class PhoneStylesheet(unittest.TestCase):
    def setUp(self):
        self.css = (bridge.ROOT / "web" / "css" / "phone.css").read_text(encoding="utf-8")
        self.phone = _flat(_braced(self.css, "@media (max-width: 599px)"))
        self.touch = _flat(_braced(self.css, "@media (max-width: 839px)"))

    def test_loads_after_the_shared_design_and_is_served(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        links = re.findall(r'<link rel="stylesheet" href="/web/css/([\w-]+)\.css', index)
        self.assertLess(links.index("design"), links.index("phone"))
        handler = (bridge.ROOT / "accuretta" / "server" / "http_handler.py").read_text(encoding="utf-8")
        # whitelisted, and in the no-cache list so a phone never keeps an old copy
        self.assertEqual(handler.count('"web/css/phone.css"'), 2)

    def test_a_wide_window_only_loses_the_phone_parts(self):
        outside = re.sub(r"/\*.*?\*/", "", self.css, flags=re.S)
        for head in ("@media (max-width: 599px)", "@media (max-width: 839px)", "@media (max-width: 1199px)",
                     "@media (min-width: 600px) and (max-width: 1199px)", "@media (hover: none)"):
            outside = outside.replace(_braced(outside, head), "")
        rules = [r.strip() for r in re.findall(r"([^{}]+\{[^{}]+\})", outside)]
        self.assertEqual(rules, ["#m-back, #m-chat-status, .mobile-tabs, .settings-back { display: none; }"])

    def test_small_screen_rules_live_in_this_file_only(self):
        for name in ("app", "workbench", "ui-pass", "workspace-shell"):
            css = (bridge.ROOT / "web" / "css" / f"{name}.css").read_text(encoding="utf-8")
            self.assertNotIn("@media (max-width: 600px)", css, name)

    def test_four_places_on_a_bar_that_a_chat_covers(self):
        self.assertIn(".mobile-tabs { position: fixed; inset: auto 0 0 0;", self.phone)
        self.assertIn("grid-template-columns: repeat(4, minmax(0, 1fr))", self.phone)
        self.assertIn('body[data-place="chat"] .mobile-tabs { display: none; }', self.phone)
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'data-mtab="(\w+)"', index), ["sessions", "files", "security", "settings"])

    def test_header_is_back_title_status_and_more(self):
        self.assertIn("#app .topbar #m-back { display: inline-flex;", self.phone)
        self.assertIn("#app .topbar :is(.wb-tabs, .client-context-control, #btn-toggle-preview) { display: none; }", self.phone)
        self.assertIn("#app .topbar .m-chat-status { position: relative; display: block;", self.phone)
        # the name and its line are one tap target, tall enough for a finger
        self.assertIn('.m-chat-status::before { content: ""; position: absolute; inset: -24px 0 -4px; }', self.phone)
        # the status bar is a wide window's; its row must not stay behind
        self.assertIn(".wb-statusbar { display: none; }", self.touch)
        self.assertIn("#app > .center { grid-template-rows: 64px minmax(0, 1fr) auto auto; }", self.touch)

    def test_controls_are_big_enough_for_fingers(self):
        shared = _flat((bridge.ROOT / "web" / "css" / "colors_and_type.css").read_text(encoding="utf-8"))
        block = _braced(shared, "@media (max-width: 839px)")
        self.assertIn("--ctl: 44px;", block)

    def test_text_is_smaller_on_a_phone_and_the_page_never_zooms_into_a_field(self):
        shared = _flat((bridge.ROOT / "web" / "css" / "colors_and_type.css").read_text(encoding="utf-8"))
        block = _braced(shared, "@media (max-width: 599px), (hover: none) and (max-height: 500px)")
        for size in ("--t-body: 14px; --l-body: 20px;", "--t-read: 14px; --l-read: 20px;",
                     "--t-title: 16px; --l-title: 24px;", "--t-large: 20px; --l-large: 28px;"):
            self.assertIn(size, block)
        self.assertNotIn("--ctl", block)             # the text shrinks, what a finger hits doesn't
        self.assertGreater(shared.index("(max-width: 599px)"), shared.index("(max-width: 839px)"))
        # iOS zooms the page into a field with text under 16px, unless the page says no
        page = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertRegex(page, r'<meta name="viewport" content="[^"]*maximum-scale=1')

    def test_the_line_under_a_reply_stays_one_line(self):
        for rule in ("#app .bubble-meta > .m-line { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
                     "#app .bubble-meta:not(.shows-sum) .m-when ~ .m-sum, #app .bubble-meta.shows-sum .m-when { display: none; }"):
            self.assertIn(rule, self.phone)
        src = frontend_source()
        self.assertIn('classList.toggle("shows-sum")', src)
        # app.js hands the maker of that line to both places that write it
        app = (bridge.ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertGreaterEqual(app.count("wbReplyLine: (...args) => wbReplyLine(...args)"), 2)

    def test_undo_and_review_always_fit_beside_the_count(self):
        self.assertIn("#app #chat-inner .turn-changes .tc-head { display: grid; grid-template-columns: minmax(0, 1fr) auto;", self.phone)
        self.assertIn("#app #chat-inner .turn-changes .tc-actions { grid-area: 1 / 2 / span 2; }", self.phone)
        self.assertIn("#app #chat-inner .turn-changes .tc-openfolder { display: none; }", self.phone)

    def test_the_copy_button_never_lies_on_the_code(self):
        design = _flat((bridge.ROOT / "web" / "css" / "design.css").read_text(encoding="utf-8"))
        at = design.index("pre.code-card:has(> .code-card-actions)")
        self.assertIn("grid-template-columns: minmax(0, 1fr) auto", design[at:at + 300])

    def test_only_a_notice_shows_above_the_box(self):
        self.assertIn(".composer-wrap > .composer-projects:not(.inbox-on) { display: none; }", self.phone)
        self.assertIn("#app .composer .composer-tools > #project-chip { display: grid;", self.phone)
        self.assertIn("#app .composer #btn-perms > :not(.ph) { display: none; }", self.phone)

    def test_menus_come_up_from_the_bottom_edge(self):
        sheet = self.phone[self.phone.index(":is(.wb-menu, .project-menu,"):]
        sheet = sheet[:sheet.index("}")]
        for needle in (".model-pill-menu", ".perms-popover", ".ctx-breakdown", "position: fixed !important;",
                       "inset: auto 0 0 0 !important;", "env(safe-area-inset-bottom, 0px)"):
            self.assertIn(needle, sheet)

    def test_shutdown_never_shows_on_a_phone(self):
        # the sidebar's foot holds the power button, More holds the other way in
        self.assertRegex(self.phone, r"#app #sidebar :is\([^)]*\.sb-bottom[^)]*\) \{ display: none; \}")
        self.assertIn('.topbar-more-menu [data-more="shutdown"] { display: none; }', self.phone)

    def test_settings_is_a_list_then_one_page(self):
        self.assertIn("#settings-drawer.has-page:not(.is-searching) .settings-tools { display: none; }", self.phone)
        self.assertIn("#settings-drawer .settings-back { display: inline-grid;", self.phone)
        self.assertIn("#settings-body :is([data-desk], .desk-only) { display: none; }", self.phone)

    def test_second_pane_covers_the_chat(self):
        self.assertIn("#app > .preview { position: fixed; inset: 0;", self.phone)

    def test_no_line_above_the_phone_prompt_box(self):
        box = self.phone[self.phone.index("#app .composer-wrap {"):]
        self.assertNotIn("border", box[:box.index("}")])


class PhoneScripts(unittest.TestCase):
    def setUp(self):
        self.src = frontend_source()

    def test_a_waiting_approval_is_checked_again_when_the_chat_changes(self):
        tree = (bridge.ROOT / "web" / "ui" / "ui-file-tree.js").read_text(encoding="utf-8")
        self.assertIn("window.Acc.syncComposerInbox = sync;", tree)
        self.assertGreaterEqual(self.src.count("window.Acc?.syncComposerInbox?.();"), 2)

    def test_status_line_under_the_title(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        # a real button: it opens the context card
        self.assertRegex(index, r'<button[^>]*id="m-chat-status"')
        self.assertIn('id="m-chat-status-text"', index)
        self.assertIn("function renderPhoneStatus(isStreaming)", self.src)
        for words in ('"waiting for you"', '"loading the model"', '"no model loaded"', '"working"', "% of context"):
            self.assertIn(words, self.src)

    def test_layout_switch_moves_chip_and_model_both_ways(self):
        helpers = (bridge.ROOT / "web" / "ui" / "ui-render-helpers.js").read_text(encoding="utf-8")
        self.assertIn("if (mobile && projectChip.previousElementSibling !== access) access.after(projectChip);", helpers)
        self.assertIn("else if (!mobile && projectChip.parentNode !== projectStrip) projectStrip.prepend(projectChip);", helpers)
        self.assertIn("if (mobile && modelGroup.previousElementSibling !== addBtn) addBtn.after(modelGroup);", helpers)
        self.assertIn("else if (!mobile && modelGroup.nextElementSibling !== actBtn) actBtn.before(modelGroup);", helpers)

    def test_every_script_agrees_on_where_a_phone_starts(self):
        # The stylesheet starts at 599px; a script asking at 600 would disagree for one width.
        self.assertNotIn("(max-width: 600px)", self.src)
        self.assertIn('const isMobile = () => window.matchMedia("(max-width: 599px)").matches;', self.src)

    def test_stopped_and_failed_handoffs_are_marked(self):
        self.assertIn('(row._notificationCancelled ? " is-stopped" : row._notificationFailed ? " is-failed" : "")', self.src)

    def test_every_settings_page_opens_on_a_phone(self):
        settings = (bridge.ROOT / "web" / "ui" / "ui-settings.js").read_text(encoding="utf-8")
        for page in ("general", "profile", "appearance", "usage", "memory", "tools", "storage", "model", "performance",
                     "generation", "developer", "approvals", "security", "red-team", "skills", "github", "email", "remote"):
            self.assertIn(f'{{ id: "{page}", label:', settings, page)
        self.assertNotIn("desk: true", settings)
        # what only makes sense at the PC still stays there
        self.assertIn('const SETTINGS_DESK_SECTIONS = ["keyboard-shortcuts", "preview", "machine-context"];', settings)
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('<div class="form-row desk-only">\n      <label>First-run setup</label>', index)

    def test_no_pc_folder_window_away_from_the_pc(self):
        chat = (bridge.ROOT / "web" / "ui" / "ui-chat.js").read_text(encoding="utf-8")
        self.assertIn('const atThePc = !document.body.classList.contains("remote-client");', chat)
        self.assertIn("if (atThePc) parts.push('<button type=\"button\" class=\"mm-row\" id=\"project-open-folder\"", chat)
        app = (bridge.ROOT / "web" / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn("body.remote-client :is(#project-open-folder, #ws-browse-btn, #btn-browse-models-dir) {", app)
        handler = (bridge.ROOT / "accuretta" / "server" / "http_handler.py").read_text(encoding="utf-8")
        route = handler[handler.index('if p == "/api/browse-folder":'):]
        self.assertLess(route.index("if not self._from_this_pc():"), route.index("filedialog"))

    def test_the_bar_takes_you_back_to_the_list_you_came_from(self):
        tabs = (bridge.ROOT / "web" / "ui" / "ui-mobile-tabs.js").read_text(encoding="utf-8")
        self.assertIn('$("#m-back")?.addEventListener("click", () => goTo(lastList));', tabs)
        self.assertIn('document.body.dataset.place = now;', tabs)
        # Settings and Security open from many places: the bar follows them itself
        self.assertIn('["settings-drawer", "security-page"].forEach(', tabs)
        # every model in one sheet on phones
        self.assertIn(": phone ? groups : groups.filter(g => g.family === mp.family);", self.src)

    def test_settings_drawer_does_not_slide_in_on_load(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('<aside class="drawer settings-window" id="settings-drawer"', index)

    def test_the_real_logo_opens_a_new_session(self):
        palette = (bridge.ROOT / "web" / "ui" / "ui-command-palette.js").read_text(encoding="utf-8")
        # the app's own icon, not a redrawn one: the picture on the home screen and in the README
        self.assertIn('<img class="wv-mark" src="/assets/brand/logo-mark-dark.png"', palette)
        self.assertNotIn("brand-mark", palette)
        self.assertTrue((bridge.ROOT / "assets" / "brand" / "logo-mark-dark.png").is_file())

    def test_a_long_menu_scrolls_instead_of_squeezing_its_rows(self):
        design = (bridge.ROOT / "web" / "css" / "design.css").read_text(encoding="utf-8")
        self.assertIn(".wb-menu > * { flex-shrink: 0; }", design)

    def test_ios_background_stream_recovery_hooks(self):
        live = (bridge.ROOT / "web" / "ui" / "ui-live-events.js").read_text(encoding="utf-8")
        send_stream = (bridge.ROOT / "web" / "ui" / "ui-send-stream.js").read_text(encoding="utf-8")
        self.assertIn("function adoptOwnTurn(", live)
        self.assertIn("last_event_id=", live)
        self.assertIn('window.addEventListener("pageshow"', live)
        self.assertIn("hiddenFor >= 1500", live)
        self.assertIn("async function recoverDisconnectedTurn(", send_stream)
        self.assertIn("agentRow._handedOffToSSE = true;", send_stream)
        self.assertIn("agentRow._recoveredCompleted = true;", send_stream)


class ChatPreview(unittest.TestCase):
    def test_plain_start_of_the_latest_answer(self):
        chat = {"messages": [
            {"role": "user", "content": "fix it"},
            {"role": "assistant", "content": "<think>hmm\nlong</think>\n## Done\n- Fixed **the** `postcode` check in [form.js](form.js).\n\nRun npm test."},
            {"role": "assistant", "tool_calls": [{"id": "1"}], "content": "calling a tool"},
        ]}
        self.assertEqual(_chat_preview(chat), "Done Fixed the postcode check in form.js. Run npm test.")

    def test_long_answers_are_cut(self):
        preview = _chat_preview({"messages": [{"role": "assistant", "content": "word " * 60}]})
        self.assertEqual(len(preview), 140)
        self.assertTrue(preview.endswith("…"))

    def test_a_reply_cut_short_by_a_steer_is_skipped(self):
        chat = {"messages": [
            {"role": "assistant", "content": "the full answer"},
            {"role": "user", "content": "write a poem"},
            {"role": "assistant", "content": "Roses are", "_internal": True, "_steer_partial": True},
        ]}
        self.assertEqual(_chat_preview(chat), "the full answer")

    def test_summary_counts_messages(self):
        src = (bridge.ROOT / "accuretta" / "agent" / "chat_index.py").read_text(encoding="utf-8")
        self.assertIn('summary["message_count"] = len(record.get("messages") or [])', src)

    def test_nothing_to_show(self):
        self.assertEqual(_chat_preview({"messages": []}), "")
        self.assertEqual(_chat_preview({"messages": [{"role": "assistant", "content": None}]}), "")
        self.assertEqual(_chat_preview({"messages": [{"role": "assistant", "content": "<think>only thinking"}]}), "")


class FromThisPc(unittest.TestCase):
    """A phone through Tailscale Serve connects from localhost too; its headers
    and the name it asked for tell it apart. What only the PC may do checks this."""

    def _check(self, address, headers):
        from accuretta.server.http_handler import Handler
        fake = type("FakeHandler", (), {})()
        fake.client_address = (address, 1234)
        fake.headers = headers
        fake._peer_is_loopback = lambda: Handler._peer_is_loopback(fake)
        return Handler._from_this_pc(fake)

    def test_the_pc_itself(self):
        self.assertTrue(self._check("127.0.0.1", {}))
        for host in ("127.0.0.1:8787", "localhost:8787", "[::1]:8787"):
            self.assertTrue(self._check("127.0.0.1", {"Host": host}))

    def test_a_phone_through_tailscale_serve(self):
        self.assertFalse(self._check("127.0.0.1", {"Tailscale-User-Login": "someone@example.com"}))
        # a tagged device has no login header
        self.assertFalse(self._check("127.0.0.1", {"Host": "my-pc.tail1234.ts.net"}))
        self.assertFalse(self._check("127.0.0.1", {"Host": "127.0.0.1:8787", "X-Forwarded-For": "100.64.0.9"}))

    def test_nothing_settles_for_a_local_connection(self):
        # servers, the mail account and stored data stay the PC's
        source = (bridge.ROOT / "accuretta/server/http_handler.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("_peer_is_loopback()"), 1)

    def test_another_device(self):
        self.assertFalse(self._check("100.101.102.103", {}))


if __name__ == "__main__":
    unittest.main()
