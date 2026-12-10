"""Tests for rare_scorer: minion mods, the minion switch, required level, trade flag.

Run from the repo root:  python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rare_scorer import TRADE_CHECK_THRESHOLD, score_item, score_item_text  # noqa: E402


def rare(mods, level=None, implicit=None):
    item = {"frameType": 2, "name": "Test Thing", "typeLine": "Bone Helmet", "ilvl": 84,
            "explicitMods": mods, "implicitMods": implicit or []}
    if level is not None:
        item["requirements"] = [{"name": "Level", "values": [[str(level), 0]], "displayMode": 0}]
    return item


class MinionMods(unittest.TestCase):
    def test_minion_gem_levels_score(self):
        r = score_item(rare(["+1 to Level of all Minion Skill Gems"]))
        self.assertGreater(r.total_score, 0)
        self.assertEqual(r.breakdown[0]["label"], "Minion Gem Levels")

    def test_minion_mod_is_not_read_as_a_player_stat(self):
        # "Minions have 10% increased Movement Speed" used to match the player's Move Speed rule.
        minion = score_item(rare(["Minions have 10% increased Movement Speed"]))
        player = score_item(rare(["10% increased Movement Speed"]))
        self.assertEqual(minion.breakdown[0]["label"], "Minion Move Speed")
        self.assertLess(minion.total_score, player.total_score)

    def test_switch_off_scores_minion_mods_zero_and_keeps_the_rest(self):
        mods = ["Minions deal 30% increased Damage", "+70 to maximum Life"]
        on = score_item(rare(mods))
        off = score_item(rare(mods), include_minion_mods=False)
        self.assertEqual(off.breakdown[0]["score"], 0)
        self.assertEqual(off.breakdown[0]["label"], "Minion (not scored)")
        self.assertEqual(off.breakdown[1]["score"], on.breakdown[1]["score"])
        self.assertLess(off.total_score, on.total_score)

    def test_switch_applies_to_clipboard_text(self):
        text = ("Item Class: Helmets\nRarity: Rare\nTest Thing\nBone Helmet\n--------\n"
                "Item Level: 84\n--------\n+2 to Level of all Minion Skill Gems\n")
        self.assertGreater(score_item_text(text).total_score, 0)
        self.assertEqual(score_item_text(text, include_minion_mods=False).total_score, 0)


class RequiredLevel(unittest.TestCase):
    def test_from_api_item(self):
        self.assertEqual(score_item(rare(["+40 to maximum Life"], level=68)).required_level, 68)

    def test_missing_requirements_is_zero(self):
        self.assertEqual(score_item(rare(["+40 to maximum Life"])).required_level, 0)

    def test_from_clipboard_text_not_item_level(self):
        text = ("Item Class: Helmets\nRarity: Rare\nTest Thing\nBone Helmet\n--------\n"
                "Requirements:\nLevel: 42\nInt: 90\n--------\nItem Level: 84\n--------\n+40 to maximum Life\n")
        r = score_item_text(text)
        self.assertEqual(r.required_level, 42)
        self.assertEqual(r.ilvl, 84)


class TradeFlag(unittest.TestCase):
    def test_flag_follows_threshold(self):
        weak = score_item(rare(["+10 to maximum Mana"]))
        strong = score_item(rare(["+100 to maximum Life", "+40% to Chaos Resistance"]))
        self.assertFalse(weak.should_trade_check)
        self.assertTrue(strong.should_trade_check)
        self.assertGreaterEqual(strong.total_score, TRADE_CHECK_THRESHOLD)


if __name__ == "__main__":
    unittest.main()
