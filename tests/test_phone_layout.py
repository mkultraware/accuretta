"""The phone layout (screens 600px wide or less).

Everything for phones lives in web/css/phone.css, which loads last and keeps
every layout rule inside the phone query, so the desktop never sees it. On a
phone: the header is the menu, the chat's title with one status line (folder
chip and what the agent is doing) and task details; the answer is plain text
and your message a soft bubble on the right; the prompt box is one text line
over "+ · model · access … send"; an approval for the chat on screen takes the
prompt box's place and folds back once answered; and an empty session is the
Now screen (running work, what waits for you, recent sessions with the start
of their last answer)."""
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
        self.media = _braced(self.css, "@media (max-width: 600px)")
        self.flat = _flat(self.media)

    def test_loads_last_and_is_served(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        links = re.findall(r'<link rel="stylesheet" href="/web/css/([\w-]+)\.css', index)
        self.assertEqual(links[-1], "phone")
        handler = (bridge.ROOT / "accuretta" / "server" / "http_handler.py").read_text(encoding="utf-8")
        # whitelisted, and in the no-cache list so a phone never keeps an old copy
        self.assertEqual(handler.count('"web/css/phone.css"'), 2)

    def test_layout_rules_stay_inside_the_phone_query(self):
        # Outside the query: hide the phone status line, no hover tooltips on
        # touch screens, the keyframes, and switching animation off.
        outside = self.css.replace(self.media, "")
        outside = re.sub(r"/\*.*?\*/", "", outside, flags=re.S)
        selectors = {s.strip() for s in re.findall(r"([^{};]+)\{", outside)}
        allowed = {
            "#app .topbar .m-chat-status", "@media (hover: none)", ".acc-tooltip",
            "#sidebar :is(.m-sb-head, .sb-link-sub), #chatlist .wb-row-preview",
            "#app .topbar :is(#m-back, .m-home-mark, #m-search), #chat-inner .bubble-when", "@keyframes m-sheet-up",
            "#model-pill-menu.open",
            "@media (max-width: 600px)", "@keyframes m-ask-grow", "@keyframes m-ask-in",
            "@keyframes m-box-back", "@keyframes m-composer-launch", "@keyframes m-plan-dot",
            "from", "to", "0%", "20%", "100%", "0%, 100%", "35%",
            "@media (prefers-reduced-motion: reduce)",
            "#app .composer-wrap > .composer",
        }
        for selector in selectors:
            if selector.startswith("#app .composer-wrap.asking") or selector.startswith("#app .composer-wrap.settle"):
                continue
            self.assertIn(selector, allowed, selector)
        reduced = _flat(_braced(self.css, "@media (prefers-reduced-motion: reduce)"))
        self.assertIn("animation: none !important;", reduced)
        self.assertIn("transition: none;", reduced)

    def test_old_phone_block_left_workbench(self):
        workbench = (bridge.ROOT / "web" / "css" / "workbench.css").read_text(encoding="utf-8")
        self.assertNotIn("/* ---- Phones (2026-12-20", workbench)

    def test_header_is_menu_title_status_and_task_details(self):
        self.assertIn("#app .status-line { display: none !important; }", self.flat)
        self.assertIn("#app .topbar :is(#btn-toggle-sidebar-m, #btn-settings-m, #btn-mobile-menu) { display: none !important; }", self.flat)
        # desktop's standalone folder badge duplicates #project-chip in #m-chat-status
        self.assertIn("#app .topbar #topbar-project-context { display: none !important; }", self.flat)
        # the hidden status bar must not leave an empty grid row above the chat
        self.assertIn("grid-template-rows: auto minmax(0, 1fr) !important;", self.flat)

    def test_conversation_reads_like_a_phone_chat(self):
        self.assertRegex(self.flat, r"\.bubble\.user \{[^}]*border: 1px solid [^}]*border-radius: 22px !important")
        self.assertIn(".avatar", self.media)
        # stop/fail notices stay; the "hand off" button on a finished answer does not
        self.assertIn(".task-handoff:not(.is-stopped, .is-failed) { display: none !important; }", self.flat)

    def test_prompt_box_is_one_line_then_the_controls(self):
        self.assertIn('grid-template-areas: "deck deck" "queue queue" "tray tray" "input input" "tools foot" !important;', self.flat)
        # empty rows above the text must not each add a gap
        self.assertIn("row-gap: 0 !important;", self.flat)
        # the text field grows with its text instead of the script's fixed height
        supports = _flat(_braced(self.media, "@supports (field-sizing: content)"))
        self.assertIn("field-sizing: content;", supports)
        self.assertIn("height: auto !important;", supports)
        # the access menu opens as a sheet above the box, not clipped inside the row
        self.assertIn(":is(.composer-tools, .perms-control) { position: static !important; }", self.flat)
        self.assertRegex(self.flat, r"#perms-popover \{[^}]*bottom: calc\(100% \+ 8px\) !important")

    def test_approval_takes_the_box_and_shows_everything(self):
        self.assertIn(".composer-wrap.asking > .composer { opacity: 0; pointer-events: none; }", self.flat)
        self.assertRegex(self.flat, r"\.revealer-card-body\.strip-body \{[^}]*display: block !important;[^}]*max-height: none !important;[^}]*opacity: 1 !important")
        self.assertIn(".permissions-actions {", self.flat)
        self.assertIn("height: 48px", self.flat)
        self.assertIn("animation: m-ask-grow", self.flat)
        self.assertIn("body.m-asking #app .chat-jump-bottom", self.flat)

    def test_now_screen(self):
        # Now is home: the mark, the folder chip, search and Settings; no title
        self.assertIn("body.m-now #app .topbar :is(#chat-title, #m-chat-status-text) { display: none !important; }", self.flat)
        self.assertIn("body.m-now #app .topbar .m-home-mark { display: block !important;", self.flat)
        self.assertIn("body.m-now #app .topbar :is(#m-search, #btn-settings-m) { display: inline-flex !important;", self.flat)
        self.assertIn("body:not(.m-now) #app .topbar #m-back { display: inline-flex;", self.flat)
        self.assertIn("body.m-now #app .chat-jump-bottom { display: none !important; }", self.flat)
        for needle in (".wv-project-head {", ".wv-project > .wv-recent { padding-left: 27px; }", ".wv-recent.is-needs .wv-row-m { color: var(--warning); }"):
            self.assertIn(needle, self.flat, needle)
        self.assertIn("#app .chat.is-welcome #chat-inner .welcome-v2 { display: none !important; }", self.flat)
        self.assertIn(":root[data-theme] body.m-now #app .composer-wrap > .composer-projects:not(:has(.strip-front.notifications)) { display: none !important; }", self.flat)
        for needle in (".wv-card", ".wv-bar", ".wv-wait", ".wv-recent-p"):
            self.assertIn(needle, self.flat, needle)

    def test_messages_carry_their_time_and_actions(self):
        self.assertIn("border-radius: 22px !important;", self.flat)
        self.assertIn("#app #chat-inner > .bubble-row.user .bubble-col > .bubble-meta { display: none !important; }", self.flat)
        self.assertIn("#app #chat-inner > .bubble-row.user .bubble-actions .bubble-when { order: -2;", self.flat)
        self.assertRegex(self.flat, r"#app #chat-inner \.bubble-actions \.bubble-when \{[^}]*order: 9;")

    def test_access_is_its_icon_and_models_are_a_sheet(self):
        self.assertIn("#btn-perms > :not(.ph) { display: none !important; }", self.flat)
        sheet = self.flat[self.flat.index("#model-pill-menu.open {"):]
        sheet = sheet[:sheet.index("}")]
        for needle in ("position: fixed !important;", "inset: auto 0 0 0 !important;", "border-radius: 22px 22px 0 0 !important;", "animation: m-sheet-up"):
            self.assertIn(needle, sheet)
        self.assertIn("#model-pill-menu .wb-mp-rail { display: none; }", self.flat)
        reduced = _flat(_braced(self.css, "@media (prefers-reduced-motion: reduce)"))
        self.assertIn("#model-pill-menu.open { animation: none !important; }", reduced)

    def test_shutdown_never_shows_on_a_phone(self):
        self.assertIn("#btn-shutdown-side", self.media)

    def test_answer_actions_sit_right_under_the_answer(self):
        # Keep bubble actions tight under the answer on mobile instead of far right.
        self.assertIn("#app #chat-inner .bubble-actions { justify-self: start; display: flex; gap: 1px; margin: -9px 0 0 -5px; opacity: 1; }", self.flat)
        self.assertIn("width: 26px; height: 26px;", self.flat)
        self.assertIn("font-size: 13.5px;", self.flat)
        self.assertIn("font: 400 11.5px/1 var(--font-sans);", self.flat)
        self.assertIn('.bubble-action[data-act="copy"] { order: -1; }', self.flat)

    def test_mobile_dot_field_and_thinking_border_follow_composer_curve(self):
        # transparent composer-wrap + welcome overlays let the tailored mobile
        # dot-matrix and send ripple hug the 22px curved prompt box cleanly.
        self.assertNotIn(".dot-field { display: none", self.flat)
        self.assertRegex(
            self.flat,
            r"#app \.composer-wrap \{[^}]*background: transparent !important;",
        )
        self.assertIn("#app .chat.is-welcome > .chat-scroll { background: transparent !important; }", self.flat)
        self.assertRegex(
            self.flat,
            r"composer\.status-thinking::before \{[^}]*border-radius: 22px !important;",
        )

    def test_now_screen_collapses_groups_fades_bottom_and_signals_new_chat(self):
        self.assertIn("#app .wv-below .wv-category.is-collapsed > .wv-category-body { display: none; }", self.flat)
        self.assertIn("#app .wv-below .wv-project.is-collapsed > .wv-recent { display: none; }", self.flat)
        self.assertIn("-webkit-line-clamp: 1;", self.flat)
        self.assertIn("-webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 140px), transparent 100%);", self.flat)
        self.assertIn("mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 140px), transparent 100%);", self.flat)
        self.assertIn('body.m-now:not(.m-asking) #app .composer-wrap:not(:has(> .composer-projects .strip-front.notifications))::before { content: "New chat";', self.flat)
        self.assertIn("composer.is-launching::before {", self.flat)

    def test_inline_mobile_plan_card(self):
        self.assertIn("#app #chat-inner > .bubble-row:not(.user) .bubble-col > #plan-panel { order: -1; }", self.flat)
        self.assertIn("#app #plan-panel .plan-head { display: none !important; }", self.flat)
        self.assertIn("#app #plan-panel .plan-step.is-active .plan-dots {", self.flat)
        self.assertIn("animation: m-plan-dot 1.2s ease-in-out infinite;", self.flat)
        self.assertIn("#app #plan-panel.m-plan-expanded .plan-text {", self.flat)
        task_js = (bridge.ROOT / "web" / "ui" / "ui-task-progress.js").read_text(encoding="utf-8")
        self.assertIn("function _inlinePlanHost()", task_js)
        self.assertIn('<span class="plan-dots"><i></i><i></i><i></i><i></i></span>', task_js)
        self.assertIn('panel.classList.add("plan-inline-mobile");', task_js)

    def test_steer_is_a_pill_beside_stop(self):
        rule = self.flat[self.flat.index('.wb-act[data-state="steer"] #btn-send {'):]
        rule = rule[:rule.index("}")]
        # the desktop's 44px flex basis and max width squeezed it to "Stee"
        for needle in ("flex: 0 0 auto !important;", "width: auto !important;", "max-width: none !important;", "border-radius: 20px !important;"):
            self.assertIn(needle, rule)

    def test_settings_hide_the_desk_on_phones(self):
        self.assertIn("#settings-drawer :is(.settings-pages [data-desk], .settings-pages-group[data-desk]), #settings-body :is([data-desk], .desk-only) { display: none !important; }", self.flat)

    def test_menu_is_a_sessions_sheet(self):
        for needle in ("#app #sidebar .m-sb-head {", "#app #sidebar #btn-search-sessions {", "#app #sidebar .chatrow.wb-row .wb-row-preview {",
                       "#app #sidebar .chatrow.wb-row .del { display: none !important; }", "#app #sidebar #sb-settings > .sb-link-sub {"):
            self.assertIn(needle, self.flat, needle)
        self.assertIn("#app #sidebar :is(.brand, #btn-new-chat, #sb-security, #sb-customize, #sb-support, #btn-shutdown-side, #sb-usage, .sb-views, .sb-theme) { display: none !important; }", self.flat)
        # app.css shows the menu only while it's open; a display here kept it over the chat
        sheet = self.flat[self.flat.index("#app #sidebar.sidebar {"):]
        self.assertNotIn("display", sheet[:sheet.index("}")])

    def test_no_line_above_the_phone_prompt_box(self):
        app = (bridge.ROOT / "web" / "css" / "app.css").read_text(encoding="utf-8")
        rule = app[app.index("/* Keep the composer in the chat grid and pad controls above the safe area."):]
        rule = rule[:rule.index("}")]
        self.assertNotIn("border-top", rule.split("*/", 1)[1])


class PhoneScripts(unittest.TestCase):
    def setUp(self):
        self.src = frontend_source()

    def test_only_this_chats_approval_takes_the_box(self):
        tree = (bridge.ROOT / "web" / "ui" / "ui-file-tree.js").read_text(encoding="utf-8")
        self.assertIn('setClass(wrap, "asking", asking);', tree)
        self.assertIn('setClass(document.body, "m-asking", asking);', tree)
        self.assertIn('wrap.classList.add("settle");', tree)
        self.assertIn("request.chat_id === state.chatId", tree)
        # opening another chat re-checks it
        self.assertIn("window.Acc.syncComposerInbox = sync;", tree)
        self.assertGreaterEqual(self.src.count("window.Acc?.syncComposerInbox?.();"), 2)

    def test_status_line_under_the_title(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="m-chat-status"', index)
        self.assertIn('id="m-chat-status-text"', index)
        self.assertIn("function renderPhoneStatus(isStreaming)", self.src)
        self.assertIn('"working" : "ready"', self.src)

    def test_layout_switch_moves_chip_and_model_both_ways(self):
        helpers = (bridge.ROOT / "web" / "ui" / "ui-render-helpers.js").read_text(encoding="utf-8")
        self.assertIn("if (mobile && projectChip.parentNode !== phoneStatus) phoneStatus.prepend(projectChip);", helpers)
        self.assertIn("else if (!mobile && projectChip.parentNode !== projectStrip) projectStrip.prepend(projectChip);", helpers)
        self.assertIn("if (mobile && modelGroup.previousElementSibling !== addBtn) addBtn.after(modelGroup);", helpers)
        self.assertIn("else if (!mobile && modelGroup.nextElementSibling !== actBtn) actBtn.before(modelGroup);", helpers)

    def test_now_screen_is_built_on_phones_only(self):
        self.assertIn("function welcomeNow()", self.src)
        self.assertIn('document.body.classList.toggle("m-now", isPhone());', self.src)
        self.assertIn('document.body.classList.remove("m-now");', self.src)
        self.assertIn('if (isPhone() && document.getElementById("welcome-below")) enterWelcome();', self.src)

    def test_stopped_and_failed_handoffs_are_marked(self):
        self.assertIn('(row._notificationCancelled ? " is-stopped" : row._notificationFailed ? " is-failed" : "")', self.src)

    def test_settings_pages_for_the_desk_are_marked(self):
        settings = (bridge.ROOT / "web" / "ui" / "ui-settings.js").read_text(encoding="utf-8")
        for page in ("tools", "storage", "model", "performance", "generation", "developer", "security", "red-team", "github", "email", "remote"):
            self.assertIn(f'{{ id: "{page}", desk: true,', settings, page)
        for page in ("general", "profile", "appearance", "usage", "memory", "approvals", "skills"):
            self.assertIn(f'{{ id: "{page}", label:', settings, page)
        self.assertIn('const SETTINGS_DESK_SECTIONS = ["keyboard-shortcuts", "preview", "machine-context"];', settings)
        self.assertIn("if (fallback) page = pages.find(p => !p.desk);", settings)
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('<div class="form-row desk-only">\n      <button class="btn sm" id="btn-run-setup-wizard"', index)
        self.assertIn('<div class="form-row inline desk-only">\n      <label>Notch overlay', index)

    def test_no_pc_folder_window_away_from_the_pc(self):
        chat = (bridge.ROOT / "web" / "ui" / "ui-chat.js").read_text(encoding="utf-8")
        self.assertIn('const atThePc = !document.body.classList.contains("remote-client");', chat)
        self.assertIn("if (atThePc) parts.push('<button type=\"button\" class=\"mm-row\" id=\"project-open-folder\"", chat)
        app = (bridge.ROOT / "web" / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn("body.remote-client :is(#project-open-folder, #ws-browse-btn, #btn-browse-models-dir) {", app)
        handler = (bridge.ROOT / "accuretta" / "server" / "http_handler.py").read_text(encoding="utf-8")
        route = handler[handler.index('if p == "/api/browse-folder":'):]
        self.assertLess(route.index("if not self._from_this_pc():"), route.index("filedialog"))

    def test_sessions_sheet_header_and_previews(self):
        sidebar = (bridge.ROOT / "web" / "ui" / "ui-sidebar.js").read_text(encoding="utf-8")
        self.assertIn('phoneHead.className = "m-sb-head";', sidebar)
        self.assertIn('$("#m-sb-close").addEventListener("click", () => $("#btn-toggle-sidebar")?.click());', sidebar)
        self.assertIn('$("#m-sb-new").addEventListener("click", () => $("#btn-new-chat")?.click());', sidebar)
        self.assertIn('<small class="sb-link-sub">Look, approvals, memory</small>', sidebar)
        self.assertIn('${chatPreview(c) ? `<span class="wb-row-preview">${esc(chatPreview(c))}</span>` : ""}', self.src)
        # an opened chat holds messages, not the summary's preview: read the same way
        self.assertIn('if (m?.role !== "assistant" || m.tool_calls || m._internal || typeof m.content !== "string") continue;', self.src)

    def test_home_back_arrow_and_list(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        for needle in ('id="m-back"', 'class="brand-mark m-home-mark"', 'id="m-search"'):
            self.assertIn(needle, index)
        # back reuses an empty session instead of piling up new ones
        self.assertIn("if (empty) await selectChat(empty); else await newChat();", self.src)
        self.assertIn('document.getElementById("m-back")?.addEventListener("click", phoneGoHome);', self.src)
        self.assertIn("if (phone) { below.innerHTML = welcomeNowHtml() + welcomeListHtml(); return; }", self.src)
        self.assertIn(".filter(id => chats[id] && id !== state.chatId && !isEmptyChat(chats[id]))", self.src)
        # the width listener's list is kept, or it can be collected with its listener
        self.assertIn('const phoneQuery = window.matchMedia("(max-width: 600px)");', self.src)
        # every model in one sheet on phones
        self.assertIn(": phone ? groups : groups.filter(g => g.family === mp.family);", self.src)
        # times beside the icons
        self.assertIn("if (m.t) row.dataset.t = String(m.t);", self.src)
        self.assertIn('<span class="bubble-when">${esc(wbClock(Number(lastAssistant.dataset.t) || Math.floor(Date.now() / 1000)))}</span>', self.src)

    def test_settings_drawer_does_not_slide_in_on_load(self):
        index = (bridge.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('<aside class="drawer settings-window" id="settings-drawer"', index)

    def test_collapsible_now_groups_and_new_chat_placeholder(self):
        palette = (bridge.ROOT / "web" / "ui" / "ui-command-palette.js").read_text(encoding="utf-8")
        self.assertIn('const PHONE_NOW_OPEN_KEY = "accuretta:phoneNowOpen";', palette)
        self.assertIn('data-toggle-group="cat:projects"', palette)
        self.assertIn('data-toggle-group="${esc(key)}"', palette)
        self.assertIn('<div class="wv-label">Earlier</div>', palette)
        self.assertIn('inp.placeholder = phone ? "Start a new chat…" : "ask, build, or instruct…";', palette)
        self.assertIn("window.AccDots?.field.show();", palette)
        dot_matrix = (bridge.ROOT / "web" / "js" / "dot-matrix.js").read_text(encoding="utf-8")
        self.assertIn("const isPhone = W <= 600;", dot_matrix)
        self.assertIn("const gap = isPhone ? 14 : GAP;", dot_matrix)
        send_stream = (bridge.ROOT / "web" / "ui" / "ui-send-stream.js").read_text(encoding="utf-8")
        self.assertIn('comp.classList.add("is-launching");', send_stream)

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
