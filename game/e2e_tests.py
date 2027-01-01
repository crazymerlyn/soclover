import datetime
import os
import shutil

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from playwright.sync_api import sync_playwright

from game.daily_puzzles import get_daily_puzzle
from game.models import Player, Room


class SoCloverE2ETests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        cls._prev_async_unsafe = os.environ.get("DJANGO_ALLOW_ASYNC_UNSAFE")
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        chrome_path = (
            os.environ.get("CHROME_PATH")
            or shutil.which("google-chrome")
            or shutil.which("chromium-browser")
            or shutil.which("chromium")
        )
        launch_kwargs = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-dev-shm-usage"],
        }
        if chrome_path:
            launch_kwargs["executable_path"] = chrome_path
        cls.browser = cls.playwright.chromium.launch(**launch_kwargs)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.playwright.stop()
            if cls._prev_async_unsafe is None:
                os.environ.pop("DJANGO_ALLOW_ASYNC_UNSAFE", None)
            else:
                os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = cls._prev_async_unsafe
        super().tearDownClass()

    def test_full_coop_two_player_browser_game(self):
        alice_ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        bob_ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        try:
            alice = alice_ctx.new_page()
            bob = bob_ctx.new_page()

            # Alice creates room
            alice.goto(self.live_server_url)
            alice.fill("#nameField", "Alice")
            alice.click("#createForm button[type=submit]")
            alice.wait_for_url("**/room/*/lobby/")
            room_code = alice.url.split("/room/")[1].split("/lobby/")[0]

            # Host toggles decoy count to 1 and timer to 2 min
            alice.click('[data-setting-field="decoy_count"][data-setting-val="1"]')
            alice.click('[data-setting-field="writing_timer_seconds"][data-setting-val="120"]')

            # Bob joins via invite URL
            bob.goto(f"{self.live_server_url}/?code={room_code}")
            bob.fill("#nameField", "Bob")
            bob.click("#joinForm button[type=submit]")
            bob.wait_for_url(f"**/room/{room_code}/lobby/")
            bob.wait_for_selector("text=Alice")
            bob.wait_for_selector("text=Bob")

            # Alice starts game; both navigate to /game/
            alice.click("#startBtn")
            alice.wait_for_url(f"**/room/{room_code}/game/")
            bob.wait_for_url(f"**/room/{room_code}/game/", timeout=10000)

            # Countdown timer pill visible
            alice.wait_for_selector("#timerPill:visible")

            # Draft persistence across reload + client-side plural validation
            room = Room.objects.get(code=room_code)
            alice_p = Player.objects.get(room=room, name="Alice")
            forbidden_word = next(
                (
                    w
                    for c in alice_p.clover.data["arrangement"].values()
                    for w in c["words"]
                    if not w.lower().endswith("s")
                ),
                alice_p.clover.data["arrangement"]["nw"]["words"][0],
            )

            alice.fill("#clue_n", forbidden_word + "S")
            alice.wait_for_selector(f'#warn_n:has-text("Too close to")')
            self.assertTrue(alice.is_disabled("#submitCluesBtn"))

            alice.fill("#clue_n", "skyline")
            alice.fill("#clue_e", "harvest")
            alice.fill("#clue_s", "lantern")
            alice.fill("#clue_w", "glacier9")
            alice.reload()
            alice.wait_for_selector("#clue_n")
            self.assertEqual(alice.input_value("#clue_n"), "skyline")

            # Alice submits, edits clues, and resubmits
            alice.click("#submitCluesBtn")
            alice.wait_for_selector("#editCluesBtn")
            alice.click("#editCluesBtn")
            alice.wait_for_selector("#submitCluesBtn")
            alice.fill("#clue_w", "compass9")
            alice.click("#submitCluesBtn")

            # Bob submits valid clues -> transitions to Guessing
            bob.fill("#clue_n", "meadow")
            bob.fill("#clue_e", "sparkle")
            bob.fill("#clue_s", "horizon")
            bob.fill("#clue_w", "breeze")
            bob.click("#submitCluesBtn")

            alice.wait_for_selector("text=It's your clover!", timeout=10000)
            bob.wait_for_selector("#cardPool", timeout=10000)
            self.assertTrue(bob.evaluate("Boolean(window.SoCloverUI)"))

            # Bob places cards on Alice's clover (nw exact, others wrong) -> Attempt 1 partial lock
            truth_a = alice_p.clover.data["arrangement"]
            nw_idx = truth_a["nw"]["card_idx"]
            nw_rot = truth_a["nw"]["rotation"]

            bob.click(f'[data-pool-idx="{nw_idx}"]')
            bob.click('[data-drop-slot="nw"]')
            # Test soft pin + Clear Unlocked preserves nw
            bob.click('[data-pin="nw"]')
            bob.wait_for_selector('[data-slot="nw"] .clover-card.is-pinned')
            ne_idx = truth_a["ne"]["card_idx"]
            bob.click(f'[data-pool-idx="{ne_idx}"]')
            bob.click('[data-drop-slot="ne"]')
            bob.click("#clearBoardBtn")
            bob.wait_for_selector('[data-slot="nw"] .clover-card.is-pinned')
            bob.wait_for_selector('[data-drop-slot="ne"]')
            # Unpin nw and rotate nw to exact rotation
            bob.click('[data-pin="nw"]')
            for _ in range(nw_rot):
                bob.click('[data-rot="nw"][data-delta="1"]')

            # Place remaining 3 wrong slots/cards
            sw_idx = truth_a["sw"]["card_idx"]
            se_idx = truth_a["se"]["card_idx"]
            bob.click(f'[data-pool-idx="{ne_idx}"]')
            bob.click('[data-drop-slot="se"]')
            bob.click(f'[data-pool-idx="{sw_idx}"]')
            bob.click('[data-drop-slot="ne"]')
            bob.click(f'[data-pool-idx="{se_idx}"]')
            bob.click('[data-drop-slot="sw"]')

            # Verify live sync & activity feed on Alice's spectator screen
            alice.wait_for_selector("#activityBox .activity-item", timeout=10000)

            # Submit Attempt 1 -> nw locks, wrong cards clear for Attempt 2
            bob.click("#submitGuessBtn")
            bob.wait_for_selector("text=Attempt 2 of 2", timeout=10000)
            bob.wait_for_selector('[data-slot="nw"] .lock-pill')

            # Attempt 2: place ne, sw, se correctly (also exercise tap-to-swap)
            bob.click(f'[data-pool-idx="{ne_idx}"]')
            bob.click('[data-drop-slot="sw"]')
            bob.click(f'[data-pool-idx="{sw_idx}"]')
            bob.click('[data-drop-slot="ne"]')
            # Tap sw card then ne card to swap them into correct slots!
            bob.click('[data-card-slot="sw"]')
            bob.click('[data-card-slot="ne"]')
            bob.click(f'[data-pool-idx="{se_idx}"]')
            bob.click('[data-drop-slot="se"]')

            for pos in ("ne", "sw", "se"):
                for _ in range(truth_a[pos]["rotation"]):
                    bob.click(f'[data-rot="{pos}"][data-delta="1"]')

            bob.click("#submitGuessBtn")
            alice.wait_for_selector("#nextCloverBtn", timeout=10000)
            alice.click("#nextCloverBtn")

            # Turn 1: Bob is spectator, Alice solves Bob's clover on 1st try -> confetti + 6/6
            bob.wait_for_selector("text=It's your clover!", timeout=10000)
            alice.wait_for_selector("#cardPool", timeout=10000)
            bob_p = Player.objects.get(room=room, name="Bob")
            truth_b = bob_p.clover.data["arrangement"]
            for pos in ("nw", "ne", "sw", "se"):
                idx = truth_b[pos]["card_idx"]
                alice.click(f'[data-pool-idx="{idx}"]')
                alice.click(f'[data-drop-slot="{pos}"]')
                for _ in range(truth_b[pos]["rotation"]):
                    alice.click(f'[data-rot="{pos}"][data-delta="1"]')

            alice.click("#submitGuessBtn")
            alice.wait_for_selector("text=6 / 6 — Perfect 1st Try!", timeout=10000)
            # Test table reaction popup in scoring
            bob.click('[data-react="🍀"]')
            alice.wait_for_selector(".reaction-float", timeout=10000)
            alice.click("#nextCloverBtn")

            # Finished screen: Copy Results & Play Again returns both to Lobby
            alice.wait_for_selector("#copyResultsBtn", timeout=10000)
            alice.wait_for_selector("#playAgainBtn")
            alice.click("#playAgainBtn")
            alice.wait_for_url(f"**/room/{room_code}/lobby/", timeout=10000)
            bob.wait_for_url(f"**/room/{room_code}/lobby/", timeout=10000)
        finally:
            alice_ctx.close()
            bob_ctx.close()

    def test_competitive_mode_two_players_browser(self):
        alice_ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        bob_ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        try:
            alice = alice_ctx.new_page()
            bob = bob_ctx.new_page()
            browser_errors = []
            for name, pg in (("alice", alice), ("bob", bob)):
                pg.on("pageerror", lambda err, n=name: browser_errors.append(f"{n} pageerror: {err}"))

                def _on_dialog(dialog, n=name):
                    browser_errors.append(f"{n} dialog({dialog.type}): {dialog.message}")
                    dialog.dismiss()

                pg.on("dialog", _on_dialog)

            alice.goto(self.live_server_url)
            alice.fill("#nameField", "Alice")
            alice.click("#createForm button[type=submit]")
            alice.wait_for_url("**/room/*/lobby/")
            room_code = alice.url.split("/room/")[1].split("/lobby/")[0]

            alice.click('[data-setting-field="game_mode"][data-setting-val="competitive"]')
            alice.wait_for_selector(
                '[data-setting-field="game_mode"][data-setting-val="competitive"].active',
                timeout=10000,
            )

            bob.goto(f"{self.live_server_url}/?code={room_code}")
            bob.fill("#nameField", "Bob")
            bob.click("#joinForm button[type=submit]")
            bob.wait_for_url(f"**/room/{room_code}/lobby/")

            alice.click("#startBtn")
            alice.wait_for_url(f"**/room/{room_code}/game/")
            bob.wait_for_url(f"**/room/{room_code}/game/", timeout=10000)

            for i, (page, clues) in enumerate(
                (
                    (alice, ("qxalpha", "qxbeta", "qxgamma", "qxdelta")),
                    (bob, ("qxocean", "qxforest", "qxplanet", "qxmusic")),
                )
            ):
                page.fill("#clue_n", clues[0])
                page.fill("#clue_e", clues[1])
                page.fill("#clue_s", clues[2])
                page.fill("#clue_w", clues[3])
                page.click("#submitCluesBtn")
                if i == 0:
                    page.wait_for_selector("#editCluesBtn", timeout=10000)

            room = Room.objects.get(code=room_code)
            alice_p = Player.objects.get(room=room, name="Alice")
            truth_a = alice_p.clover.data["arrangement"]

            bob.wait_for_selector("#cardPool", timeout=10000)
            self.assertEqual(browser_errors, [])
            for pos in ("nw", "ne", "sw", "se"):
                idx = truth_a[pos]["card_idx"]
                bob.click(f'[data-pool-idx="{idx}"]')
                bob.click(f'[data-drop-slot="{pos}"]')
                for _ in range(truth_a[pos]["rotation"]):
                    bob.click(f'[data-rot="{pos}"][data-delta="1"]')
            bob.click("#submitGuessBtn")

            alice.wait_for_selector("#nextCloverBtn", timeout=10000)
            alice.click("#nextCloverBtn")

            bob_p = Player.objects.get(room=room, name="Bob")
            truth_b = bob_p.clover.data["arrangement"]
            alice.wait_for_selector("#cardPool", timeout=10000)
            for pos in ("nw", "ne", "sw", "se"):
                idx = truth_b[pos]["card_idx"]
                alice.click(f'[data-pool-idx="{idx}"]')
                alice.click(f'[data-drop-slot="{pos}"]')
                for _ in range(truth_b[pos]["rotation"]):
                    alice.click(f'[data-rot="{pos}"][data-delta="1"]')
            alice.click("#submitGuessBtn")

            alice.wait_for_selector("#nextCloverBtn", timeout=10000)
            alice.click("#nextCloverBtn")
            alice.wait_for_selector("text=Final Leaderboard", timeout=10000)
        finally:
            alice_ctx.close()
            bob_ctx.close()

    def test_visitor_join_and_rejoin_link_recovery(self):
        alice_ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        bob_ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        fresh_ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        try:
            alice = alice_ctx.new_page()
            alice.goto(self.live_server_url)
            alice.fill("#nameField", "Alice")
            alice.click("#createForm button[type=submit]")
            alice.wait_for_url("**/room/*/lobby/")
            room_code = alice.url.split("/room/")[1].split("/lobby/")[0]
            alice.click("#startBtn")
            alice.wait_for_url(f"**/room/{room_code}/game/")

            # Late joiner enters as visitor
            bob = bob_ctx.new_page()
            bob.goto(f"{self.live_server_url}/?code={room_code}")
            bob.fill("#nameField", "LateBob")
            bob.click("#joinForm button[type=submit]")
            bob.wait_for_url(f"**/room/{room_code}/game/")
            bob.wait_for_selector("text=Joined as Visitor", timeout=10000)

            room = Room.objects.get(code=room_code)
            late_bob = Player.objects.get(room=room, name="LateBob")
            fresh_page = fresh_ctx.new_page()
            fresh_page.goto(
                f"{self.live_server_url}/room/{room_code}/rejoin/{late_bob.rejoin_token}/"
            )
            fresh_page.wait_for_url(f"**/room/{room_code}/game/", timeout=10000)
            fresh_page.wait_for_selector("text=Joined as Visitor", timeout=10000)
        finally:
            alice_ctx.close()
            bob_ctx.close()
            fresh_ctx.close()

    def test_daily_challenge_dark_mode_spotlight_pool_rotate_and_undo(self):
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        try:
            page = ctx.new_page()
            page.goto(f"{self.live_server_url}/daily/")
            page.wait_for_selector("#cardPool .pool-card", timeout=10000)
            self.assertTrue(page.evaluate("Boolean(window.SoCloverUI)"))

            # Toggle dark mode
            page.click("#themeToggleBtn")
            self.assertEqual(
                page.evaluate("document.documentElement.dataset.theme"), "dark"
            )

            # Spotlight North clue
            page.click('[data-focus-leaf="n"]')
            self.assertEqual(
                page.get_attribute("#cloverBoard", "data-focus-edge"), "n"
            )

            # Pre-rotate first card in pool, place at NW, then Undo
            first_card = page.locator("#cardPool .pool-card").first
            idx = first_card.get_attribute("data-pool-idx")
            page.click(f'[data-pool-rot="{idx}"]')
            page.click(f'[data-pool-idx="{idx}"]')
            page.click('[data-drop-slot="nw"]')
            page.wait_for_selector('[data-card-slot="nw"]')
            page.click("#undoBtn")
            page.wait_for_selector('[data-drop-slot="nw"]')

            # Archive selector switches cleanly to yesterday
            opt_val = page.locator("#dailyArchiveSelect option").nth(1).get_attribute("value")
            page.select_option("#dailyArchiveSelect", opt_val)
            page.wait_for_selector(".archive-badge", timeout=10000)

            # Switch back to today, wait for archive badge to clear, solve on 1st try, and verify Global Daily Distribution card
            today_val = page.locator("#dailyArchiveSelect option").nth(0).get_attribute("value")
            page.select_option("#dailyArchiveSelect", today_val)
            page.wait_for_selector(".archive-badge", state="detached", timeout=10000)
            page.wait_for_selector("#cardPool .pool-card", timeout=10000)
            daily_truth = get_daily_puzzle(datetime.date.fromisoformat(today_val))["arrangement"]
            for pos in ("nw", "ne", "sw", "se"):
                card_idx = daily_truth[pos]["card_idx"]
                page.click(f'[data-pool-idx="{card_idx}"]')
                page.click(f'[data-drop-slot="{pos}"]')
                for _ in range(daily_truth[pos]["rotation"]):
                    page.click(f'[data-rot="{pos}"][data-delta="1"]')
            page.click("#submitDailyBtn")
            page.wait_for_selector("text=6 / 6 — Perfect 1st Try!", timeout=10000)
            page.wait_for_selector(".dist-card", timeout=10000)
        finally:
            ctx.close()

    def test_mobile_viewport_layout_no_horizontal_overflow(self):
        ctx = self.browser.new_context(
            viewport={"width": 390, "height": 844},
            has_touch=True,
            is_mobile=True,
        )
        try:
            page = ctx.new_page()
            page.goto(self.live_server_url)
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), 390
            )
            page.fill("#nameField", "MobilePlayer")
            page.click("#createForm button[type=submit]")
            page.wait_for_url("**/room/*/lobby/")
            room_code = page.url.split("/room/")[1].split("/lobby/")[0]
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), 390
            )

            page.click("#startBtn")
            page.wait_for_url(f"**/room/{room_code}/game/")
            page.wait_for_selector(".clover-card .cw")
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), 390
            )
            font_px = page.evaluate(
                "parseFloat(getComputedStyle(document.querySelector('.clover-card .cw')).fontSize)"
            )
            self.assertGreaterEqual(font_px, 10.0)
        finally:
            ctx.close()
