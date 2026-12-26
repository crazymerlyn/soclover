import datetime
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from game.game_logic import (
    compute_team_rank,
    evaluate_arrangement,
    get_edge_words,
    get_rotation,
    word_at,
)
from game.models import Clover, Player, Room
from game.words import WORD_CARDS


class WordBankTests(TestCase):
    def test_word_cards_integrity_and_uniqueness(self):
        self.assertGreaterEqual(len(WORD_CARDS), 150)
        seen = set()
        for idx, card in enumerate(WORD_CARDS):
            self.assertEqual(len(card), 4, f"Card {idx} does not have 4 words")
            for word in card:
                self.assertTrue(word, f"Empty word on card {idx}")
                self.assertEqual(word, word.upper(), f"Word {word} is not uppercase")
                self.assertFalse(any(ch.isspace() for ch in word), f"Whitespace in {word}")
                self.assertNotIn(word, seen, f"Duplicate word {word} across cards")
                seen.add(word)


class GameLogicTests(TestCase):
    def test_word_at_all_four_rotations(self):
        card = {"words": ["NORTH", "EAST", "SOUTH", "WEST"]}

        # rotation 0: 0 deg
        card["rotation"] = 0
        self.assertEqual(word_at(card, "n"), "NORTH")
        self.assertEqual(word_at(card, "e"), "EAST")
        self.assertEqual(word_at(card, "s"), "SOUTH")
        self.assertEqual(word_at(card, "w"), "WEST")

        # rotation 1: 90 deg CW (NORTH->E, EAST->S, SOUTH->W, WEST->N)
        card["rotation"] = 1
        self.assertEqual(word_at(card, "n"), "WEST")
        self.assertEqual(word_at(card, "e"), "NORTH")
        self.assertEqual(word_at(card, "s"), "EAST")
        self.assertEqual(word_at(card, "w"), "SOUTH")

        # rotation 2: 180 deg
        card["rotation"] = 2
        self.assertEqual(word_at(card, "n"), "SOUTH")
        self.assertEqual(word_at(card, "e"), "WEST")
        self.assertEqual(word_at(card, "s"), "NORTH")
        self.assertEqual(word_at(card, "w"), "EAST")

        # rotation 3: 270 deg CW (90 deg CCW)
        card["rotation"] = 3
        self.assertEqual(word_at(card, "n"), "EAST")
        self.assertEqual(word_at(card, "e"), "SOUTH")
        self.assertEqual(word_at(card, "s"), "WEST")
        self.assertEqual(word_at(card, "w"), "NORTH")

    def test_legacy_flipped_fallback(self):
        self.assertEqual(get_rotation({"flipped": False}), 0)
        self.assertEqual(get_rotation({"flipped": True}), 2)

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

        # Same card at se but wrong rotation must fail evaluation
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

        # Duplicate name (case-insensitive) from different session is rejected
        dup_c = Client()
        resp = dup_c.post(
            reverse("home"),
            {"action": "join", "code": room.code, "name": "alex"},
        )
        self.assertContains(resp, "That name is already taken in this room")

        # Invite link prefill
        resp = dup_c.get(f"{reverse('home')}?code={room.code.lower()}")
        self.assertContains(resp, room.code)

        # Lobby page contains fixed phase check (not d.status)
        lobby_resp = guest_c.get(reverse("lobby", args=[room.code]))
        self.assertEqual(lobby_resp.status_code, 200)
        self.assertContains(lobby_resp, "d.phase !== 'lobby'")

    def test_lobby_settings_host_only_and_validation(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Host", "Guest"))

        # Guest cannot change decoy_count
        r = guest_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"decoy_count": 2},
        )
        self.assertEqual(r.status_code, 403)

        # Invalid decoy count rejected
        r = host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"decoy_count": 5},
        )
        self.assertEqual(r.status_code, 400)

        # Host updates decoy_count to 2
        r = host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"decoy_count": 2},
        )
        self.assertEqual(r.status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.decoy_count, 2)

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

    def test_any_player_can_start_and_clue_validation(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Host", "Guest"))

        # Non-host guest starts game
        r = guest_c.post(reverse("start_game", args=[room.code]))
        self.assertEqual(r.status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_WRITING)

        host = Player.objects.get(room=room, name="Host")
        forbidden_word = host.clover.data["arrangement"]["nw"]["words"][0]

        # Reject multi-word clue
        r = host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "two words", "e": "beta", "s": "gamma", "w": "delta"},
        )
        self.assertEqual(r.status_code, 400)

        # Reject clue matching a word on player's cards
        r = host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": forbidden_word.lower(), "e": "beta", "s": "gamma", "w": "delta"},
        )
        self.assertEqual(r.status_code, 400)

        # Accept both flat and nested clue formats
        r1 = host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "alpha", "e": "beta", "s": "gamma", "w": "delta"},
        )
        self.assertEqual(r1.status_code, 200)

        r2 = guest_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"clues": {"n": "oak", "e": "river", "s": "spark", "w": "cloud"}},
        )
        self.assertEqual(r2.status_code, 200)

        room.refresh_from_db()
        host.clover.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_GUESSING)
        # Standard decoy_count=1 -> 4 + 1 = 5 cards in pool
        self.assertEqual(len(host.clover.data["cards"]), 5)

    def test_coop_guessing_solution_privacy_two_attempts_and_play_again(self):
        room, (host_c, guest_c, third_c) = self._create_room_with_players(
            ("Alice", "Bob", "Cara")
        )
        host_c.post(
            reverse("update_settings", args=[room.code]),
            content_type="application/json",
            data={"decoy_count": 1},
        )
        host_c.post(reverse("start_game", args=[room.code]))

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

        # Turn 0: Alice is owner/spectator; Bob & Cara are guessers
        alice_state = host_c.get(reverse("get_state", args=[room.code])).json()
        bob_state = guest_c.get(reverse("get_state", args=[room.code])).json()

        self.assertEqual(alice_state["phase"], "guessing")
        self.assertTrue(alice_state["guessing"]["is_spectator"])
        self.assertIn("owner_solution", alice_state["guessing"])

        # Solution MUST NOT leak to guessers during guessing
        self.assertFalse(bob_state["guessing"]["is_spectator"])
        self.assertNotIn("owner_solution", bob_state["guessing"])
        self.assertNotIn("scoring", bob_state)

        alice = Player.objects.get(room=room, name="Alice")
        truth = alice.clover.data["arrangement"]

        # Spectator Alice cannot edit the board
        r = host_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={
                "action": "place",
                "pos": "nw",
                "idx": truth["nw"]["card_idx"],
                "rotation": truth["nw"]["rotation"],
                "clover_index": 0,
            },
        )
        self.assertEqual(r.status_code, 403)

        # Bob places nw (exact), ne (wrong rotation!), sw (wrong slot), se (wrong slot)
        edits = [
            ("place", "nw", truth["nw"]["card_idx"], truth["nw"]["rotation"]),
            ("place", "ne", truth["ne"]["card_idx"], (truth["ne"]["rotation"] + 1) % 4),
            ("place", "sw", truth["se"]["card_idx"], truth["se"]["rotation"]),
            ("place", "se", truth["sw"]["card_idx"], truth["sw"]["rotation"]),
        ]
        for action, pos, idx, rot in edits:
            resp = guest_c.post(
                reverse("update_board", args=[room.code]),
                content_type="application/json",
                data={"action": action, "pos": pos, "idx": idx, "rotation": rot, "clover_index": 0},
            )
            self.assertEqual(resp.status_code, 200)

        # Cara rotates ne once more? No, verify rotation endpoint works and returns to wrong rot
        resp = third_c.post(
            reverse("update_board", args=[room.code]),
            content_type="application/json",
            data={"action": "rotate", "pos": "ne", "delta": 1, "clover_index": 0},
        )
        self.assertEqual(resp.status_code, 200)

        # Duplicate card idx rejected on submit_guess
        dup_resp = guest_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={
                "clover_index": 0,
                "arrangement": {
                    "nw": {"idx": truth["nw"]["card_idx"], "rotation": 0},
                    "ne": {"idx": truth["nw"]["card_idx"], "rotation": 0},
                    "sw": {"idx": truth["sw"]["card_idx"], "rotation": 0},
                    "se": {"idx": truth["se"]["card_idx"], "rotation": 0},
                },
            },
        )
        self.assertEqual(dup_resp.status_code, 400)

        # Submit Attempt 1: only nw is exact -> locks nw, clears ne/sw/se, stays in guessing attempt 2
        att1 = third_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 0},
        )
        self.assertEqual(att1.status_code, 200)
        att1_data = att1.json()
        self.assertFalse(att1_data["resolved"])
        self.assertEqual(att1_data["next_attempt"], 2)
        self.assertEqual(att1_data["correct_positions"], ["nw"])
        self.assertEqual(att1_data["wrong_positions"], ["ne", "sw", "se"])
        self.assertTrue(att1_data["draft_board"]["nw"]["locked"])
        self.assertIsNone(att1_data["draft_board"]["ne"])

        # Locked nw cannot be removed, rotated, or tampered with
        self.assertEqual(
            guest_c.post(
                reverse("update_board", args=[room.code]),
                content_type="application/json",
                data={"action": "remove", "pos": "nw", "clover_index": 0},
            ).status_code,
            400,
        )
        self.assertEqual(
            guest_c.post(
                reverse("update_board", args=[room.code]),
                content_type="application/json",
                data={"action": "rotate", "pos": "nw", "delta": 1, "clover_index": 0},
            ).status_code,
            400,
        )
        self.assertEqual(
            guest_c.post(
                reverse("submit_guess", args=[room.code]),
                content_type="application/json",
                data={
                    "clover_index": 0,
                    "arrangement": {
                        "nw": {"idx": truth["ne"]["card_idx"], "rotation": 0},
                        "ne": {"idx": truth["nw"]["card_idx"], "rotation": 0},
                        "sw": {"idx": truth["sw"]["card_idx"], "rotation": 0},
                        "se": {"idx": truth["se"]["card_idx"], "rotation": 0},
                    },
                },
            ).status_code,
            400,
        )

        # Attempt 2: place exact remaining cards -> 4/4 on attempt 2 = 4 points, transitions to scoring
        for pos in ("ne", "sw", "se"):
            resp = guest_c.post(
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
            self.assertEqual(resp.status_code, 200)

        att2 = guest_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 0},
        )
        self.assertEqual(att2.status_code, 200)
        self.assertTrue(att2.json()["resolved"])
        self.assertEqual(att2.json()["score"], 4)

        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_SCORING)

        # Resubmitting during scoring is rejected
        self.assertEqual(
            guest_c.post(
                reverse("submit_guess", args=[room.code]),
                content_type="application/json",
                data={"clover_index": 0},
            ).status_code,
            400,
        )

        # Host advances to Bob's clover (index 1) and solves on 1st try -> 6 points
        self.assertEqual(host_c.post(reverse("next_clover", args=[room.code])).status_code, 200)
        bob = Player.objects.get(room=room, name="Bob")
        bob_truth = bob.clover.data["arrangement"]
        bob_exact = {
            pos: {"idx": bob_truth[pos]["card_idx"], "rotation": bob_truth[pos]["rotation"]}
            for pos in ("nw", "ne", "sw", "se")
        }
        r_bob = host_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 1, "arrangement": bob_exact},
        )
        self.assertEqual(r_bob.status_code, 200)
        self.assertEqual(r_bob.json()["score"], 6)

        # Advance to Cara's clover (index 2) and solve on 1st try -> 6 points
        self.assertEqual(host_c.post(reverse("next_clover", args=[room.code])).status_code, 200)
        cara = Player.objects.get(room=room, name="Cara")
        cara_truth = cara.clover.data["arrangement"]
        cara_exact = {
            pos: {"idx": cara_truth[pos]["card_idx"], "rotation": cara_truth[pos]["rotation"]}
            for pos in ("nw", "ne", "sw", "se")
        }
        r_cara = guest_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 2, "arrangement": cara_exact},
        )
        self.assertEqual(r_cara.status_code, 200)
        self.assertEqual(r_cara.json()["score"], 6)

        # Next clover transitions to finished
        self.assertEqual(host_c.post(reverse("next_clover", args=[room.code])).status_code, 200)
        final_state = host_c.get(reverse("get_state", args=[room.code])).json()
        self.assertEqual(final_state["phase"], "finished")
        self.assertEqual(final_state["finished"]["team_score"], 16)
        self.assertEqual(final_state["finished"]["max_team_score"], 18)

        # Play Again resets back to lobby for Round 2
        pa = host_c.post(reverse("play_again", args=[room.code]))
        self.assertEqual(pa.status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_LOBBY)
        self.assertEqual(room.round_number, 2)
        self.assertEqual(Clover.objects.filter(player__room=room).count(), 0)

    def test_solo_practice_end_to_end(self):
        room, (solo_c,) = self._create_room_with_players(("Solo",))
        solo_c.post(reverse("start_game", args=[room.code]))
        solo_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "one", "e": "two", "s": "three", "w": "four"},
        )

        st = solo_c.get(reverse("get_state", args=[room.code])).json()
        self.assertEqual(st["phase"], "guessing")
        self.assertTrue(st["guessing"]["is_solo"])
        self.assertFalse(st["guessing"]["is_spectator"])
        self.assertNotIn("owner_solution", st["guessing"])

        solo = Player.objects.get(room=room, name="Solo")
        truth = solo.clover.data["arrangement"]
        exact = {
            pos: {"idx": truth[pos]["card_idx"], "rotation": truth[pos]["rotation"]}
            for pos in ("nw", "ne", "sw", "se")
        }
        res = solo_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 0, "arrangement": exact},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["score"], 6)
        solo_c.post(reverse("next_clover", args=[room.code]))
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_FINISHED)

    def test_visitor_does_not_deadlock_writing_or_next_clover(self):
        room, (host_c, guest_c) = self._create_room_with_players(("Host", "Guest"))
        host_c.post(reverse("start_game", args=[room.code]))

        # Late joiner becomes visitor
        visitor_c = Client()
        resp = visitor_c.post(
            reverse("home"),
            {"action": "join", "code": room.code, "name": "Latecomer"},
        )
        self.assertEqual(resp.status_code, 302)
        visitor = Player.objects.get(room=room, name="Latecomer")
        self.assertTrue(visitor.is_visitor)

        vis_state = visitor_c.get(reverse("get_state", args=[room.code])).json()
        self.assertTrue(vis_state["writing"]["visitor"])

        # Only Host & Guest submit clues -> transitions to guessing without deadlock
        for c in (host_c, guest_c):
            c.post(
                reverse("submit_clues", args=[room.code]),
                content_type="application/json",
                data={"n": "sky", "e": "tree", "s": "coin", "w": "wave"},
            )
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_GUESSING)

        # Visitor can collaborate on Host's clover
        host = Player.objects.get(room=room, name="Host")
        truth = host.clover.data["arrangement"]
        exact = {
            pos: {"idx": truth[pos]["card_idx"], "rotation": truth[pos]["rotation"]}
            for pos in ("nw", "ne", "sw", "se")
        }
        self.assertEqual(
            visitor_c.post(
                reverse("submit_guess", args=[room.code]),
                content_type="application/json",
                data={"clover_index": 0, "arrangement": exact},
            ).status_code,
            200,
        )
        host_c.post(reverse("next_clover", args=[room.code]))

        # Solve Guest's clover (index 1)
        guest = Player.objects.get(room=room, name="Guest")
        g_truth = guest.clover.data["arrangement"]
        g_exact = {
            pos: {"idx": g_truth[pos]["card_idx"], "rotation": g_truth[pos]["rotation"]}
            for pos in ("nw", "ne", "sw", "se")
        }
        host_c.post(
            reverse("submit_guess", args=[room.code]),
            content_type="application/json",
            data={"clover_index": 1, "arrangement": g_exact},
        )
        # Advancing past index 1 finishes cleanly without crashing on Visitor
        host_c.post(reverse("next_clover", args=[room.code]))
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_FINISHED)

        # After Play Again, visitor becomes active player
        host_c.post(reverse("play_again", args=[room.code]))
        visitor.refresh_from_db()
        self.assertFalse(visitor.is_visitor)

    def test_kick_player_across_phases(self):
        room, (host_c, guest_c, third_c) = self._create_room_with_players(
            ("Host", "Guest", "Third")
        )
        host_c.post(reverse("start_game", args=[room.code]))

        # Guest & Third submit clues while Host hasn't; kicking Third or Guest still works
        guest_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "a", "e": "b", "s": "c", "w": "d"},
        )
        host_c.post(
            reverse("submit_clues", args=[room.code]),
            content_type="application/json",
            data={"n": "e", "e": "f", "s": "g", "w": "h"},
        )
        third = Player.objects.get(room=room, name="Third")
        # Kicking unsubmitted Third should auto-advance writing -> guessing
        r = host_c.post(reverse("kick_player", args=[room.code, third.id]))
        self.assertEqual(r.status_code, 200)
        room.refresh_from_db()
        self.assertEqual(room.status, Room.STATUS_GUESSING)

        # Kick Guest while Guest is next owner (index 0 is Host, kick Guest at order 1)
        guest = Player.objects.get(room=room, name="Guest")
        r = host_c.post(reverse("kick_player", args=[room.code, guest.id]))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Player.objects.filter(id=guest.id).exists())
