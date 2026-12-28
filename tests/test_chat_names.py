"""What a chat is called: the person's own words, shortened, never a pile of keywords."""
import unittest

import bridge
from accuretta.agent.chat_index import _is_small_talk, _name_for_next_message, _title_from_prompt


class ChatNames(unittest.TestCase):
    def test_names_read_like_something_a_person_wrote(self):
        for said, name in {
            "I am getting spam mail on my Apple ID relay mail. I thought this was brought in to stop exactly that?":
                "Getting spam mail on my Apple ID relay mail",
            "Build a small report for a bike rental shop. Work in a new folder called ride-test.":
                "Small report for a bike rental shop",
            "Can you make it so the player controls arent visible in full screen? Quite annoying seeing them.":
                "Player controls arent visible in full screen",
            "Hey man, can you please find the Proled folder?": "Find the Proled folder",
            "Build a photorealistic 3D diorama in one HTML file: a tropical beach cut out as a square block, like a render":
                "Photorealistic 3D diorama in one HTML file",
            "Ok, here i'd like to build a website, with a html front end (scandinavian, minimalistic look)":
                "Website, with a html front end",
            "Can you find anything in this project that would cause the display saver mode to exit and not display full black?":
                "Find anything in this project that would cause the display saver",
            "find the proled folder on the desktop and summarize what the app is, seems too heavy weight for the task no?":
                "Find the proled folder on the desktop",
            "Anything new on this chimera build we have (the folders are on the desktop.": "Anything new on this chimera build we have",
            "What is the difference between a mutex and a semaphore?": "What is the difference between a mutex and a semaphore?",
            "Kannst du Deutsch?": "Kannst du Deutsch?",
            "This is broken": "This is broken",
            "There is a bug in the login": "There is a bug in the login",
            "Right click menu is empty": "Right click menu is empty",
            "I want a landing page": "Landing page",
            "help me with css grid": "Css grid",
            "Fix the typos, e.g. in the header": "Fix the typos, e.g. in the header",
        }.items():
            with self.subTest(said=said):
                self.assertEqual(_title_from_prompt(said), name)

    def test_the_apps_own_assessments_are_named_after_the_target(self):
        rest = ". I have confirmed I am authorized to test this target and I accept responsibility."
        self.assertEqual(_title_from_prompt("Authorized penetration test on pentest-ground.com:5013" + rest),
                         "Penetration test on pentest-ground.com:5013")
        self.assertEqual(_title_from_prompt("Authorized bug bounty hunt on www.example.de. I am taking part."),
                         "Bug bounty hunt on www.example.de")

    def test_links_paths_code_and_attachments_do_not_fill_the_name(self):
        for said, name in {
            "look at https://github.com/some/project?tab=readme and explain it": "Look at github.com/some/project and explain it",
            "https://example.com/" + "a/very/long/path/" * 6: "example.com",
            'the docs are in "C:\\Users\\someone\\Desktop\\My Docs" , read them': "Docs are in My Docs, read them",
            "why does this fail?\n```python\nprint(1)\n```": "Why does this fail?",
            "```\ncode only\n```\nfix this please": "Fix this please",
            "# Task\n\n1. **Read** the `notes`": "Read the notes",
            "why is <img src=x onerror=alert(1)> shown on <b>my page</b>": "Why is shown on my page",
            "show rows where a < b and c > d": "Show rows where a < b and c > d",
            "Summarize this\n\n[Files uploaded from the active browser client into the inference PC workspace]\n- a.pdf: C:\\x\\a.pdf": "Summarize this",
        }.items():
            with self.subTest(said=said):
                self.assertEqual(_title_from_prompt(said), name)

    def test_brand_names_keep_their_letters(self):
        self.assertEqual(_title_from_prompt("iPhone layout is broken"), "iPhone layout is broken")
        self.assertEqual(_title_from_prompt("three.js scene with rain"), "three.js scene with rain")

    def test_a_name_is_never_empty_and_never_long(self):
        for said in ("", "   ", "```\nx\n```", "?!", "a" * 500, "word " * 400, "can you", "please", "(((", "[image 1 — x]\ny", "\n\n#", "请帮我修复登录页面" * 20):
            with self.subTest(said=said[:20]):
                name = _title_from_prompt(said)
                self.assertTrue(name.strip())
                self.assertLessEqual(len(name), 72)
                self.assertNotIn("\n", name)

    def chat(self, title, *said):
        return {"title": title, "messages": [{"role": "user", "content": s} for s in said]}

    def test_a_chat_that_began_with_a_greeting_is_named_by_what_comes_next(self):
        self.assertEqual(_name_for_next_message(self.chat("new session"), "Hey man"), "Hey man")
        self.assertEqual(_name_for_next_message(self.chat("Hey man", "Hey man"), "How's things?"), "")
        self.assertEqual(_name_for_next_message(self.chat("Hey man", "Hey man", "How's things?"), "can you fix the login page"), "Fix the login page")
        self.assertEqual(_name_for_next_message(self.chat("new session", ""), "what is in the picture"), "What is in the picture")

    def test_a_name_that_says_something_or_was_given_by_hand_stays(self):
        self.assertEqual(_name_for_next_message(self.chat("Fix the login page", "fix the login page"), "now the footer"), "")
        self.assertEqual(_name_for_next_message(self.chat("My project", "Hey man"), "fix the login page"), "")
        self.assertEqual(_name_for_next_message(self.chat("My project"), "fix the login page"), "")
        self.assertEqual(_name_for_next_message(self.chat("fix login page", "fix the login page"), "now the footer"), "")

    def test_small_talk(self):
        for said in ("Yo", "What's up, man? You good?", "test 1 2 3", "", "How’s it going"):
            self.assertTrue(_is_small_talk(said), said)
        for said in ("test the login", "Hi, my wifi is down", "ok build it"):
            self.assertFalse(_is_small_talk(said), said)

    def test_it_stays_quick_on_a_huge_paste(self):
        import time
        began = time.perf_counter()
        for said in ("( " * 200000, "a, " * 200000, "hey " * 200000, "`" * 300000, "C:\\" * 100000):
            _title_from_prompt(said)
        self.assertLess(time.perf_counter() - began, 2)
        self.assertIs(bridge._title_from_prompt, _title_from_prompt)


if __name__ == "__main__":
    unittest.main()
