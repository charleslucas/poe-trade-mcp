"""Tests for scan_hits: what scan_stash_tabs returns for rares, uniques, gems and currency.

Run from the repo root:  python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import poe_pricer  # noqa: E402
from poe_char import scan_hits  # noqa: E402


def rare(name, mods):
    return {"rarity": "Rare", "frameType": 2, "name": name, "typeLine": "Bone Helmet",
            "ilvl": 84, "explicitMods": mods, "implicitMods": []}


def unique(name, base="Leather Belt"):
    return {"rarity": "Unique", "frameType": 3, "name": name, "typeLine": base}


def gem(name, level=None, quality=None, corrupted=False):
    props = []
    if level is not None:
        props.append({"name": "Level", "values": [[str(level), 0]]})
    if quality is not None:
        props.append({"name": "Quality", "values": [[f"+{quality}%", 1]]})
    item = {"frameType": 4, "name": "", "typeLine": name, "properties": props}
    if corrupted:
        item["corrupted"] = True
    return item


def currency(name, stack=None):
    item = {"frameType": 5, "name": "", "typeLine": name}
    if stack is not None:
        item["stackSize"] = stack
    return item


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
        self.assertTrue(out)
        self.assertEqual([k for k, v in out.items() if v], [])


def ninja_gem(level, quality, corrupted, price):
    return {"chaos_value": price, "gem_level": level, "gem_quality": quality,
            "corrupted": corrupted, "variant": f"{level}/{quality}{'c' if corrupted else ''}"}


class Gems(unittest.TestCase):
    def scan(self, item, row, min_price=5, purpose=None):
        return scan_hits([item], min_price, lambda _: row, purpose)

    def test_listed_with_the_variant_it_was_priced_as(self):
        out = self.scan(gem("Flame Wall", "20 (Max)", 20), ninja_gem(20, 20, False, 12.5))
        self.assertEqual(out["gem_hits"], [{
            "name": "Flame Wall", "level": 20, "quality": 20, "corrupted": False,
            "price": 12.5, "priced_as": "20/20"}])

    def test_below_min_price_left_out(self):
        out = self.scan(gem("Fireball", 1), ninja_gem(1, None, False, 1.0))
        self.assertEqual((out["gem_hits"], out["unpriced_gems"]), ([], []))

    def test_price_of_a_better_gem_is_not_used(self):
        # poe.ninja lists only better gems than ours: a high price says nothing...
        for item, row, label in [
            (gem("Rare Gem", 3), ninja_gem(20, None, False, 400), "Rare Gem 3/0"),
            (gem("Rare Gem", 20, 5), ninja_gem(20, 20, False, 400), "Rare Gem 20/5"),
            (gem("Rare Gem", 20, corrupted=True), ninja_gem(20, None, False, 400), "Rare Gem 20/0c"),
        ]:
            out = self.scan(item, row)
            self.assertEqual((out["gem_hits"], out["unpriced_gems"]), ([], [label]))
        # ...but a low one still means ours isn't worth listing.
        out = self.scan(gem("Cheap Gem", 3), ninja_gem(20, None, False, 2))
        self.assertEqual((out["gem_hits"], out["unpriced_gems"]), ([], []))

    def test_not_on_ninja_is_named(self):
        self.assertEqual(self.scan(gem("New Gem"), None)["unpriced_gems"], ["New Gem 1/0"])

    def test_purposes(self):
        cheap, dear = ninja_gem(1, None, False, 1), ninja_gem(1, None, False, 50)
        for row, purpose, listed in [(dear, "prices", 1), (cheap, "prices", 0), (cheap, "vendor", 1),
                                     (dear, "vendor", 0), (None, "vendor", 0), (dear, "build", 0)]:
            self.assertEqual(len(self.scan(gem("Gem", 1), row, purpose=purpose)["gem_hits"]), listed,
                             (row, purpose))


    def test_vendor_skips_gems_better_than_the_variant_priced(self):
        row = ninja_gem(1, None, False, 1)
        for item in (gem("Gem", 17), gem("Gem", 1, 15)):
            self.assertEqual(self.scan(item, row, purpose="vendor")["gem_hits"], [])


class Currency(unittest.TestCase):
    ROWS = {"Chaos Orb": 1, "Divine Orb": 200.5, "Scroll of Wisdom": 0.04}

    def price(self, item):
        value = self.ROWS.get(item["typeLine"])
        return None if value is None else {"chaos_value": value}

    def test_stacks_add_up_and_min_price_is_for_the_total(self):
        out = scan_hits([currency("Chaos Orb", 3), currency("Divine Orb"), currency("Chaos Orb", 4),
                         currency("Scroll of Wisdom", 40)], 5, self.price)
        self.assertEqual(out["currency_hits"], [
            {"name": "Divine Orb", "count": 1, "price_each": 200.5, "price": 200.5},
            {"name": "Chaos Orb", "count": 7, "price_each": 1, "price": 7}])

    def test_each_name_looked_up_once(self):
        asked = []
        scan_hits([currency("Chaos Orb", 1)] * 5, 5, lambda i: asked.append(i["typeLine"]))
        self.assertEqual(asked, ["Chaos Orb"])

    def test_not_on_ninja_is_named(self):
        out = scan_hits([currency("Odd Orb", 9)], 5, self.price)
        self.assertEqual(out["unpriced_currency"], ["Odd Orb"])

    def test_never_in_vendor_or_build(self):
        items = [currency("Chaos Orb", 2), currency("Divine Orb", 2)]
        for purpose in ("vendor", "build"):
            self.assertEqual(scan_hits(items, 5, self.price, purpose)["currency_hits"], [])


class NinjaFailure(unittest.TestCase):
    def test_failed_request_is_not_repeated_for_every_name(self):
        calls = []

        def fail(*args, **kwargs):
            calls.append(1)
            raise OSError("down")

        real, saved = poe_pricer.urllib.request.urlopen, dict(poe_pricer._cache)
        poe_pricer.urllib.request.urlopen = fail
        poe_pricer._cache.clear()
        try:
            for _ in range(3):
                self.assertEqual(poe_pricer._fetch("http://x", "L", "Currency"), ([], []))
            self.assertEqual(len(calls), 1)
            # ...but it is tried again after a short while.
            key = ("http://x", "L", "Currency")
            poe_pricer._cache[key] = (poe_pricer._cache[key][0] - poe_pricer._NINJA_RETRY, [], [])
            poe_pricer._fetch("http://x", "L", "Currency")
            self.assertEqual(len(calls), 2)
        finally:
            poe_pricer.urllib.request.urlopen = real
            poe_pricer._cache.clear()
            poe_pricer._cache.update(saved)


if __name__ == "__main__":
    unittest.main()
