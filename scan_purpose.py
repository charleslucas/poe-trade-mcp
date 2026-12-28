"""The `purpose` filter shared by scan_stash_tabs and price_tab.

A stash scan is done for different reasons. `purpose` picks which scanned items
come back; both tools call keep() so the two can't drift apart. With no purpose
every tool behaves exactly as it did before.

  prices  items worth selling: rares over the bar, uniques, gems and currency
          at or above min_price
  build   gear a character could wear: rares and uniques with a known slot,
          needing at most character_level when that is given. This only
          shortlists; whether one is an upgrade is a job for PoB.
  vendor  what is left: rares under the bar, uniques and gems priced below
          min_price. Never here: anything poe.ninja has no price for, rare jewels
          (the gear scorer misses much of what makes them good), currency (a
          small stack is still worth keeping), and gems with a higher level or
          quality than the poe.ninja variant they were priced as.

Gems and currency are only in scan_stash_tabs; price_tab lists rares.
"""

PURPOSES = ("prices", "build", "vendor")

PURPOSE_SCHEMA = {
    "type": "string",
    "enum": list(PURPOSES),
    "description": (
        "What the scan is for. prices: items worth selling. build: gear with a known slot, "
        "needing at most character_level when given. vendor: low score or low price. "
        "Omit for the tool's normal result."
    ),
}

CHARACTER_LEVEL_SCHEMA = {
    "type": "integer",
    "description": "With purpose build: only items whose level requirement is at most this. Ignored otherwise.",
}


def parse_purpose(value) -> str | None:
    """Normalise a purpose argument. Empty means none; anything unknown raises ValueError."""
    if value is None or str(value).strip() == "":
        return None
    p = str(value).strip().lower()
    if p not in PURPOSES:
        raise ValueError(f"purpose must be one of {', '.join(PURPOSES)} (got {value!r})")
    return p


def rare_worth(result, min_score: float = 0) -> bool | None:
    """Whether a scored rare is worth selling, for keep()'s worth_selling.

    The bar is min_score when it is set, otherwise should_trade_check. A rare
    jewel under the bar is None (can't tell), because the scorer is built for gear.
    """
    if (result.total_score >= min_score) if min_score else result.should_trade_check:
        return True
    # By name, not category: classify_item files eye jewels under Amulet.
    return None if "jewel" in result.name.lower() else False


def keep(purpose: str | None, *, worth_selling: bool | None, slot: str,
         required_level: int, character_level: int | None = None) -> bool:
    """Whether an item belongs in the result for `purpose`.

    worth_selling: True or False when the tool could judge it, None when it
    couldn't (a unique poe.ninja doesn't list, a low-scoring jewel). slot: the rare_scorer category,
    "Unknown" when the base isn't wearable gear.
    """
    if purpose is None:
        return True
    if purpose == "prices":
        return worth_selling is True
    if purpose == "vendor":
        return worth_selling is False
    if purpose == "build":
        if not slot or slot == "Unknown":
            return False
        return character_level is None or (required_level or 0) <= character_level
    raise ValueError(f"unknown purpose {purpose!r}")
