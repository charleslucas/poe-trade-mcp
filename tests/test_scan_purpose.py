"""Tests for the purpose filter shared by scan_stash_tabs and price_tab.

Run from the repo root:  python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scan_purpose import keep, parse_purpose  # noqa: E402
from poe_char import scan_hits  # noqa: E402
from poe_stash import tab_rares  # noqa: E402


def rare(name, mods, base="Bone Helmet", level=None):
    item = {"rarity": "Rare", "frameType": 2, "name": name, "typeLine": base,
            "ilvl": 84, "explicitMods": mods, "implicitMods": []}
    if level is not None:
        item["requirements"] = [{"name": "Level", "values": [[str(level), 0]]}]
    return item


def unique(name, base="Leather Belt", level=None):
    item = {"rarity": "Unique", "frameType": 3, "name": name, "typeLine": base}
    if level is not None:
        item["requirements"] = [{"name": "Level", "values": [[str(level), 0]]}]
    return item


STRONG = ["+100 to maximum Life", "+40% to Chaos Resistance"]
WEAK = ["+10 to maximum Mana"]

PRICES = {"Headhunter": {"chaos_value": 9000.0}, "Wanderlust": {"chaos_value": 1.0}}


def fake_price(item):
    return PRICES.get(item["name"])


def names(hits):
    return [h["name"] for h in hits]


class ParsePurpose(unittest.TestCase):
    def test_empty_means_none(self):
        self.assertIsNone(parse_purpose(None))
        self.assertIsNone(parse_purpose("  "))

    def test_case_and_spaces_ignored(self):
        self.assertEqual(parse_purpose(" Vendor "), "vendor")

    def test_unknown_is_an_error(self):
        with self.assertRaises(ValueError):
            parse_purpose("faustus")


class Keep(unittest.TestCase):
    def test_no_purpose_keeps_everything(self):
        self.assertTrue(keep(None, worth_selling=False, slot="Unknown", required_level=99))

    def test_prices_and_vendor_split_on_worth(self):
        for worth, prices, vendor in [(True, True, False), (False, False, True), (None, False, False)]:
            kw = dict(worth_selling=worth, slot="Ring", required_level=1)
            self.assertEqual(keep("prices", **kw), prices)
            self.assertEqual(keep("vendor", **kw), vendor)

    def test_build_needs_a_slot_and_the_level(self):
        self.assertFalse(keep("build", worth_selling=True, slot="Unknown", required_level=1))
        self.assertTrue(keep("build", worth_selling=False, slot="Ring", required_level=60,
                             character_level=60))
        self.assertFalse(keep("build", worth_selling=False, slot="Ring", required_level=61,
                              character_level=60))
        self.assertTrue(keep("build", worth_selling=None, slot="Ring", required_level=80))


ITEMS = [
    rare("Good", STRONG, level=70),
    rare("Bad", WEAK, level=10),
    rare("Odd", STRONG, base="Mystery Thing"),
    unique("Headhunter", level=40),
    unique("Wanderlust", "Wool Shoes", level=1),
    unique("Made Up Thing"),
]


class ScanStashTabs(unittest.TestCase):
    def test_no_purpose_unchanged(self):
        out = scan_hits(ITEMS, 5, fake_price)
        self.assertEqual(names(out["rare_hits"]), ["Good Bone Helmet", "Odd Mystery Thing"])
        self.assertEqual(names(out["unique_hits"]), ["Headhunter"])
        self.assertNotIn("slot", out["unique_hits"][0])

    def test_prices_matches_no_purpose(self):
        self.assertEqual(scan_hits(ITEMS, 5, fake_price, "prices"), scan_hits(ITEMS, 5, fake_price))

    def test_vendor_is_the_rest_but_not_unpriced(self):
        out = scan_hits(ITEMS, 5, fake_price, "vendor")
        self.assertEqual(names(out["rare_hits"]), ["Bad Bone Helmet"])
        self.assertEqual(names(out["unique_hits"]), ["Wanderlust"])
        self.assertEqual(out["unpriced_uniques"], ["Made Up Thing"])

    def test_build_is_wearable_gear_within_level(self):
        out = scan_hits(ITEMS, 5, fake_price, "build", character_level=50)
        self.assertEqual(names(out["rare_hits"]), ["Bad Bone Helmet"])
        self.assertEqual(names(out["unique_hits"]), ["Headhunter", "Wanderlust", "Made Up Thing"])
        self.assertEqual(out["unique_hits"][0]["slot"], "Belt")
        self.assertEqual(out["unique_hits"][0]["required_level"], 40)
        self.assertNotIn("price", out["unique_hits"][2])


    def test_min_score_is_the_bar(self):
        bar = 10 ** 6  # nothing scores this high
        self.assertEqual(scan_hits(ITEMS, 5, fake_price, min_score=bar)["rare_hits"], [])
        self.assertEqual(len(scan_hits(ITEMS, 5, fake_price, min_score=0.01)["rare_hits"]), 3)
        self.assertEqual(len(scan_hits(ITEMS, 5, fake_price, "vendor", min_score=bar)["rare_hits"]), 3)


class RareJewels(unittest.TestCase):
    ITEMS = [rare("Weak", WEAK, base="Cobalt Jewel"), rare("Weak", WEAK, base="Murderous Eye Jewel"),
             rare("Good", STRONG, base="Crimson Jewel")]

    def test_never_in_vendor(self):
        for bar in (0, 10 ** 6):
            self.assertEqual(scan_hits(self.ITEMS, 5, fake_price, "vendor", min_score=bar)["rare_hits"], [])
            self.assertEqual(tab_rares(self.ITEMS, bar, purpose="vendor")["items"], [])

    def test_still_listed_when_over_the_bar(self):
        self.assertEqual(names(scan_hits(self.ITEMS, 5, fake_price, "prices")["rare_hits"]),
                         ["Good Crimson Jewel"])


class PriceTab(unittest.TestCase):
    def test_no_purpose_unchanged(self):
        out = tab_rares(ITEMS)
        self.assertEqual(out["total_rares"], 3)
        self.assertEqual(out["listed"], 3)

    def test_prices_and_vendor_use_trade_flag_by_default(self):
        self.assertEqual(names(tab_rares(ITEMS, purpose="prices")["items"]),
                         ["Good Bone Helmet", "Odd Mystery Thing"])
        self.assertEqual(names(tab_rares(ITEMS, purpose="vendor")["items"]), ["Bad Bone Helmet"])

    def test_min_score_is_the_bar_with_a_purpose(self):
        bar = 10 ** 6  # nothing scores this high
        self.assertEqual(tab_rares(ITEMS, bar, purpose="prices")["items"], [])
        self.assertEqual(tab_rares(ITEMS, bar, purpose="vendor")["listed"], 3)

    def test_build_by_level(self):
        self.assertEqual(names(tab_rares(ITEMS, purpose="build", character_level=80)["items"]),
                         ["Good Bone Helmet", "Bad Bone Helmet"])

    def test_same_rares_as_scan_stash_tabs(self):
        for purpose in ("prices", "build", "vendor"):
            for bar in (0, 0.01, 10 ** 6):
                self.assertEqual(
                    names(tab_rares(ITEMS, bar, purpose=purpose, character_level=50)["items"]),
                    names(scan_hits(ITEMS, 5, fake_price, purpose, 50, bar)["rare_hits"]),
                    (purpose, bar))


if __name__ == "__main__":
    unittest.main()
