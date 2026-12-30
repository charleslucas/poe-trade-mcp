"""poe-char MCP Server — live character data, stash price scan, KF breakpoint check.

Tools:
  get_character     — fetch equipped items + passives from the PoE API
  scan_stash_tabs   — scan _-prefix stash tabs: flag rares for trade, price uniques
  kf_check          — KF breakpoint analysis via headless PoB

Version: 1.0
"""
import asyncio
import json
import os
import sys
from pathlib import Path

# Known inventory slot IDs — any ID not in this set will trigger a warning
_KNOWN_INVENTORY_IDS = {
    "Weapon", "Offhand", "Weapon2", "Offhand2",
    "Helm", "BodyArmour", "Gloves", "Boots",
    "Amulet", "Belt",
    "Ring", "Ring2", "Ring3",
    "Flask",
    "MainInventory",
}

# Ensure this server's own directory is on the path so sibling modules are found
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from poe_lib import PoeApi, load_config, build_pob_xml, PobAnalyzer
from rate_limit import RateLimitError
from stash_cache import StashCache, select_scan_tabs
from rare_scorer import score_item, classify_item, _required_level
from scan_purpose import keep, parse_purpose, PURPOSE_SCHEMA, CHARACTER_LEVEL_SCHEMA
from poe_pricer import _best_ninja_price, _item_traits

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

app    = Server("poe-char")
_api   = None
_league = None
_last_sessid = None


# ── helpers ──────────────────────────────────────────────────────────────────

def _init():
    global _api, _league, _last_sessid
    config  = load_config()
    sessid  = config["poesessid"]
    if _api is not None and sessid == _last_sessid:
        return
    _last_sessid = sessid
    _api    = PoeApi(sessid, config["account"], config.get("character", ""),
                    config.get("contact_email", ""), config.get("client_id", ""))
    _league = os.environ.get("POE_LEAGUE") or config.get("league", "Standard")


def _ninja_unique_price(item: dict, league: str) -> dict | None:
    """poe.ninja price for a unique, matched to its links (same path as price_items)."""
    name = item.get("name", "").strip('"').strip() or item.get("typeLine", "")
    return _best_ninja_price(name, league, _item_traits(item))


def scan_hits(items: list[dict], min_price: float, price_unique,
              purpose: str | None = None, character_level: int | None = None) -> dict:
    """Sort scanned stash items into rares worth a trade lookup and priced uniques.

    Rares have no chaos price (the scorer is triage), so they are kept when
    should_trade_check is set, highest score first; min_price does not apply.
    Uniques are priced by `price_unique(item)` (poe.ninja); those at or above
    min_price are kept, dearest first. Uniques poe.ninja doesn't list are named
    in unpriced_uniques rather than dropped silently.

    `purpose` (see scan_purpose.py) swaps that rule for the shared filter:
    prices keeps the same items as no purpose, vendor keeps the rest, build keeps
    wearable rares and uniques needing at most `character_level`.
    """
    rare_hits, unique_hits, unpriced = [], [], []
    for item in items:
        rarity = item.get("rarity", "").lower()
        if rarity == "rare":
            r = score_item(item)
            if not r:
                continue
            wanted = r.should_trade_check if purpose is None else keep(
                purpose, worth_selling=r.should_trade_check, slot=r.category,
                required_level=r.required_level, character_level=character_level)
            if wanted:
                rare_hits.append({
                    "name":           r.name,
                    "slot":           r.category,
                    "score":          r.total_score,
                    "required_level": r.required_level,
                    "breakdown":      r.breakdown,
                })
        elif rarity == "unique":
            uname = item.get("name", "").strip('"')
            base  = item.get("typeLine", "")
            ninja = price_unique(item)
            if not ninja:
                unpriced.append(uname or base)
            worth = None if not ninja else ninja["chaos_value"] >= min_price
            if purpose is None:
                wanted = worth is True
            else:
                wanted = keep(purpose, worth_selling=worth, slot=classify_item(base),
                              required_level=_required_level(item),
                              character_level=character_level)
            if not wanted:
                continue
            hit = {"name": uname, "base": base}
            if ninja:
                hit["price"] = ninja["chaos_value"]
                if ninja.get("divine_value"):
                    hit["price_divine"] = ninja["divine_value"]
                if ninja.get("links"):
                    hit["links"] = ninja["links"]
            if purpose == "build":
                hit["slot"] = classify_item(base)
                hit["required_level"] = _required_level(item)
            unique_hits.append(hit)
    rare_hits.sort(key=lambda x: x["score"], reverse=True)
    unique_hits.sort(key=lambda x: x.get("price") or 0, reverse=True)
    return {"rare_hits": rare_hits, "unique_hits": unique_hits, "unpriced_uniques": unpriced}


def _slot_name(inv_id: str) -> str:
    return {
        "Weapon": "Weapon 1", "Offhand": "Weapon 2",
        "Weapon2": "Weapon 2 Swap", "Offhand2": "Offhand 2 Swap",
        "Helm": "Helmet", "BodyArmour": "Body Armour",
        "Ring": "Ring 1", "Ring2": "Ring 2", "Ring3": "Ring 3",
        "Gloves": "Gloves", "Boots": "Boots",
        "Amulet": "Amulet", "Belt": "Belt",
    }.get(inv_id, inv_id)


# GGG gem "colour" = the gem's natural attribute colour (S/D/I -> R/G/B). It is
# ABSENT for white/colourless gems (no attribute requirement, e.g. Convocation,
# Portal) and for jewels — which is exactly how we detect "fits any socket".
_GEM_COLOR_MAP = {"S": "R", "D": "G", "I": "B"}


def _gem_summary(gem: dict) -> dict:
    """Compact descriptor for a GGG-API socketedItem (skill/support gem or jewel).

    ``natural_color`` is the gem's own colour (R/G/B), or "W" when the API reports
    no colour — i.e. a white/colourless gem that fits any socket. This is the
    gem's NATURAL colour, not the socket it sits in (verified: a white gem in a
    red socket returns no colour, so the field tracks the gem, not the socket).
    """
    name = (gem.get("typeLine") or gem.get("name") or "").strip('"') or "?"
    level, quality = None, "+0%"
    for prop in gem.get("properties", []):
        pname = prop.get("name")
        vals = prop.get("values") or []
        if not vals:
            continue
        if pname == "Level":
            level = str(vals[0][0]).split()[0]      # "18" (drop any " (Max)")
        elif pname == "Quality":
            quality = str(vals[0][0])                # "+7%"
    return {
        "name": name,
        "support": bool(gem.get("support")),
        "level": level,
        "quality": quality,
        "natural_color": _GEM_COLOR_MAP.get(gem.get("colour", ""), "W"),
    }


# ── tool definitions ──────────────────────────────────────────────────────────

TOOLS = [
    Tool(
        name="get_character",
        description=(
            "Fetch live gear and passive tree for the configured character from the PoE API. "
            "Returns equipped items (slot, name, base, mods, ilvl) and passive summary "
            "(allocated node count, keystones, mastery count)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "character_name": {
                    "type": "string",
                    "description": "Character name to fetch (default: from config.json).",
                },
                "include_mods": {
                    "type": "boolean",
                    "description": "Include explicit/implicit mods on each item (default true).",
                },
            },
        },
    ),
    Tool(
        name="get_socketed_gems",
        description=(
            "Fetch the EXACT socket layout and gem placement for a character's equipped "
            "items from the PoE API — the authoritative binding that Path of Building "
            "discards on import. For each socketed item: the socket colours (R/G/B/W, "
            "A=abyssal) and link groups, and which gem sits in each socket (level, "
            "quality, support flag, gem_color and off_color for gems in coloured "
            "sockets), plus empty sockets and their colours. White/colourless gems "
            "(gem_color 'W', e.g. Convocation) fit any socket and are never off-colour. "
            "Use for gem-to-socket mapping, empty-socket colour, off-colour detection, "
            "and socket-aware gear decisions."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "character_name": {
                    "type": "string",
                    "description": "Character name to fetch (default: from config.json).",
                },
            },
        },
    ),
    Tool(
        name="scan_stash_tabs",
        description=(
            "Price stash tabs: the ones named in tab_names, or by default every tab whose name starts with '_'. "
            "Rares are scored via rare_scorer and returned when should_trade_check is set (worth a trade "
            "lookup), highest score first; the score is triage, not a price. Uniques are priced live on "
            "poe.ninja (matched to their links) and returned at or above min_price chaos (default 5); "
            "uniques poe.ninja doesn't list are named in unpriced_uniques. "
            "Optional purpose (prices, build, vendor) filters the result with the same rule as price_tab. "
            "If GGG's rate limit stops the scan early, the tabs still to do are named in not_scanned; "
            "wait the time given in errors, then pass them as tab_names."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "min_price": {
                    "type": "integer",
                    "description": "Minimum chaos value for uniques to include (default 5). Rares have no price and are not filtered by it.",
                },
                "force": {
                    "type": "boolean",
                    "description": "Bypass stash cache and fetch fresh from API (default true).",
                },
                "league": {
                    "type": "string",
                    "description": "League whose stash to use, e.g. Standard (default: POE_LEAGUE).",
                },
                "tab_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tabs to scan, by name (case-insensitive), e.g. [\"Temp\"]. Default: every tab whose name starts with '_'. Names that match no tab are listed in errors.",
                },
                "purpose": PURPOSE_SCHEMA,
                "character_level": CHARACTER_LEVEL_SCHEMA,
            },
        },
    ),
    Tool(
        name="get_character_pob",
        description=(
            "Fetch live character data from the PoE API and return a full PoB XML build. "
            "Use this to load a character into pob-brain via load_build(xml=...). "
            "Returns the complete Path of Building XML text."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "character_name": {
                    "type": "string",
                    "description": "Character name to fetch (default: from config.json).",
                },
            },
        },
    ),
    Tool(
        name="kf_check",
        description=(
            "Run Kinetic Fusillade breakpoint analysis via headless Path of Building. "
            "Checks attack rate vs max effective APS, duration mod, projectile count, "
            "headroom, and whether Less Duration / Window of Opportunity are present. "
            "Returns structured JSON with status (SAFE/TIGHT/JAMMED) and recommendations."
        ),
        inputSchema={"type": "object", "properties": {}},
    ),
]


@app.list_tools()
async def list_tools():
    return TOOLS


# ── tool implementations ──────────────────────────────────────────────────────

KF_LUA = """
local output = build.calcsTab.mainOutput
local result = {
    attackRate            = output.Speed or 0,
    maxEffectiveAPS       = output.KineticFusilladeMaxEffectiveAPS or 0,
    avgMoreMult           = output.KineticFusilladeAvgMoreMult or 0,
    duration              = output.Duration or 0,
    durationMod           = output.DurationMod or 1,
    projectileCount       = output.ProjectileCount or 1,
    fullDPS               = output.FullDPS or 0,
    totemPlacementSpeed   = output.TotemPlacementSpeed or 0,
    totemDuration         = output.TotemDuration or 0,
}
local hasWoO = false
for id, node in pairs(build.spec.allocNodes) do
    if node.dn == "Window of Opportunity" then hasWoO = true; break end
end
result.hasWindowOfOpportunity = hasWoO
local hasLessDur, lessDurLevel, lessDurQuality = false, 0, 0
local mainGroup = build.skillsTab.socketGroupList[build.mainSocketGroup]
if mainGroup then
    for _, gem in ipairs(mainGroup.gemList) do
        local n = (gem.nameSpec or ""):lower()
        if n:find("less duration") then
            hasLessDur = true
            lessDurLevel   = gem.level or 1
            lessDurQuality = gem.quality or 0
            break
        end
    end
end
result.hasLessDuration = hasLessDur
result.lessDurLevel    = lessDurLevel
result.lessDurQuality  = lessDurQuality
return result
"""


@app.call_tool()
async def call_tool(name: str, arguments: dict):
    try:
        _init()

        # ── get_character ────────────────────────────────────────────────────
        if name == "get_character":
            include_mods   = arguments.get("include_mods", True)
            character_name = arguments.get("character_name")
            if character_name:
                config = load_config()
                api = PoeApi(config["poesessid"], config["account"], character_name)
            else:
                api = _api
            items_data   = api.get_items()
            passives     = api.get_passives()
            char         = items_data.get("character", {})

            gear = {}
            for item in items_data.get("items", []):
                inv = item.get("inventoryId", "")
                if inv == "MainInventory":
                    continue
                # Flasks all share inventoryId "Flask"; slot is determined by x position
                if inv == "Flask":
                    slot = f"Flask {item.get('x', 0) + 1}"
                else:
                    if inv not in _KNOWN_INVENTORY_IDS:
                        print(f"[poe-char] WARNING: unknown inventoryId '{inv}' "
                              f"(item: {item.get('typeLine','?')}) — included as-is, "
                              f"update _KNOWN_INVENTORY_IDS if this is a new slot type",
                              file=sys.stderr)
                    slot = _slot_name(inv)
                entry = {
                    "name":  item.get("name", "").strip('"') or item.get("typeLine", ""),
                    "base":  item.get("typeLine", ""),
                    "ilvl":  item.get("ilvl", 0),
                    "rarity": {0:"Normal",1:"Magic",2:"Rare",3:"Unique"}.get(
                        item.get("frameType", 0), "?"),
                }
                if include_mods:
                    entry["implicit_mods"] = item.get("implicitMods", [])
                    entry["explicit_mods"] = item.get("explicitMods", [])
                    entry["crafted_mods"]  = item.get("craftedMods", [])
                gear[slot] = entry

            hashes   = passives.get("hashes", [])
            masteries = passives.get("mastery_effects", {})
            # Identify keystones (type == "Keystone" not easily available here,
            # so we pull names from items_data passives endpoint)
            result = {
                "character": {
                    "name":  char.get("name"),
                    "class": char.get("class"),
                    "level": char.get("level"),
                    "league": char.get("league"),
                },
                "gear": gear,
                "passives": {
                    "node_count":   len(hashes),
                    "mastery_count": len(masteries),
                    "nodes": hashes,
                    "mastery_effects": masteries,
                },
            }
            return [TextContent(type="text", text=json.dumps(result, indent=2))]

        # ── get_socketed_gems ──────────────────────────────────────────────
        elif name == "get_socketed_gems":
            character_name = arguments.get("character_name")
            if character_name:
                config = load_config()
                api = PoeApi(config["poesessid"], config["account"], character_name)
            else:
                api = _api
            items_data = api.get_items()

            out_items = []
            for item in items_data.get("items", []):
                inv = item.get("inventoryId", "")
                if inv in ("MainInventory", "Flask"):
                    continue
                sockets = item.get("sockets", [])
                if not sockets:
                    continue

                gem_by_socket = {}
                for g in item.get("socketedItems", []):
                    si = g.get("socket")
                    if si is not None:
                        gem_by_socket[si] = _gem_summary(g)

                socket_list = []
                for idx, s in enumerate(sockets):
                    color = s.get("sColour", "?")
                    gem = gem_by_socket.get(idx)
                    entry = {
                        "index": idx,
                        "color": color,
                        "group": s.get("group", 0),
                        "gem": gem["name"] if gem else None,
                    }
                    if gem:
                        entry["support"] = gem["support"]
                        if gem.get("level") is not None:
                            entry["level"] = gem["level"]
                        entry["quality"] = gem["quality"]
                        # Off-colour only applies to R/G/B sockets. A white gem
                        # (natural_color "W") fits any socket; W/A sockets take anything.
                        if color in ("R", "G", "B"):
                            nat = gem["natural_color"]
                            entry["gem_color"] = nat
                            entry["off_color"] = nat not in (color, "W")
                    socket_list.append(entry)

                # Link groups, preserving socket order.
                groups = {}
                for s in sockets:
                    groups.setdefault(s.get("group", 0), []).append(s.get("sColour", "?"))
                layout = " ".join("-".join(v) for v in groups.values())

                out_items.append({
                    "slot": _slot_name(inv),
                    "name": (item.get("name", "").strip('"') or item.get("typeLine", "")),
                    "base": item.get("typeLine", ""),
                    "layout": layout,
                    "total_sockets": len(sockets),
                    "max_link": max((len(v) for v in groups.values()), default=0),
                    "empty_sockets": sum(1 for e in socket_list if e["gem"] is None),
                    "off_color_count": sum(1 for e in socket_list if e.get("off_color")),
                    "sockets": socket_list,
                })

            return [TextContent(type="text", text=json.dumps({"items": out_items}, indent=2))]

        # ── get_character_pob ──────────────────────────────────────────────
        elif name == "get_character_pob":
            character_name = arguments.get("character_name")
            if character_name:
                config = load_config()
                api = PoeApi(config["poesessid"], config["account"], character_name)
            else:
                api = _api
            items_data    = api.get_items()
            passives_data = api.get_passives()
            char          = items_data.get("character", {})

            config  = load_config()
            bandit  = config.get("bandit", "None")
            pen_str = config.get("res_penalty", "Act 10 (-60%)")
            res_pen = -60 if "(-60%)" in pen_str else (-30 if "(-30%)" in pen_str else 0)

            xml = build_pob_xml(items_data, passives_data, bandit=bandit, res_penalty=res_pen)
            return [TextContent(type="text", text=xml)]

        # ── scan_stash_tabs ──────────────────────────────────────────────────
        elif name == "scan_stash_tabs":
            min_price = arguments.get("min_price", 5)
            purpose   = parse_purpose(arguments.get("purpose"))
            character_level = arguments.get("character_level")
            force     = arguments.get("force", True)
            league    = arguments.get("league") or _league
            cache     = StashCache(_api, league)

            all_tabs            = cache.get_tab_list()
            scan_tabs, missing  = select_scan_tabs(all_tabs, arguments.get("tab_names"))
            scanned_names       = [t["n"] for t in scan_tabs]

            all_items = []
            errors    = [f"{n}: no tab with this name" for n in missing]
            not_scanned = []
            for pos, tab in enumerate(scan_tabs):
                try:
                    all_items.extend(cache.get_tab(tab["i"], force=force))
                except RateLimitError as e:
                    # Stop here: asking for the remaining tabs would only add to the limit.
                    errors.append(str(e))
                    not_scanned   = scanned_names[pos:]
                    scanned_names = scanned_names[:pos]
                    break
                except Exception as e:
                    errors.append(f"{tab['n']}: {e}")

            hits = scan_hits(all_items, min_price,
                             lambda item: _ninja_unique_price(item, league),
                             purpose, character_level)

            total_rares   = sum(1 for i in all_items if i.get("rarity","").lower()=="rare")
            total_uniques = sum(1 for i in all_items if i.get("rarity","").lower()=="unique")

            out = {
                "scanned_tabs":  scanned_names,
                **({"not_scanned": not_scanned} if not_scanned else {}),
                "total_rares":   total_rares,
                "total_uniques": total_uniques,
                "min_price":     min_price,
                **({"purpose": purpose} if purpose else {}),
                **({"character_level": character_level} if purpose == "build" and character_level is not None else {}),
                **hits,
                "errors":        errors,
            }
            return [TextContent(type="text", text=json.dumps(out, indent=2))]

        # ── kf_check ─────────────────────────────────────────────────────────
        elif name == "kf_check":
            config       = load_config()
            items_data   = _api.get_items()
            passives_data = _api.get_passives()
            char         = items_data.get("character", {})

            bandit   = config.get("bandit", "Alira")
            pen_str  = config.get("res_penalty", "Act 5 (-30%)")
            res_pen  = -60 if "(-60%)" in pen_str else (-30 if "(-30%)" in pen_str else 0)
            xml      = build_pob_xml(items_data, passives_data, bandit=bandit, res_penalty=res_pen)

            analyzer = PobAnalyzer()
            analyzer.start()
            load_res = analyzer.load_build(xml, char.get("name", "Build"))
            if not load_res.get("ok"):
                analyzer.stop()
                return [TextContent(type="text", text=f"PoB load failed: {load_res.get('error')}")]

            kf_res = analyzer.eval_lua(KF_LUA)
            analyzer.stop()

            d = kf_res.get("result", {})
            if not d:
                return [TextContent(type="text", text="Failed to extract KF stats from PoB")]

            attack_rate  = float(d.get("attackRate", 0))
            max_aps      = float(d.get("maxEffectiveAPS", 0))
            duration     = float(d.get("duration", 0))
            duration_mod = float(d.get("durationMod", 1))
            proj_count   = int(d.get("projectileCount", 1))
            full_dps     = float(d.get("fullDPS", 0))
            has_woo      = d.get("hasWindowOfOpportunity", False)
            has_less_dur = d.get("hasLessDuration", False)
            less_dur_lvl = int(d.get("lessDurLevel", 0))
            less_dur_q   = int(d.get("lessDurQuality", 0))

            if max_aps > 0:
                headroom_pct = (max_aps - attack_rate) / max_aps * 100
                headroom_abs = max_aps - attack_rate
            else:
                headroom_pct = headroom_abs = 0

            if attack_rate < max_aps:
                status = "SAFE"
            elif attack_rate < max_aps * 1.05:
                status = "TIGHT"
            else:
                status = "JAMMED"

            reduced_dur_pct = (1 - duration_mod) * 100

            recommendations = []
            if status == "JAMMED":
                recommendations.append("Attack rate exceeds max effective APS — totems will never auto-release!")
                if not has_less_dur:
                    recommendations.append("Add Less Duration Support (mandatory)")
                if not has_woo:
                    recommendations.append("Allocate Window of Opportunity cluster (15% + 10% small + 10% less mastery)")
                recommendations.append("Options: Warped Timepiece, Time Clasp ring, Dusk Ring, or remove attack speed")
            elif status == "TIGHT":
                recommendations.append(f"Close to breakpoint — {headroom_abs:.2f} APS headroom. Be careful adding attack speed.")
            else:
                pct_more = (max_aps / attack_rate - 1) * 100 if attack_rate > 0 else 0
                recommendations.append(f"{headroom_pct:.1f}% headroom — can add ~{pct_more:.0f}% more attack speed safely.")

            if not has_less_dur:
                recommendations.append("CRITICAL: Less Duration Support not in main skill group!")
            if not has_woo:
                recommendations.append("Window of Opportunity not allocated — critical for KF!")
            if has_less_dur and less_dur_q < 20:
                recommendations.append(f"Less Duration quality {less_dur_q}/20 — quality it up for more reduced duration.")

            out = {
                "character": char.get("name"),
                "status":    status,
                "attack_rate_aps":    round(attack_rate, 3),
                "max_effective_aps":  round(max_aps, 3),
                "headroom_aps":       round(headroom_abs, 3),
                "headroom_pct":       round(headroom_pct, 1),
                "skill_duration_s":   round(duration, 3),
                "reduced_duration_pct": round(reduced_dur_pct, 1),
                "projectile_count":   proj_count,
                "full_dps":           round(full_dps),
                "has_less_duration":  has_less_dur,
                "less_duration_level": less_dur_lvl,
                "less_duration_quality": less_dur_q,
                "has_window_of_opportunity": has_woo,
                "recommendations":    recommendations,
            }
            return [TextContent(type="text", text=json.dumps(out, indent=2))]

        else:
            return [TextContent(type="text", text=f"Unknown tool: {name}")]

    except Exception as e:
        return [TextContent(type="text", text=f"Error: {type(e).__name__}: {e}")]


from mcp_server_utils import run_server

if __name__ == "__main__":
    run_server(app, port=8485, name="poe-char")
