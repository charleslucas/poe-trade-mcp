# poe-trade-mcp

> **This product is not affiliated with or endorsed by Grinding Gear Games in any way.**

[![Follow on X](https://img.shields.io/badge/follow-%40boschzilla-black.svg?logo=x)](https://x.com/boschzilla)

A collection of MCP (Model Context Protocol) servers that expose Path of Exile game data, pricing, trade, stash management, character inspection, item filtering, and market analytics as tool-callable endpoints. Designed to be used by AI assistants (Claude, etc.) for PoE build planning, economy tracking, and in-game automation.

---

## Part of poe_mcp_suite

This server is part of [poe_mcp_suite](https://github.com/charleslucas/poe_mcp_suite) — a collection of MCP servers for Path of Exile designed to work together with Claude. See the suite repo for an overview of all available servers and tools.

---

## Architecture

The repo contains 9 Python modules. Six are standalone MCP servers, each with their own `Server` instance, `TOOLS` list, and `call_tool` handler. One (`poe_all.py`) acts as a **unified gateway** that dynamically imports all six sibling servers, collects their tool definitions, and re-registers everything onto a single combined MCP `Server`. Two more support the price database (`price_db.py`, `trend_watcher.py`). This means you can either run individual servers on their own ports, or run `poe_all.py` once to get every tool under one MCP connection.

### How poe_all.py bundles sub-servers

1. Iterates a registry of `(module_name, prefix)` tuples and uses `importlib.import_module()` to load each from this directory.
2. From each loaded module, reads the `TOOLS` list and extracts the `call_tool` request handler from the sub-server's `app.request_handlers`.
3. Stores a mapping of `tool_name -> (handler, original_name, prefix)` in `_tool_registry`.
4. The combined `@combined.call_tool()` handler dispatches incoming calls by constructing a synthetic `CallToolRequest` and forwarding it to the appropriate sub-server handler.

**Sub-server registry:**

| Module | Prefix | Standalone Port |
|--------|--------|-----------------|
| `poe_market` | poe-market | 8481 |
| `poe_stash` | poe-stash | 8482 |
| `poe_trade` | poe-trade | 8483 |
| `poe_char` | poe-char | 8485 |
| `poe_pricer` | poe-pricer | 8486 |
| `poe_filter` | poe-filter | 8487 |
| **poe_all** | **poe-trade-mcp** | **8490** |

> Path of Building tooling is **not** bundled here — use the separate `pob-mcp`
> server. Earlier versions of this repo referenced two external modules
> (`pob_vault_mcp`, and `server.py` for a "pob-brain"), which were never
> published and produced permanent load warnings.

---

## Modules

### poe_all.py

**What it does:** Unified MCP server that bundles all PoE and PoB tools into a single endpoint. No tools of its own -- it re-exports everything from the sub-servers.

**Entry point:**
```
python poe_all.py          # stdio mode (for .mcp.json)
python poe_all.py sse      # HTTPS SSE on port 8490
```

---

### poe_char.py

**What it does:** Live character data from the PoE API -- equipped gear, passive tree, PoB XML export, and Kinetic Fusillade breakpoint analysis.

#### Tools

| Tool | Description |
|------|-------------|
| **`get_character`** | Fetch equipped items and passive tree for a character. |
| **`get_character_pob`** | Fetch character data and return a complete Path of Building XML. |
| **`scan_stash_tabs`** | Scan all stash tabs whose name starts with `_` (or the ones in `tab_names`). Rares worth a trade lookup are flagged by score; uniques, gems and currency are priced live on poe.ninja. Optional `purpose` (prices / build / vendor) filters the result. |
| **`kf_check`** | Kinetic Fusillade breakpoint analysis via headless PoB. |

#### get_character

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `character_name` | string | config default | Character name to fetch |
| `include_mods` | boolean | true | Include implicit/explicit/crafted mods on each item |

**Returns:** JSON with `character` (name, class, level, league), `gear` (keyed by slot with name, base, ilvl, rarity, mods), and `passives` (node_count, mastery_count, node hashes, mastery effects).

#### get_character_pob

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `character_name` | string | config default | Character name to fetch |

**Returns:** Complete PoB XML string. Use with `load_build(xml=...)` on pob-brain.

#### scan_stash_tabs

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `min_price` | integer | 5 | Minimum chaos value for uniques, gems and currency (total per currency) to include (rares have no price and are not filtered by it) |
| `min_score` | number | 0 | Score a rare needs to be returned (0 = use `should_trade_check`). With `purpose: vendor`, rares below it are returned instead |
| `force` | boolean | true | Bypass stash cache and fetch fresh from API |
| `league` | string | POE_LEAGUE | League whose stash to use |
| `tab_names` | string[] | `_` tabs | Tabs to scan, by name (case-insensitive) |
| `purpose` | string | none | `prices`, `build` or `vendor`; see [Scan purposes](#scan-purposes) |
| `character_level` | integer | none | With `purpose: build`, only items needing at most this level |

**Returns:** JSON with `scanned_tabs`, `not_scanned` (only when GGG's rate limit stopped the scan early; see [Rate limits](#rate-limits)), `not_readable` (only when a Map or Unique Collection tab came back with no items: GGG's stash data leaves their contents out, so the tab may not be empty), `total_rares`, `total_uniques`, `total_gems`, `total_currency` (stacks), `rare_hits` (rares over the bar, highest score first: name, slot, score, required_level, breakdown), `unique_hits` (live poe.ninja price, matched to links: name, base, price, plus price_divine and links when poe.ninja gives them), `gem_hits` (name, level, quality, corrupted, price, and `priced_as`, the poe.ninja variant used), `currency_hits` (one entry per name with count, price_each and the total as price; includes essences, fossils, oils and other stackable currency), `unpriced_uniques`, `unpriced_gems` and `unpriced_currency` (names poe.ninja has no fitting price for), and `errors`. With a purpose, `purpose` is echoed and the `*_hits` lists hold what that purpose keeps; with `build`, unique hits also carry `slot` and `required_level`, and a unique poe.ninja doesn't list has no `price`.

#### Rate limits

Character and stash requests follow the limits GGG sends with every response (`X-Rate-Limit-*`). They run at the usual minimum interval while there is room and wait when a limit is nearly full. After a 429 they wait for `Retry-After` and try once more. If the wait would be over 60 seconds, or the second try is refused too, the tool stops and says how long to wait.

When that happens during a scan, `scan_stash_tabs` returns what it has read so far and names the remaining tabs in `not_scanned`. Pass those as `tab_names` later to finish.

#### Scan purposes

`scan_stash_tabs` and `price_tab` take the same optional `purpose`, decided by one shared filter (`scan_purpose.py`) so the two tools agree. With no purpose you get each tool's normal result.

| `purpose` | Keeps |
|-----------|-------|
| (none) | `scan_stash_tabs` returns rares over the bar, and uniques, gems and currency at or above `min_price`; `price_tab` returns rares scoring at least `min_score` |
| `prices` | Items worth selling: rares over the bar, uniques, gems and currency at or above `min_price` |
| `build` | Gear a character could wear: rares and uniques with a known slot, needing at most `character_level` when it is given. A shortlist only; use PoB (`compare_items` in pob-mcp) to see if one is an upgrade |
| `vendor` | The rest: rares under the bar, uniques and gems priced below `min_price`. Never put here: anything poe.ninja has no price for, rare jewels (not scored properly yet), currency, and gems better than the poe.ninja variant they were priced as |

The rare "bar" is `should_trade_check`. A non-zero `min_score` replaces it as the bar for `prices` and `vendor` in both tools. Gems and currency are only in `scan_stash_tabs`; `price_tab` lists rares.

#### kf_check

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| (none) | | | Uses configured character |

**Returns:** JSON with `status` (SAFE/TIGHT/JAMMED), `attack_rate_aps`, `max_effective_aps`, `headroom_aps`, `headroom_pct`, `skill_duration_s`, `reduced_duration_pct`, `projectile_count`, `full_dps`, `has_less_duration`, `has_window_of_opportunity`, and `recommendations` array.

**Notable:** Runs a Lua script inside headless PoB to extract KF-specific stats from `build.calcsTab.mainOutput`. Checks gem links for Less Duration Support and passive tree for Window of Opportunity.

---

### poe_filter.py

**What it does:** Read and edit PoE `.filter` files programmatically. Supports full PoE item filter syntax (Show/Hide/Continue blocks). Designed for NeverSink-style filters with comment metadata and `[[xxxx]]` section headers.

**Default filter path:** `~/Documents/My Games/Path of Exile/Starting.filter` — override with `POE_FILTER_PATH` env var

#### Tools

| Tool | Description |
|------|-------------|
| **`get_filter_info`** | Summary of filter: path, line count, block counts by type, section headers. |
| **`find_blocks`** | Search blocks by text (case-insensitive full-text match). |
| **`get_block`** | Get the full text of a block by its starting line number. |
| **`add_block`** | Insert a new block at a position (top/bottom/after_line:N/after_pattern:TEXT). |
| **`remove_block`** | Remove a block by its starting line number. |
| **`replace_block`** | Replace a block entirely with new text. |
| **`set_basetype_rule`** | Convenience: add a top-priority Show/Hide rule for specific BaseTypes. |

#### get_filter_info

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `filter_path` | string | DEFAULT_FILTER | Path to .filter file |

**Returns:** JSON with `path`, `total_lines`, `blocks` (counts by Show/Hide/Continue/total), `sections` (first 40 `[[xxxx]]` section headers with line numbers).

#### find_blocks

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `query` | string | *required* | Text to search for |
| `filter_path` | string | DEFAULT_FILTER | Path to .filter file |
| `limit` | integer | 20 | Max results |

**Returns:** JSON with `total_matches` and `blocks` array (line, end_line, type, comment, conditions, preview).

#### get_block

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `line` | integer | *required* | Starting line number (1-based) |
| `filter_path` | string | DEFAULT_FILTER | Path to .filter file |

**Returns:** JSON with `line`, `end_line`, `text`.

#### add_block

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `block_text` | string | *required* | Full block text to insert |
| `position` | string | "top" | Where to insert: `top`, `bottom`, `after_line:N`, `after_pattern:TEXT` |
| `filter_path` | string | DEFAULT_FILTER | Path to .filter file |

**Returns:** JSON with `ok`, `inserted_after_line`, `new_block`.

**Notable:** Validates blocks before insertion -- rejects empty blocks, blocks without conditions (would match ALL items), and blocks with literal `\n`/`\t` escape sequences instead of real whitespace.

#### remove_block

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `line` | integer | *required* | Starting line number (1-based) |
| `filter_path` | string | DEFAULT_FILTER | Path to .filter file |

**Returns:** JSON with `ok`, `removed_lines`, `removed_text`.

#### replace_block

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `line` | integer | *required* | Starting line number (1-based) |
| `new_block_text` | string | *required* | Replacement block text |
| `filter_path` | string | DEFAULT_FILTER | Path to .filter file |

**Returns:** JSON with `ok`, `replaced_lines`, `old`, `new`.

#### set_basetype_rule

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `action` | string | *required* | "Show" or "Hide" |
| `basetypes` | array[string] | *required* | List of BaseType strings |
| `exact_match` | boolean | true | Use `==` exact match operator |
| `comment` | string | auto-generated | Comment on block header |
| `extra_conditions` | string | "" | Additional condition lines |
| `filter_path` | string | DEFAULT_FILTER | Path to .filter file |

**Returns:** Same as `add_block` or `replace_block` (replaces existing Bosch overrides for the same basetypes).

**Notable:** Inserts into the `[[0100]]` override section for highest priority. If a "Bosch" tagged override already exists for the same basetype, it replaces it instead of duplicating.

---

### poe_market.py

**What it does:** Exposes the local `price_history.db` SQLite database (populated by an external `trend_watcher.py` process that scrapes poe.ninja) via MCP. Provides price lookups, history, trend analysis (risers/fallers/movers), and database status.

#### Tools

| Tool | Description |
|------|-------------|
| **`get_price`** | Get the latest price for a specific item (exact match, case-insensitive). |
| **`get_price_history`** | Get all price snapshots for an item over time. |
| **`search_items`** | Search items by name substring. |
| **`get_risers`** | Items with the biggest positive price increase (% change). |
| **`get_fallers`** | Items with the biggest negative price drop (% change). |
| **`get_movers`** | Items with the biggest absolute price movement (volatile items). |
| **`snapshot_status`** | Database info: total snapshots, latest/oldest fetch time, items tracked. |

#### get_price

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `name` | string | *required* | Item name (exact match, case-insensitive) |

**Returns:** JSON with `name`, `chaos_value`, `category`, and other fields from `price_db.search_items()`.

#### get_price_history

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `name` | string | *required* | Item name (exact match, falls back to fuzzy) |

**Returns:** Array of price snapshot records over time.

#### search_items

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `query` | string | *required* | Search term (substring match) |
| `limit` | integer | 20 | Max results |

**Returns:** Array of items with latest prices.

#### get_risers

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `min_snapshots` | integer | 3 | Minimum price snapshots required for reliable trends |
| `limit` | integer | 25 | Max results |
| `min_price` | number | 0 | Minimum current chaos price (filters out junk) |

**Returns:** Array of items sorted by % price increase.

#### get_fallers

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `min_snapshots` | integer | 3 | Minimum snapshots required |
| `limit` | integer | 25 | Max results |

**Returns:** Array of items sorted by % price decrease.

#### get_movers

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `min_snapshots` | integer | 3 | Minimum snapshots required |
| `limit` | integer | 25 | Max results |

**Returns:** Array of items sorted by absolute price movement.

#### snapshot_status

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| (none) | | | |

**Returns:** JSON with `total_snapshots`, `latest_fetch`, `oldest_fetch`, `items_tracked`.

---

### poe_pricer.py

**What it does:** Local item pricing engine with zero network calls. Magic/rare items are scored using the `rare_scorer` algorithm. Uniques, gems, currency, and divination cards are looked up from the local poe.ninja snapshot database. Reloads the scorer module from source on every call so edits take effect immediately.

#### Tools

| Tool | Description |
|------|-------------|
| **`price_item`** | Price a single item from a PoE API dict or clipboard text. |
| **`price_items`** | Batch-price an array of PoE API item dicts. |
| **`ninja_lookup`** | Look up poe.ninja price by name (exact or fuzzy). |

#### price_item

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `item_dict` | object | -- | PoE API item dict (frameType, typeLine, explicitMods, etc.) |
| `item_text` | string | -- | Raw clipboard text from PoE (Ctrl+C format) |

Provide one of `item_dict` or `item_text`. Optional `include_minion_mods` (default true) as for `score_rare`.

**Returns (algo method):** JSON with `name`, `ilvl`, `rarity`, `method` ("algo"), `category`, `price_estimate` (always 0: the scorer does not estimate prices), `total_score`, `should_trade_check`, `required_level`, `good_mods`, `junk_mods`, `breakdown`. If fractured: also `fractured`.

**Returns (ninja_db method):** JSON with `name`, `ilvl`, `rarity`, `method` ("ninja_db"), `category`, `price_estimate`.

**Returns (not found):** JSON with `method` ("not_found"), `price_estimate` (null), `note`.

#### price_items

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `items` | array[object] | *required* | Array of PoE API item dicts |
| `min_price` | number | 0 | Only include items at or above this price |
| `include_unpriced` | boolean | false | Include items that couldn't be priced |
| `include_minion_mods` | boolean | true | Score minion mods (minion damage/life/speed, +minion gem levels); false scores them 0 |

**Returns:** JSON with `total_items`, `priced_count`, `total_value_chaos`, `items` (sorted by price descending), and optionally `should_trade_check` (names of every magic/rare item worth verifying on trade, including ones `min_price` filtered out).

#### ninja_lookup

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `name` | string | *required* | Item name (partial match supported) |

**Returns (exact):** JSON with `name`, `price_chaos`, `category`, `match` ("exact").

**Returns (fuzzy):** JSON with `query`, `match` ("fuzzy"), `results` array of `{name, price_chaos, category}`.

---

### poe_stash.py

**What it does:** Stash tab access with caching, item search, rare scoring, and tab pricing. Uses a 5-minute cache via `StashCache` to avoid excessive API calls.

#### Tools

| Tool | Description |
|------|-------------|
| **`get_tab`** | Get all items from a stash tab by name or index. |
| **`list_tabs`** | List all stash tab names and indices. |
| **`score_rare`** | Score a rare item from PoE clipboard text. |
| **`price_tab`** | Score all rare items in a stash tab and flag the ones worth a trade check. |
| **`find_items`** | Search stash tabs for items by name, base type, or mod text. |
| **`cache_status`** | Show cache freshness for stash tabs. |

#### get_tab

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `tab_name` | string | -- | Tab name (case-insensitive) |
| `tab_index` | integer | -- | Tab index (0-based) |
| `force` | boolean | false | Force refresh, bypassing cache |

Provide one of `tab_name` or `tab_index`.

**Returns:** JSON with `count` and `items` array. Each item includes `name`, `baseType`, `rarity`, `ilvl`, `category`, `mods`, `implicitMods`, `craftedMods`, `enchantMods`, `sockets`, `requirements`, and grid position (`x`, `y`, `w`, `h`) if present.

#### list_tabs

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `force` | boolean | false | Force refresh tab list |

**Returns:** Array of `{index, name, type}` for each tab.

#### score_rare

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `item_text` | string | *required* | Raw item text from PoE (Ctrl+C) |
| `include_minion_mods` | boolean | true | Score minion mods (minion damage/life/speed, +minion gem levels); false scores them 0 |

**Returns:** JSON with `name`, `category`, `ilvl`, `required_level`, `price_estimate` (always 0), `total_score`, `should_trade_check`, `affix_count`, `good_mods`, `junk_mods`, `breakdown`.

#### price_tab

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `tab_name` | string | -- | Tab name (case-insensitive) |
| `tab_index` | integer | -- | Tab index (0-based) |
| `min_score` | number | 0 | Only list rares scoring at least this much (0 = every rare). With `purpose` prices/vendor it is the bar between them (0 = use `should_trade_check`) |
| `purpose` | string | none | `prices`, `build` or `vendor`; see [Scan purposes](#scan-purposes) |
| `character_level` | integer | none | With `purpose: build`, only rares needing at most this level |
| `include_minion_mods` | boolean | true | Score minion mods (minion damage/life/speed, +minion gem levels); false scores them 0 |
| `force` | boolean | false | Force refresh stash data |

**Returns:** JSON with `total_rares`, `listed`, `trade_check_count`, `items` (sorted by score descending, each with name, category, ilvl, required_level, score, should_trade_check, good_mods, junk_mods, breakdown). The score is triage, not a price.

**Notable:** Reads directly from disk cache rather than hitting the API. Requires a prior `get_tab` or `list_tabs` call to populate the cache.

#### find_items

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `query` | string | *required* | Search term (matches name, base type, or mod text) |
| `tab_name` | string | -- | Search only this tab (searches first 10 tabs if omitted) |
| `force` | boolean | false | Force refresh |

**Returns:** JSON with `matches` count and `items` array. Rare items include `price_estimate` and `score`.

#### cache_status

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| (none) | | | |

**Returns:** JSON with `league` and `tabs` array (index, name, cached, age_seconds, fresh). Shows first 15 tabs.

---

### poe_trade.py

**What it does:** Search and fetch from the official `pathofexile.com/api/trade`. General-purpose trade API wrapper supporting any item type. Always enforces priced/instant-buyout listings (`sale_type: priced`). Includes automatic retry with backoff on HTTP 429 rate limits.

#### Tools

| Tool | Description |
|------|-------------|
| **`search_trade`** | Search the PoE trade site with stat/category/price filters. |
| **`get_stat_ids`** | Search for trade stat filter IDs by keyword. |
| **`search_by_item_mods`** | Search trade by human-readable mod text (no stat IDs needed). |
| **`fetch_listing`** | Fetch detailed info for specific listing IDs from a previous search. |

#### search_trade

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `league` | string | POE_LEAGUE (Covens) | League name |
| `category` | string | -- | Item category (e.g., "weapon.wand", "armour.body", "accessory.ring") |
| `rarity` | string | "any" | "nonunique", "unique", or "any" |
| `name` | string | -- | Item name (for uniques) |
| `base_type` | string | -- | Base type filter (e.g., "Opal Wand") |
| `stats` | array | -- | Stat filters, each `{id, min, max}` |
| `min_price` | number | -- | Minimum price in chaos |
| `max_price` | number | -- | Maximum price in chaos |
| `max_level` | integer | -- | Maximum level requirement |
| `instant_buyout` | boolean | true (when max_price set) | Only show priced listings |
| `online_only` | boolean | true | Only show online sellers |
| `account` | string | -- | Filter by seller account name |
| `min_links` | number | -- | Minimum linked sockets |
| `limit` | integer | 10 | Max results (capped at 20) |

**Returns:** JSON with `total`, `showing`, `trade_url` (clickable link to results on trade site), `query_id`, and `results` array. Each result includes `id`, `name`, `base_type`, `ilvl`, `price_amount`, `price_currency`, `account`, `implicit_mods`, `explicit_mods`, `crafted_mods`, `corrupted`, `level_req`, `sockets`.

#### get_stat_ids

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `query` | string | *required* | Keyword to search (e.g., "attack speed", "fire resistance") |
| `limit` | integer | 10 | Max results |

**Returns:** Array of `{id, text, type}` for matching stat filter IDs.

#### search_by_item_mods

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `mods` | array | -- | List of `{text, is_local?, min_pct?}` objects. `min_pct` defaults to 0.7 (70% of rolled value). |
| `item_category` | string | -- | Trade category (e.g., "weapon.wand") |
| `unique_name` | string | -- | For uniques: search by name instead of mods |
| `league` | string | POE_LEAGUE (Covens) | League name |
| `limit` | integer | 10 | Max results |

**Returns:** Same format as `search_trade`.

**Notable:** Converts human-readable mod text to stat IDs automatically using a pattern-matching index built from the trade stats API. Normalizes numbers to `#` placeholders for fuzzy matching. Handles local weapon mods (e.g., "increased Physical Damage (local)") separately.

#### fetch_listing

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `query_id` | string | *required* | Query ID from a previous search result |
| `listing_ids` | string | *required* | Comma-separated listing IDs (max 10) |

**Returns:** Array of parsed listing objects.

---

## Dependencies

### Shared Utilities

| Module | Location | Purpose |
|--------|----------|---------|
| `mcp_server_utils.py` | this repo | Shared `run_server()` function that handles stdio vs SSE mode selection based on CLI args |

### Included Libraries

These modules live directly in this repo:

| Module | Purpose |
|--------|---------|
| `poe_lib.py` | `PoeApi` HTTP client for the PoE character-window API (POESESSID cookie auth), `load_config()` reading credentials from `POE_SESSION_ID` / `POE_ACCOUNT_NAME` env vars or `config.json`. `build_pob_xml` and `PobAnalyzer` are stubs — use pob-mcp's `lua_import_character` instead. |
| `stash_cache.py` | `StashCache` class — 5-minute disk cache at `~/.cache/poe-trade-mcp/{league}/` for stash tab data. |
| `rare_scorer.py` | `score_item()`, `score_item_text()`, `classify_item()` — mod triage scorer. Scores items by matching PoE API mod text strings against weighted rules for life, resistances, crit, speed, and damage. Does not produce price estimates; use the trade API for those. |

### Price Database

| Module | Location | Purpose |
|--------|----------|---------|
| `price_db.py` | this repo | SQLite interface for `price_history.db` (schema, snapshots, queries) |
| `trend_watcher.py` | this repo | Collector that writes poe.ninja snapshots into that database |

`price_db.py` creates `price_history.db` next to itself on first write; override
the path with `POE_PRICE_DB`. Nothing is stored until you run the watcher:

```
python trend_watcher.py --league Covens              # all categories (~35 requests, ~1 min)
python trend_watcher.py --league Covens --types Currency,Scarab
python trend_watcher.py --league Covens --quiet      # JSON summary only
```

Schedule it (Task Scheduler / cron) if you want risers and fallers to mean
something — trend analysis needs at least three snapshots per item.

### Path of Building

Path of Building integration is provided by the separate **`pob-mcp`** server,
not by a module in this repo.

---

## Setup

### Prerequisites

- Python 3.10+
- Install Python dependencies:

```bash
pip install -r requirements.txt
```

- Credentials are read from env vars (set in `.mcp.json`) — no `config.json` required:

| Env var | Required | Description |
|---------|----------|-------------|
| `POE_SESSION_ID` | Yes | Your `POESESSID` cookie value |
| `POE_ACCOUNT_NAME` | Yes | Account name with or without discriminator (e.g. `Account#1234`) |
| `POE_LEAGUE` | Yes | Current league name (e.g. `Mirage`) — used by stash tools |
| `POE_CONTACT_EMAIL` | Yes | Your email — included in the API `User-Agent` as required by GGG |
| `POE_CHARACTER_NAME` | No | Default character for `get_character` calls |
| `POE_CLIENT_ID` | No | Developer app client_id for OAuth upgrade (register at pathofexile.com/developer). When set and tokens are saved via `poe_auth`, stash calls use the newer api.pathofexile.com endpoints. POESESSID is always used as fallback. |
| `POE_FILTER_PATH` | No | Path to your `.filter` file (poe_filter tools) |

Optionally, a `config.json` in this directory can supply the same keys (`poesessid`, `account`, `character`) as a fallback — env vars always take precedence.

### Running Individual Servers

Each module can run standalone:

```bash
python poe_market.py       # stdio mode
python poe_market.py sse   # SSE mode on its assigned port
```

### Running the Combined Server

```bash
python poe_all.py           # stdio mode — all tools under one connection
python poe_all.py sse       # SSE mode on port 8490
```

---

## MCP Registration

Add to your `.mcp.json` (or Claude Desktop config) as a single entry using the combined server:

```json
{
    "mcpServers": {
        "poe-trade-mcp": {
            "command": "python",
            "args": ["/path/to/poe-trade-mcp/poe_all.py"],
            "env": {
                "POE_FILTER_PATH": "/path/to/Your.filter",
                "POE_CONFIG_PATH": "/path/to/poe_monitor/config.json"
            }
        }
    }
}
```

Or register individual servers separately:

```json
{
    "mcpServers": {
        "poe-market": {
            "command": "python",
            "args": ["/path/to/poe-trade-mcp/poe_market.py"]
        },
        "poe-stash": {
            "command": "python",
            "args": ["/path/to/poe-trade-mcp/poe_stash.py"]
        },
        "poe-trade": {
            "command": "python",
            "args": ["/path/to/poe-trade-mcp/poe_trade.py"]
        },
        "poe-char": {
            "command": "python",
            "args": ["/path/to/poe-trade-mcp/poe_char.py"]
        },
        "poe-pricer": {
            "command": "python",
            "args": ["/path/to/poe-trade-mcp/poe_pricer.py"]
        },
        "poe-filter": {
            "command": "python",
            "args": ["/path/to/poe-trade-mcp/poe_filter.py"]
        }
    }
}
```
