"""Tests for scan_hits: what scan_stash_tabs returns for rares and uniques.

Run from the repo root:  python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from poe_char import scan_hits  # noqa: E402


def rare(name, mods):
    return {"rarity": "Rare", "frameType": 2, "name": name, "typeLine": "Bone Helmet",
            "ilvl": 84, "explicitMods": mods, "implicitMods": []}


def unique(name, base="Leather Belt"):
    return {"rarity": "Unique", "frameType": 3, "name": name, "typeLine": base}


STRONG = ["+100 to maximum Life", "+40% to Chaos Resistance"]
WEAK = ["+10 to maximum Mana"]

PRICES = {
    "Headhunter": {"chaos_value": 9000.0, "divine_value": 50.0},
    "Wanderlust": {"chaos_value": 1.0},
    "Goldrim": {"chaos_value": 6.0, "links": None},
}


def fake_price(item):
    return PRICES.get(item["name"])


class Rares(unittest.TestCase):
    def test_flagged_rares_kept_whatever_min_price(self):
        # The scorer gives no chaos price, so min_price must not hide rares.
        out = scan_hits([rare("Good", STRONG), rare("Bad", WEAK)], 1000, fake_price)
        self.assertEqual([h["name"] for h in out["rare_hits"]], ["Good Bone Helmet"])
        self.assertIn("required_level", out["rare_hits"][0])
        self.assertNotIn("price", out["rare_hits"][0])

    def test_highest_score_first(self):
        out = scan_hits([rare("Okay", ["+100 to maximum Life", "+30% to Fire Resistance"]),
                         rare("Best", STRONG + ["+45% to Cold Resistance"])], 5, fake_price)
        scores = [h["score"] for h in out["rare_hits"]]
        self.assertEqual(scores, sorted(scores, reverse=True))


class Uniques(unittest.TestCase):
    def test_priced_and_filtered_by_min_price_dearest_first(self):
        items = [unique("Goldrim", "Leather Cap"), unique("Wanderlust", "Wool Shoes"),
                 unique("Headhunter")]
        out = scan_hits(items, 5, fake_price)
        self.assertEqual([h["name"] for h in out["unique_hits"]], ["Headhunter", "Goldrim"])
        self.assertEqual(out["unique_hits"][0]["price_divine"], 50.0)
        self.assertEqual(out["unique_hits"][1]["base"], "Leather Cap")

    def test_not_on_ninja_is_named_not_dropped(self):
        out = scan_hits([unique("Made Up Thing")], 5, fake_price)
        self.assertEqual(out["unique_hits"], [])
        self.assertEqual(out["unpriced_uniques"], ["Made Up Thing"])

    def test_other_rarities_ignored(self):
        out = scan_hits([{"rarity": "Magic", "name": "", "typeLine": "Blue Thing"}], 0, fake_price)
        self.assertEqual(out, {"rare_hits": [], "unique_hits": [], "unpriced_uniques": []})


if __name__ == "__main__":
    unittest.main()
