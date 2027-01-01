import datetime
import json
import os
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from game import ai_clues, views as game_views
from game.daily_puzzles import DAILY_EPOCH, DAILY_PUZZLES, get_daily_puzzle
from game.game_logic import (
    clue_conflicts_with_cards,
    compute_team_rank,
    evaluate_arrangement,
    get_edge_words,
    get_rotation,
    normalize_stem,
    word_at,
)
from game.models import Clover, DailyResult, Player, RateLimitBucket, Room
from game.words import WORD_CARDS, WORD_PACKS, build_custom_deck


class WordBankTests(TestCase):
    def test_word_cards_integrity_and_uniqueness(self):
        self.assertEqual(len(WORD_CARDS), 220)
        seen = set()
        for idx, card in enumerate(WORD_CARDS):
            self.assertEqual(len(card), 4, f"Card {idx} does not have 4 words")
            for word in card:
                self.assertTrue(word, f"Empty word on card {idx}")
                self.assertEqual(word, word.upper(), f"Word {word} is not uppercase")
                self.assertFalse(any(ch.isspace() for ch in word), f"Whitespace in {word}")
                self.assertNotIn(word, seen, f"Duplicate word {word} across cards")
                seen.add(word)
        self.assertEqual(len(seen), 880)


class GameLogicTests(TestCase):
    def test_word_at_all_four_rotations(self):
        card = {"words": ["NORTH", "EAST", "SOUTH", "WEST"]}

        card["rotation"] = 0
        self.assertEqual(word_at(card, "n"), "NORTH")
        self.assertEqual(word_at(card, "e"), "EAST")
        self.assertEqual(word_at(card, "s"), "SOUTH")
        self.assertEqual(word_at(card, "w"), "WEST")

        card["rotation"] = 1
        self.assertEqual(word_at(card, "n"), "WEST")
        self.assertEqual(word_at(card, "e"), "NORTH")
        self.assertEqual(word_at(card, "s"), "EAST")
        self.assertEqual(word_at(card, "w"), "SOUTH")

        card["rotation"] = 2
        self.assertEqual(word_at(card, "n"), "SOUTH")
        self.assertEqual(word_at(card, "e"), "WEST")
        self.assertEqual(word_at(card, "s"), "NORTH")
        self.assertEqual(word_at(card, "w"), "EAST")

        card["rotation"] = 3
        self.assertEqual(word_at(card, "n"), "EAST")
        self.assertEqual(word_at(card, "e"), "SOUTH")
        self.assertEqual(word_at(card, "s"), "WEST")
        self.assertEqual(word_at(card, "w"), "NORTH")

    def test_legacy_flipped_fallback(self):
        self.assertEqual(get_rotation({"flipped": False}), 0)
        self.assertEqual(get_rotation({"flipped": True}), 2)

    def test_stem_and_clue_conflict_detection(self):
        self.assertEqual(normalize_stem("PIRATES"), "PIRATE")
        self.assertEqual(normalize_stem("CHERRIES"), "CHERRY")
        self.assertEqual(normalize_stem("FOXES"), "FOX")
        arrangement = {
            "nw": {"words": ["PIRATE", "PIANO", "CACTUS", "LASER"]},
            "ne": {"words": ["ANCHOR", "WAFFLE", "COMET", "ZEBRA"]},
            "sw": {"words": ["DOLPHIN", "LANTERN", "PRETZEL", "GLACIER"]},
            "se": {"words": ["FOREST", "CANDLE", "MIRAGE", "CELLO"]},
        }
        self.assertEqual(clue_conflicts_with_cards("pirates", arrangement), "PIRATE")
        self.assertEqual(clue_conflicts_with_cards("WAFFLES", arrangement), "WAFFLE")
        self.assertEqual(clue_conflicts_with_cards("laser", arrangement), "LASER")
        self.assertIsNone(clue_conflicts_with_cards("TREASURE", arrangement))

    def test_get_edge_words_and_evaluate_arrangement(self):
        arrangement = {
            "nw": {"card_idx": 0, "words": ["N0", "E0", "S0", "W0"], "rotation": 0},
            "ne": {"card_idx": 1, "words": ["N1", "E1", "S1", "W1"], "rotation": 1},
            "sw": {"card_idx": 2, "words": ["N2", "E2", "S2", "W2"], "rotation": 2},
            "se": {"card_idx": 3, "words": ["N3", "E3", "S3", "W3"], "rotation": 3},
        }
        edges = get_edge_words(arrangement)
        self.assertEqual(edges["n"], ["N0", "W1"])
        self.assertEqual(edges["e"], ["N1", "S3"])
        self.assertEqual(edges["s"], ["N2", "W3"])
        self.assertEqual(edges["w"], ["W0", "E2"])

        candidate = {
            "nw": {"idx": 0, "rotation": 0},
            "ne": {"idx": 1, "rotation": 1},
            "sw": {"idx": 2, "rotation": 2},
            "se": {"idx": 3, "rotation": 0},
        }
        correct, wrong = evaluate_arrangement(candidate, arrangement)
        self.assertEqual(correct, ["nw", "ne", "sw"])
        self.assertEqual(wrong, ["se"])

    def test_team_ranks(self):
        self.assertEqual(compute_team_rank(12, 12)["title"], "Legendary Telepaths")
        self.assertEqual(compute_team_rank(10, 12)["title"], "Clover Masters")
        self.assertEqual(compute_team_rank(8, 12)["title"], "Sharp Minds")
        self.assertEqual(compute_team_rank(6, 12)["title"], "Growing Sprouts")
        self.assertEqual(compute_team_rank(2, 12)["title"], "Wild Weeds")
        self.assertEqual(compute_team_rank(0, 0)["percent"], 0)


class SoCloverGameplayTests(TestCase):
    def _create_room_with_players(self, names=("Host", "Guest")):
        clients = []
        room = None
        for idx, name in enumerate(names):
            c = Client()
            if idx == 0:
                resp = c.post(reverse("home"), {"action": "create", "name": name})
                self.assertEqual(resp.status_code, 302)
                room = Room.objects.order_by("-id").first()
            else:
                resp = c.post(
                    reverse("home"),
                    {"action": "join", "code": room.code, "name": name},
                )
                self.assertEqual(resp.status_code, 302)
            clients.append(c)
        return room, clients

    def test_create_join_duplicate_name_and_code_preset(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Alex", "Blake"))
        self.assertEqual(Player.objects.filter(room=room).count(), 2)

        dup_c = Client()
        resp = dup_c.post(
            reverse("home"),
            {"action": "join", "code": room.code, "name": "alex"},
        )
        self.assertContains(resp, "That name is already taken in this room")

        resp = dup_c.get(f"{reverse('home')}?code={room.code.lower()}")
        self.assertContains(resp, room.code)

        lobby_resp = guest_c.get(reverse("lobby", args=[room.code]))
        self.assertEqual(lobby_resp.status_code, 200)
        self.assertContains(lobby_resp, "d.phase !== 'lobby'")

    def test_lobby_settings_host_only_and_validation(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Host", "Guest"))

        r = guest_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"decoy_count": 2},
        )
        self.assertEqual(r.status_code, 403)

        for bad in ({"decoy_count": 5}, {"game_mode": "invalid"}, {"writing_timer_seconds": 45}):
            r = host_c.post(
                reverse("update_settings", args=[room.code]),
                content_type="application/json",
                data=bad,
            )
            self.assertEqual(r.status_code, 400)

        r = host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"decoy_count": 2, "game_mode": "competitive", "writing_timer_seconds": 180},
        )
        self.assertEqual(r.status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.decoy_count, 2)
        self.assertEqual(room.game_mode, Room.MODE_COMPETITIVE)
        self.assertEqual(room.writing_timer_seconds, 180)

    def test_host_handover_when_inactive(self):
        room, (_, guest_c) = self._create_room_with_players(("Host", "Guest"))
        host = Player.objects.get(room=room, name="Host")
        guest = Player.objects.get(room=room, name="Guest")

        host.last_active = timezone.now() - datetime.timedelta(seconds=30)
        host.save(update_fields=["last_active"])

        r = guest_c.get(reverse("get_state", args=[room.code]))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["is_host"])

        host.refresh_from_db()
        guest.refresh_from_db()
        self.assertFalse(host.is_host)
        self.assertTrue(guest.is_host)

    def test_etag_304_and_last_active_throttling(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Host", "Guest"))
        r1 = host_c.get(reverse("get_state", args=[room.code]))
        self.assertEqual(r1.status_code, 200)
        etag = r1.headers.get("ETag")
        self.assertTrue(etag)

        # Second immediate poll with If-None-Match returns 304 Not Modified
        r2 = host_c.get(
            reverse("get_state", args=[room.code]),
            HTTP_IF_NONE_MATCH=etag,
        )
        self.assertEqual(r2.status_code, 304)

        # Mutating room invalidates ETag
        host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"decoy_count": 2},
        )
        r3 = host_c.get(
            reverse("get_state", args=[room.code]),
            HTTP_IF_NONE_MATCH=etag,
        )
        self.assertEqual(r3.status_code, 200)
        self.assertNotEqual(r3.headers.get("ETag"), etag)

        # Verify last_active is throttled when < 5s since last update
        host = Player.objects.get(room=room, name="Host")
        before_ts = host.last_active
        host_c.get(reverse("get_state", args=[room.code]))
        host.refresh_from_db()
        self.assertEqual(host.last_active, before_ts)

    def test_any_player_can_start_clue_validation_timer_and_edit_clues(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Host", "Guest"))
        host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"writing_timer_seconds": 120},
        )

        r = guest_c.post(reverse("start_game", args=[room.code]))
        self.assertEqual(r.status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_WRITING)

        st = host_c.get(reverse("get_state", args=[room.code])).json()
        self.assertIsNotNone(st["writing_deadline_ts"])

        host = Player.objects.get(room=room, name="Host")
        forbidden_word = next(
            (
                w
                for c in host.clover.data["arrangement"].values()
                for w in c["words"]
                if not w.lower().endswith("s")
            ),
            host.clover.data["arrangement"]["nw"]["words"][0],
        )

        # Reject multi-word clue
        r = host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "two words", "e": "qxbeta", "s": "qxgamma", "w": "qxdelta"},
        )
        self.assertEqual(r.status_code, 400)

        # Reject exact & plural/stem variant of card word
        r = host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": forbidden_word.lower() + "s", "e": "qxbeta", "s": "qxgamma", "w": "qxdelta"},
        )
        self.assertEqual(r.status_code, 400)

        # Host submits, then edits clues while waiting for Guest
        r1 = host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "qxalpha", "e": "qxbeta", "s": "qxgamma", "w": "qxdelta"},
        )
        self.assertEqual(r1.status_code, 200)

        unsub = host_c.post(reverse("unsubmit_clues", args=[room.code]))
        self.assertEqual(unsub.status_code, 200)
        self.assertEqual(unsub.json()["clues"]["n"], "qxalpha")

        # Re-submit with updated clue
        r1b = host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "qxzebra", "e": "qxbeta", "s": "qxgamma", "w": "qxdelta"},
        )
        self.assertEqual(r1b.status_code, 200)

        r2 = guest_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"clues": {"n": "qxoak", "e": "qxriver", "s": "qxspark", "w": "qxcloud"}},
        )
        self.assertEqual(r2.status_code, 200)

        room.refresh_from_db()
        host.clover.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_GUESSING)
        self.assertEqual(len(host.clover.data["cards"]), 5)

        # unsubmit_clues rejected once guessing has started
        self.assertEqual(
            host_c.post(reverse("unsubmit_clues", args=[room.code])).status_code, 400
        )

    def test_coop_guessing_activity_log_two_attempts_and_no_repeat_rounds(self):
        room, (host_c, guest_c, third_c) = self._create_room_with_players(
            ("Alice", "Bob", "Cara")
        )
        host_c.post(reverse("start_game", args=[room.code]))
        round1_used = set(room.used_card_indices)
        room.refresh_from_db()
        round1_used = set(room.used_card_indices)
        self.assertEqual(len(round1_used), 12)

        for c, clues in (
            (host_c, {"n": "c1", "e": "c2", "s": "c3", "w": "c4"}),
            (guest_c, {"n": "d1", "e": "d2", "s": "d3", "w": "d4"}),
            (third_c, {"n": "e1", "e": "e2", "s": "e3", "w": "e4"}),
        ):
            self.assertEqual(
                c.post(
                    reverse("submit_clues", args=[room.code]),
                    content_type="application/json",
                    data=clues,
                ).status_code,
                200,
            )

        alice_state = host_c.get(reverse("get_state", args=[room.code])).json()
        bob_state = guest_c.get(reverse("get_state", args=[room.code])).json()
        self.assertTrue(alice_state["guessing"]["is_spectator"])
        self.assertIn("owner_solution", alice_state["guessing"])
        self.assertNotIn("owner_solution", bob_state["guessing"])

        alice = Player.objects.get(room=room, name="Alice")
        truth = alice.clover.data["arrangement"]

        # Spectator cannot edit
        self.assertEqual(
            host_c.post(
                reverse("update_board", args=[room.code]),
                content_type="application/json",
                data={"action": "place", "pos": "nw", "idx": truth["nw"]["card_idx"], "rotation": 0, "clover_index": 0},
            ).status_code,
            403,
        )

        # Bob places 4 cards (nw exact, ne wrong rotation, sw/se swapped) + rotates ne
        for pos, idx, rot in (
            ("nw", truth["nw"]["card_idx"], truth["nw"]["rotation"]),
            ("ne", truth["ne"]["card_idx"], (truth["ne"]["rotation"] + 1) % 4),
            ("sw", truth["se"]["card_idx"], truth["se"]["rotation"]),
            ("se", truth["sw"]["card_idx"], truth["sw"]["rotation"]),
        ):
            self.assertEqual(
                guest_c.post(
                    reverse("update_board", args=[room.code]),
                    content_type="application/json",
                    data={"action": "place", "pos": pos, "idx": idx, "rotation": rot, "clover_index": 0},
                ).status_code,
                200,
            )

        rot_res = third_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={"action": "rotate", "pos": "ne", "delta": 1, "clover_index": 0},
        )
        self.assertEqual(rot_res.status_code, 200)
        self.assertGreaterEqual(len(rot_res.json()["activity_log"]), 5)

        # Attempt 1 -> locks nw, clears ne/sw/se
        att1 = third_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 0},
        )
        self.assertEqual(att1.status_code, 200)
        self.assertFalse(att1.json()["resolved"])
        self.assertEqual(att1.json()["correct_positions"], ["nw"])
        self.assertLessEqual(len(att1.json()["activity_log"]), 8)

        # Attempt 2 -> solves remaining -> 4 points
        for pos in ("ne", "sw", "se"):
            guest_c.post(
                reverse("update_board", args=[room.code]),
                content_type="application/json",
                data={
                    "action": "place",
                    "pos": pos,
                    "idx": truth[pos]["card_idx"],
                    "rotation": truth[pos]["rotation"],
                    "clover_index": 0,
                },
            )
        att2 = guest_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 0},
        )
        self.assertEqual(att2.status_code, 200)
        self.assertEqual(att2.json()["score"], 4)

        # Solve Bob and Cara on 1st try -> 6 each
        host_c.post(reverse("next_clover", args=[room.code]))
        bob = Player.objects.get(room=room, name="Bob")
        bob_truth = bob.clover.data["arrangement"]
        host_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={
                "clover_index": 1,
                "arrangement": {
                    p: {"idx": bob_truth[p]["card_idx"], "rotation": bob_truth[p]["rotation"]}
                    for p in ("nw", "ne", "sw", "se")
                },
            },
        )
        host_c.post(reverse("next_clover", args=[room.code]))
        cara = Player.objects.get(room=room, name="Cara")
        cara_truth = cara.clover.data["arrangement"]
        guest_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={
                "clover_index": 2,
                "arrangement": {
                    p: {"idx": cara_truth[p]["card_idx"], "rotation": cara_truth[p]["rotation"]}
                    for p in ("nw", "ne", "sw", "se")
                },
            },
        )
        host_c.post(reverse("next_clover", args=[room.code]))

        final_state = host_c.get(reverse("get_state", args=[room.code])).json()
        self.assertEqual(final_state["phase"], "finished")
        self.assertEqual(final_state["finished"]["team_score"], 16)

        # Play Again -> Round 2 deals completely fresh cards (disjoint from Round 1)
        self.assertEqual(host_c.post(reverse("play_again", args=[room.code])).status_code, 200)
        self.assertEqual(host_c.post(reverse("start_game", args=[room.code])).status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.round_number, 2)
        self.assertEqual(len(room.used_card_indices), 24)
        alice_r2_clover = Clover.objects.get(player=alice)
        round2_alice_cards = {alice_r2_clover.data["arrangement"][p]["card_idx"] for p in ("nw", "ne", "sw", "se")}
        self.assertTrue(round2_alice_cards.isdisjoint(round1_used))

    def test_competitive_mode_full_round(self):
        room, (host_c, guest_c, third_c) = self._create_room_with_players(
            ("Alice", "Bob", "Cara")
        )
        host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"game_mode": "competitive", "decoy_count": 1},
        )
        host_c.post(reverse("start_game", args=[room.code]))

        for c, clues in (
            (host_c, {"n": "c1", "e": "c2", "s": "c3", "w": "c4"}),
            (guest_c, {"n": "d1", "e": "d2", "s": "d3", "w": "d4"}),
            (third_c, {"n": "e1", "e": "e2", "s": "e3", "w": "e4"}),
        ):
            c.post(reverse("submit_clues", args=[room.code]), content_type="application/json", data=clues)

        # Shared board update_board is disabled in competitive mode
        self.assertEqual(
            guest_c.post(
                reverse("update_board", args=[room.code]),
                content_type="application/json",
                data={"action": "clear", "clover_index": 0},
            ).status_code,
            400,
        )

        # Solve all 3 clovers independently
        for idx, (owner_name, guessers) in enumerate(
            [("Alice", [guest_c, third_c]), ("Bob", [host_c, third_c]), ("Cara", [host_c, guest_c])]
        ):
            owner = Player.objects.get(room=room, name=owner_name)
            truth = owner.clover.data["arrangement"]
            exact = {
                p: {"idx": truth[p]["card_idx"], "rotation": truth[p]["rotation"]}
                for p in ("nw", "ne", "sw", "se")
            }
            wrong_one = dict(exact)
            wrong_one["se"] = {
                "idx": truth["se"]["card_idx"],
                "rotation": (truth["se"]["rotation"] + 1) % 4,
            }

            r_a = guessers[0].post(
                reverse("submit_guess", args=[room.code]),
                content_type="application/json",
                data={"clover_index": idx, "arrangement": exact},
            )
            self.assertEqual(r_a.status_code, 200)
            self.assertEqual(r_a.json()["score"], 4)

            # Duplicate submission rejected
            self.assertEqual(
                guessers[0].post(
                    reverse("submit_guess", args=[room.code]),
                    content_type="application/json",
                    data={"clover_index": idx, "arrangement": exact},
                ).status_code,
                400,
            )

            r_b = guessers[1].post(
                reverse("submit_guess", args=[room.code]),
                content_type="application/json",
                data={"clover_index": idx, "arrangement": wrong_one},
            )
            self.assertEqual(r_b.status_code, 200)
            self.assertEqual(r_b.json()["score"], 3)

            room.refresh_from_db()
            self.assertEqual(room.status, Room.STATUS_SCORING)
            host_c.post(reverse("next_clover", args=[room.code]))

        fin = host_c.get(reverse("get_state", args=[room.code])).json()
        self.assertEqual(fin["phase"], "finished")
        self.assertIn("leaderboard", fin["finished"])
        scores = {p["name"]: p["score"] for p in fin["finished"]["leaderboard"]}
        self.assertEqual(scores["Alice"], 8)
        self.assertEqual(scores["Bob"], 7)
        self.assertEqual(scores["Cara"], 6)

    def test_rejoin_player_and_token_visibility(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Host", "Guest"))
        host_state = host_c.get(reverse("get_state", args=[room.code])).json()
        guest_state = guest_c.get(reverse("get_state", args=[room.code])).json()

        # Host sees everyone's rejoin_token; Guest does not see Host's token
        host_players = {p["name"]: p for p in host_state["players"]}
        guest_players = {p["name"]: p for p in guest_state["players"]}
        self.assertIn("rejoin_token", host_players["Guest"])
        self.assertNotIn("rejoin_token", guest_players["Host"])

        guest_token = guest_state["my_rejoin_token"]
        fresh_browser = Client()
        # Before rejoin, fresh browser is denied
        self.assertEqual(fresh_browser.get(reverse("get_state", args=[room.code])).status_code, 403)

        # Rejoin link restores Guest's session
        rj = fresh_browser.get(reverse("rejoin_player", args=[room.code, guest_token]))
        self.assertEqual(rj.status_code, 302)
        st = fresh_browser.get(reverse("get_state", args=[room.code])).json()
        self.assertEqual(st["my_player_id"], guest_state["my_player_id"])

        # Invalid token redirects safely to home
        bad = Client().get(reverse("rejoin_player", args=[room.code, "invalid-token"]))
        self.assertEqual(bad.status_code, 302)

    def test_cleanup_cron_auth_and_deletion(self):
        old_room = Room.objects.create(code="OLD111")
        Room.objects.filter(id=old_room.id).update(
            created_at=timezone.now() - datetime.timedelta(hours=48)
        )
        fresh_room = Room.objects.create(code="NEW222")

        with patch.dict(os.environ, {"CRON_SECRET": "super-secret-cron-token"}):
            # Missing or wrong auth -> 401
            self.assertEqual(self.client.get(reverse("cleanup_cron")).status_code, 401)
            self.assertEqual(
                self.client.get(
                    reverse("cleanup_cron"), HTTP_AUTHORIZATION="Bearer wrong"
                ).status_code,
                401,
            )

            # Authorized -> deletes only old_room
            res = self.client.get(
                reverse("cleanup_cron"),
                HTTP_AUTHORIZATION="Bearer super-secret-cron-token",
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["deleted_rooms"], 1)
            self.assertFalse(Room.objects.filter(id=old_room.id).exists())
            self.assertTrue(Room.objects.filter(id=fresh_room.id).exists())

    def test_solo_and_visitor_lifecycle(self):
        room, (solo_c,) = self._create_room_with_players(("Solo",))
        solo_c.post(reverse("start_game", args=[room.code]))
        solo_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "one", "e": "two", "s": "three", "w": "four"},
        )
        solo = Player.objects.get(room=room, name="Solo")
        truth = solo.clover.data["arrangement"]
        res = solo_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={
                "clover_index": 0,
                "arrangement": {
                    p: {"idx": truth[p]["card_idx"], "rotation": truth[p]["rotation"]}
                    for p in ("nw", "ne", "sw", "se")
                },
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["score"], 6)
        solo_c.post(reverse("next_clover", args=[room.code]))
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_FINISHED)

    def test_word_packs_custom_deck_and_daily_puzzles_integrity(self):
        for name, deck in WORD_PACKS.items():
            seen = {w for c in deck for w in c}
            self.assertEqual(len(seen), len(deck) * 4, f"Duplicates in {name}")

        self.assertEqual(len(build_custom_deck("a b c")), 0)
        custom = build_custom_deck("one, two; three\nfour five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen")
        self.assertEqual(len(custom), 4)

        self.assertEqual(len(DAILY_PUZZLES), 365)
        seen_ids = set()
        seen_titles = set()
        for expected_id, p in enumerate(DAILY_PUZZLES, start=1):
            self.assertEqual(p["id"], expected_id)
            seen_ids.add(p["id"])
            title_low = p["title"].strip().lower()
            self.assertTrue(title_low)
            self.assertNotIn(title_low, seen_titles, f"Duplicate title {p['title']}")
            seen_titles.add(title_low)

            words = [w for pos in ("nw", "ne", "sw", "se") for w in p["cards"][pos]["words"]] + p["decoy"]
            self.assertEqual(len(words), 20)
            self.assertEqual(len(set(words)), 20)
            for w in words:
                self.assertRegex(w, r"^[A-Z]+$")

            clues = [p["clues"][e] for e in ("n", "e", "s", "w")]
            self.assertEqual(len(set(clues)), 4)
            for clue in clues:
                self.assertRegex(clue, r"^[A-Z]+$")
                self.assertIsNone(clue_conflicts_with_cards(clue, p["cards"]))
                if expected_id > 45:
                    for w in words:
                        if len(clue) >= 4 and len(w) >= 4:
                            self.assertNotIn(clue, w)
                            self.assertNotIn(w, clue)

        year_ids = {
            get_daily_puzzle(DAILY_EPOCH + datetime.timedelta(days=d))["puzzle"]["id"]
            for d in range(365)
        }
        self.assertEqual(year_ids, seen_ids)

    def test_lobby_qr_word_pack_and_ai_bot_clover_round(self):
        room, (host_c,) = self._create_room_with_players(("SoloHost",))
        lobby_html = host_c.get(reverse("lobby", args=[room.code])).content.decode("utf-8")
        self.assertIn("<svg", lobby_html)

        # Reject custom pack with < 16 words
        bad = host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"word_pack": "custom", "custom_words": ["ONE", "TWO"]},
        )
        self.assertEqual(bad.status_code, 400)

        # Set Pop Culture pack + 1 AI CloverBot
        ok = host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"word_pack": "pop_culture", "ai_clover_count": 1},
        )
        self.assertEqual(ok.status_code, 200)

        host_c.post(reverse("start_game", args=[room.code]))
        bot = Player.objects.filter(room=room, is_bot=True).first()
        self.assertIsNotNone(bot)
        self.assertTrue(bot.clover.clues_submitted)
        self.assertFalse(bot.is_host)

        # Host submits clues -> moves to guessing (index 0: SoloHost, index 1: CloverBot)
        host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "clue1", "e": "clue2", "s": "clue3", "w": "clue4"},
        )
        host = Player.objects.get(room=room, name="SoloHost")
        t0 = host.clover.data["arrangement"]
        host_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={
                "clover_index": 0,
                "arrangement": {p: {"idx": t0[p]["card_idx"], "rotation": t0[p]["rotation"]} for p in ("nw", "ne", "sw", "se")},
            },
        )
        host_c.post(reverse("next_clover", args=[room.code]))

        # Bot turn: SoloHost is NOT spectator on bot's clover
        bot_state = host_c.get(reverse("get_state", args=[room.code])).json()
        self.assertTrue(bot_state["guessing"]["owner_is_bot"])
        self.assertFalse(bot_state["guessing"]["is_spectator"])

        t1 = bot.clover.data["arrangement"]
        host_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={
                "clover_index": 1,
                "arrangement": {p: {"idx": t1[p]["card_idx"], "rotation": t1[p]["rotation"]} for p in ("nw", "ne", "sw", "se")},
            },
        )
        host_c.post(reverse("next_clover", args=[room.code]))
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_FINISHED)
        self.assertEqual(len(room.session_history), 1)
        self.assertEqual(room.session_history[0]["perfect_clovers"], 2)

        # Play again removes bot players
        host_c.post(reverse("play_again", args=[room.code]))
        self.assertFalse(Player.objects.filter(room=room, is_bot=True).exists())

    def test_consensus_ready_undo_restore_leave_and_transfer_host(self):
        room, (alice_c, bob_c, cara_c) = self._create_room_with_players(("Alice", "Bob", "Cara"))
        alice_c.post(reverse("start_game", args=[room.code]))
        for c in (alice_c, bob_c, cara_c):
            c.post(
                reverse("submit_clues", args=[room.code]),
                content_type="application/json",
                data={"n": "sky1", "e": "oak2", "s": "gem3", "w": "dew4"},
            )

        alice = Player.objects.get(room=room, name="Alice")
        bob = Player.objects.get(room=room, name="Bob")
        truth = alice.clover.data["arrangement"]

        # Place 4 exact cards on Alice's clover
        for pos in ("nw", "ne", "sw", "se"):
            bob_c.post(
                reverse("update_board", args=[room.code]),
                content_type="application/json",
                data={
                    "action": "place",
                    "pos": pos,
                    "idx": truth[pos]["card_idx"],
                    "rotation": truth[pos]["rotation"],
                    "clover_index": 0,
                },
            )

        # Bob votes ready (1/2)
        r1 = bob_c.post(
            reverse("toggle_ready", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 0},
        )
        self.assertEqual(r1.status_code, 200)
        self.assertFalse(r1.json()["auto_submitted"])
        self.assertEqual(r1.json()["required_votes"], 2)

        # Editing the board via restore (Undo) clears ready_voters
        rest = cara_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={
                "action": "restore",
                "clover_index": 0,
                "board": {
                    "nw": {"idx": truth["nw"]["card_idx"], "rotation": truth["nw"]["rotation"]},
                    "ne": {"idx": truth["ne"]["card_idx"], "rotation": truth["ne"]["rotation"]},
                    "sw": {"idx": truth["sw"]["card_idx"], "rotation": truth["sw"]["rotation"]},
                    "se": {"idx": truth["se"]["card_idx"], "rotation": truth["se"]["rotation"]},
                },
            },
        )
        self.assertEqual(rest.status_code, 200)
        self.assertEqual(rest.json()["ready_voters"], [])

        # Both Bob and Cara vote ready -> auto-submits Attempt 1 for 6/6!
        bob_c.post(reverse("toggle_ready", args=[room.code]), content_type="application/json", data={"clover_index": 0})
        r2 = cara_c.post(reverse("toggle_ready", args=[room.code]), content_type="application/json", data={"clover_index": 0})
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["auto_submitted"])
        self.assertEqual(r2.json()["score"], 6)

        # Transfer host from Alice to Bob, then Bob leaves -> crown passes to remaining player
        self.assertEqual(
            alice_c.post(reverse("transfer_host", args=[room.code, bob.id])).status_code,
            200,
        )
        bob.refresh_from_db()
        self.assertTrue(bob.is_host)
        self.assertEqual(bob_c.post(reverse("leave_room", args=[room.code])).status_code, 200)
        self.assertFalse(Player.objects.filter(id=bob.id).exists())
        self.assertTrue(Player.objects.filter(room=room, is_host=True).exists())

    def test_daily_challenge_endpoints_and_no_solution_leak(self):
        self.assertEqual(self.client.get(reverse("daily_view")).status_code, 200)
        today_res = self.client.get(reverse("daily_today"))
        self.assertEqual(today_res.status_code, 200)
        data = today_res.json()
        self.assertNotIn("arrangement", data)
        self.assertEqual(len(data["cards"]), 5)

        daily = get_daily_puzzle(datetime.date.fromisoformat(data["date"]))
        truth = daily["arrangement"]
        wrong_one = {
            p: {"idx": truth[p]["card_idx"], "rotation": truth[p]["rotation"]}
            for p in ("nw", "ne", "sw", "se")
        }
        wrong_one["se"]["rotation"] = (wrong_one["se"]["rotation"] + 1) % 4

        # Attempt 1 partial -> resolved=False, NO solution leaked
        att1 = self.client.post(
            reverse("daily_check"),
            content_type="application/json",
            data={"date": data["date"], "attempt": 1, "arrangement": wrong_one},
        )
        self.assertEqual(att1.status_code, 200)
        self.assertFalse(att1.json()["resolved"])
        self.assertNotIn("solution", att1.json())
        self.assertEqual(att1.json()["correct_positions"], ["nw", "ne", "sw"])

        # Attempt 2 exact -> resolved=True, 4 pts, solution returned
        exact = {
            p: {"idx": truth[p]["card_idx"], "rotation": truth[p]["rotation"]}
            for p in ("nw", "ne", "sw", "se")
        }
        att2 = self.client.post(
            reverse("daily_check"),
            content_type="application/json",
            data={"date": data["date"], "attempt": 2, "arrangement": exact},
        )
        self.assertEqual(att2.status_code, 200)
        self.assertTrue(att2.json()["resolved"])
        self.assertEqual(att2.json()["score"], 4)
        self.assertIn("solution", att2.json())
        self.assertIn("community_stats", att2.json())
        self.assertEqual(att2.json()["community_stats"]["total_players"], 1)
        self.assertEqual(DailyResult.objects.filter(score=4).count(), 1)

        # Archive date does not write to DailyResult
        yesterday = (datetime.date.fromisoformat(data["today"]) - datetime.timedelta(days=1)).isoformat()
        arch_today = self.client.get(f"{reverse('daily_today')}?date={yesterday}").json()
        self.assertTrue(arch_today["is_archive"])
        self.assertGreaterEqual(len(arch_today["archive_dates"]), 2)
        arch_puzzle = get_daily_puzzle(datetime.date.fromisoformat(yesterday))
        arch_exact = {
            p: {"idx": arch_puzzle["arrangement"][p]["card_idx"], "rotation": arch_puzzle["arrangement"][p]["rotation"]}
            for p in ("nw", "ne", "sw", "se")
        }
        arch_res = self.client.post(
            reverse("daily_check"),
            content_type="application/json",
            data={"date": yesterday, "attempt": 1, "arrangement": arch_exact},
        )
        self.assertEqual(arch_res.status_code, 200)
        self.assertTrue(arch_res.json()["is_archive"])
        self.assertEqual(DailyResult.objects.filter(date=yesterday).count(), 0)

    @override_settings(RATE_LIMIT_ENABLED=True)
    def test_rate_limit_blocks_excessive_requests(self):
        RateLimitBucket.objects.all().delete()
        for _ in range(30):
            r = self.client.post(
                reverse("daily_check"),
                content_type="application/json",
                data={"attempt": 1},
            )
            self.assertNotEqual(r.status_code, 429)
        self.assertEqual(RateLimitBucket.objects.count(), 1)
        blocked = self.client.post(
            reverse("daily_check"),
            content_type="application/json",
            data={"attempt": 1},
        )
        self.assertEqual(blocked.status_code, 429)

        # Cleanup cron removes expired buckets
        RateLimitBucket.objects.update(expires_at=timezone.now() - datetime.timedelta(minutes=5))
        with patch.dict(os.environ, {"CRON_SECRET": "cron-bucket-secret"}):
            res = self.client.get(
                reverse("cleanup_cron"),
                HTTP_AUTHORIZATION="Bearer cron-bucket-secret",
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["deleted_rate_buckets"], 1)
            self.assertEqual(RateLimitBucket.objects.count(), 0)

    def test_soft_pin_and_clear_preserves_pinned_cards(self):
        room, (alice_c, bob_c) = self._create_room_with_players(("Alice", "Bob"))
        alice_c.post(reverse("start_game", args=[room.code]))
        for c in (alice_c, bob_c):
            c.post(
                reverse("submit_clues", args=[room.code]),
                content_type="application/json",
                data={"n": "sky1", "e": "oak2", "s": "gem3", "w": "dew4"},
            )
        alice = Player.objects.get(room=room, name="Alice")
        cards = alice.clover.data["cards"]

        bob_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={"action": "place", "pos": "nw", "idx": cards[0]["idx"], "rotation": 0, "clover_index": 0},
        )
        bob_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={"action": "place", "pos": "ne", "idx": cards[1]["idx"], "rotation": 0, "clover_index": 0},
        )
        pin_res = bob_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={"action": "pin", "pos": "nw", "clover_index": 0},
        )
        self.assertEqual(pin_res.status_code, 200)
        self.assertTrue(pin_res.json()["draft_board"]["nw"]["pinned"])

        # Clear without include_pinned preserves nw, clears ne
        clr1 = bob_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={"action": "clear", "clover_index": 0},
        )
        self.assertEqual(clr1.status_code, 200)
        self.assertIsNotNone(clr1.json()["draft_board"]["nw"])
        self.assertIsNone(clr1.json()["draft_board"]["ne"])

        # Clear with include_pinned clears pinned slot too
        clr2 = bob_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={"action": "clear", "include_pinned": True, "clover_index": 0},
        )
        self.assertIsNone(clr2.json()["draft_board"]["nw"])

    def test_reactions_presence_and_spectator_block(self):
        room, (alice_c, bob_c) = self._create_room_with_players(("Alice", "Bob"))
        # Online vs idle presence
        alice = Player.objects.get(room=room, name="Alice")
        alice.last_active = timezone.now() - datetime.timedelta(seconds=40)
        alice.save(update_fields=["last_active"])
        st_lobby = bob_c.get(reverse("get_state", args=[room.code])).json()
        p_map = {p["name"]: p for p in st_lobby["players"]}
        self.assertFalse(p_map["Alice"]["is_online"])
        self.assertTrue(p_map["Bob"]["is_online"])

        # Lobby reaction works; invalid emoji rejected
        self.assertEqual(
            bob_c.post(reverse("send_reaction", args=[room.code]), content_type="application/json", data={"emoji": "🍕"}).status_code,
            400,
        )
        rx = bob_c.post(
            reverse("send_reaction", args=[room.code]),
            content_type="application/json",
            data={"emoji": "🍀"},
        )
        self.assertEqual(rx.status_code, 200)
        self.assertEqual(rx.json()["reaction"]["emoji"], "🍀")

        alice_c.post(reverse("start_game", args=[room.code]))
        # Disabled during writing
        self.assertEqual(
            bob_c.post(reverse("send_reaction", args=[room.code]), content_type="application/json", data={"emoji": "🔥"}).status_code,
            400,
        )
        for c in (alice_c, bob_c):
            c.post(
                reverse("submit_clues", args=[room.code]),
                content_type="application/json",
                data={"n": "sky1", "e": "oak2", "s": "gem3", "w": "dew4"},
            )

        # In guessing turn 0 (Alice's clover): Alice is spectator -> 403, Bob -> 200
        self.assertEqual(
            alice_c.post(reverse("send_reaction", args=[room.code]), content_type="application/json", data={"emoji": "😂"}).status_code,
            403,
        )
        self.assertEqual(
            bob_c.post(reverse("send_reaction", args=[room.code]), content_type="application/json", data={"emoji": "😂"}).status_code,
            200,
        )

    def test_ai_clues_optional_llm_and_fallback(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AI_GATEWAY_API_KEY", None)
            os.environ.pop("OPENAI_API_KEY", None)
            self.assertIsNone(ai_clues.generate_ai_clover_for_deck(WORD_CARDS, set()))

        class FakeResp:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return json.dumps(self._payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        valid_payload = {"choices": [{"message": {"content": '{"n":"MUSE","e":"ATLAS","s":"EMBER","w":"PRISM"}'}}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            with patch("game.ai_clues.urllib.request.urlopen", return_value=FakeResp(valid_payload)):
                res = ai_clues.generate_ai_clover_for_deck(WORD_CARDS, set(), decoy_count=1)
                self.assertIsNotNone(res)
                data, indices = res
                self.assertTrue(data["ai_generated"])
                self.assertEqual(len(data["cards"]), 5)
                self.assertEqual(len(indices), 5)

            bad_payload = {"choices": [{"message": {"content": '{"n":"two words","e":"ATLAS","s":"EMBER","w":"PRISM"}'}}]}
            with patch("game.ai_clues.urllib.request.urlopen", return_value=FakeResp(bad_payload)):
                self.assertIsNone(ai_clues.generate_ai_clover_for_deck(WORD_CARDS, set()))

    def test_pwa_manifest_og_meta_and_views_exports(self):
        m = self.client.get(reverse("manifest_json"))
        self.assertEqual(m.status_code, 200)
        self.assertEqual(m["Content-Type"], "application/manifest+json")
        self.assertEqual(json.loads(m.content)["short_name"], "So Clover")

        home_invite = self.client.get(f"{reverse('home')}?code=ABCD12")
        self.assertContains(home_invite, 'property="og:image"')
        self.assertContains(home_invite, "Join So Clover Room ABCD12!")

        daily_page = self.client.get(reverse("daily_view"))
        self.assertContains(daily_page, "Daily Clover Challenge")
        self.assertContains(daily_page, "clover_ui.js")

        for name in game_views.__all__:
            self.assertTrue(callable(getattr(game_views, name)))

    def test_competitive_removal_sets_max_score_and_resolves(self):
        from .models import Guess
        from .views.helpers import _remove_player_from_room

        # Case 1: removing a clover-owner who had not guessed yet
        room = Room.objects.create(
            code="CMPREM",
            status=Room.STATUS_GUESSING,
            game_mode=Room.MODE_COMPETITIVE,
            current_clover_index=0,
        )
        alice = Player.objects.create(room=room, name="Alice", session_key="a", order=0, is_host=True)
        bob = Player.objects.create(room=room, name="Bob", session_key="b", order=1)
        cara = Player.objects.create(room=room, name="Cara", session_key="c", order=2)
        c_alice = Clover.objects.create(player=alice, data={"arrangement": {}, "cards": []})
        Clover.objects.create(player=bob, data={"arrangement": {}, "cards": []})
        Clover.objects.create(player=cara, data={"arrangement": {}, "cards": []})
        Guess.objects.create(guesser=bob, clover=c_alice, score=3, submitted=True)

        _remove_player_from_room(room, cara)
        room.refresh_from_db()
        c_alice.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_SCORING)
        self.assertTrue(c_alice.resolved)
        self.assertEqual(c_alice.score, 3)

        # Case 2: removing a visitor/non-clover-owner also sets max score
        room2 = Room.objects.create(
            code="CMPVIS",
            status=Room.STATUS_GUESSING,
            game_mode=Room.MODE_COMPETITIVE,
            current_clover_index=0,
        )
        a2 = Player.objects.create(room=room2, name="A2", session_key="a2", order=0, is_host=True)
        b2 = Player.objects.create(room=room2, name="B2", session_key="b2", order=1)
        v2 = Player.objects.create(room=room2, name="V2", session_key="v2", order=2, is_visitor=True)
        ca2 = Clover.objects.create(player=a2, data={"arrangement": {}, "cards": []})
        Guess.objects.create(guesser=b2, clover=ca2, score=2, submitted=True)

        _remove_player_from_room(room2, v2)
        room2.refresh_from_db()
        ca2.refresh_from_db()
        self.assertEqual(room2.status, Room.STATUS_SCORING)
        self.assertTrue(ca2.resolved)
        self.assertEqual(ca2.score, 2)

    def test_vercel_settings_require_secret_and_default_debug_false(self):
        import subprocess
        import sys

        env = os.environ.copy()
        env["VERCEL"] = "1"
        env["VERCEL_REGION"] = "iad1"
        env.pop("DJANGO_SECRET_KEY", None)
        env.pop("DJANGO_DEBUG", None)
        proc = subprocess.run(
            [sys.executable, "-c", "import soclover.settings"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ImproperlyConfigured", proc.stderr)

        env["DJANGO_SECRET_KEY"] = "test-prod-secret-key"
        proc_ok = subprocess.run(
            [sys.executable, "-c", "import soclover.settings as s; print(s.DEBUG)"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        self.assertEqual(proc_ok.stdout.strip().splitlines()[-1], "False")

    def test_rejoin_scopes_session_to_room_and_rotates_token(self):
        # Player shares the same session key across room A and room B
        shared_client = Client()
        r_a = shared_client.post(reverse("home"), {"action": "create", "name": "Alice"})
        code_a = r_a.url.strip("/").split("/")[1]
        room_a = Room.objects.get(code=code_a)
        r_b = shared_client.post(reverse("home"), {"action": "create", "name": "Alice"})
        code_b = r_b.url.strip("/").split("/")[1]
        room_b = Room.objects.get(code=code_b)

        alice_a = Player.objects.get(room=room_a, name="Alice")
        old_token = alice_a.ensure_rejoin_token()

        # Eve rejoins Alice in room A using Alice's link
        eve = Client()
        rj = eve.get(reverse("rejoin_player", args=[room_a.code, old_token]))
        self.assertEqual(rj.status_code, 302)
        # Eve can access room A
        self.assertEqual(eve.get(reverse("get_state", args=[room_a.code])).status_code, 200)
        # Eve MUST NOT gain access to room B
        self.assertEqual(eve.get(reverse("get_state", args=[room_b.code])).status_code, 403)

        # Token rotated on use — old token no longer grants access
        alice_a.refresh_from_db()
        self.assertNotEqual(alice_a.rejoin_token, old_token)
        eve2 = Client()
        eve2.get(reverse("rejoin_player", args=[room_a.code, old_token]))
        self.assertEqual(eve2.get(reverse("get_state", args=[room_a.code])).status_code, 403)

    def test_competitive_max_score_excludes_self_clover_and_keeps_bots(self):
        from .views.helpers import _record_round_history

        room = Room.objects.create(
            code="CMPMAX",
            status=Room.STATUS_FINISHED,
            game_mode=Room.MODE_COMPETITIVE,
            round_number=1,
        )
        h1 = Player.objects.create(room=room, name="H1", session_key="h1", order=0, score=7)
        h2 = Player.objects.create(room=room, name="H2", session_key="h2", order=1, score=3)
        b1 = Player.objects.create(room=room, name="Bot1", session_key="bot-1", order=2, is_bot=True)
        Clover.objects.create(player=h1, data={})
        Clover.objects.create(player=h2, data={})
        Clover.objects.create(player=b1, data={})

        _record_round_history(room)
        room.refresh_from_db()
        # 2 human clovers (1 guessable each) + 1 bot clover = 2 guessable * 4 = 8
        self.assertEqual(room.session_history[-1]["max_score"], 8)
        self.assertEqual(room.session_history[-1]["percent"], round(7 * 100 / 8))

    def test_non_dict_json_rejected_with_400(self):
        room, (host_c, _guest_c) = self._create_room_with_players(("Host", "Guest"))
        for payload in ("null", "[]", '"str"', "123", "true"):
            r1 = host_c.post(
                reverse("update_settings", args=[room.code]),
                data=payload,
                content_type="application/json",
            )
            self.assertEqual(r1.status_code, 400, f"Expected 400 for {payload}")
            r2 = self.client.post(
                reverse("daily_check"),
                data=payload,
                content_type="application/json",
            )
            self.assertEqual(r2.status_code, 400, f"Expected 400 for {payload}")
