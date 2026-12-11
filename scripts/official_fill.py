"""Fills the gaps WFCD leaves after a game update, using DE's official Public Export.

WFCD (warframe-items) adds the per-attack data the damage engine needs, but it can lag an update by days.
Until it catches up, the official export decides mod values and supplies the items WFCD does not list yet.
Filled-in entries carry FILL_SOURCE; the next refresh replaces them once WFCD lists the item itself.
"""
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

FILL_SOURCE = 'official-export'
# productCategory -> (WFCD file, WFCD category)
WEAPON_FILES = {
    'LongGuns': ('Primary.json', 'Primary'), 'Pistols': ('Secondary.json', 'Secondary'), 'Melee': ('Melee.json', 'Melee'),
    'SpaceGuns': ('Arch-Gun.json', 'Arch-Gun'), 'SpaceMelee': ('Arch-Melee.json', 'Arch-Melee'),
}
# The official damagePerShot order, under WFCD's names for the types.
DAMAGE_KEYS = ('impact', 'puncture', 'slash', 'heat', 'cold', 'electricity', 'toxin', 'blast', 'radiation', 'gas', 'magnetic', 'viral', 'corrosive', 'void', 'tau')
POLARITIES = {
    'AP_ATTACK': 'madurai', 'AP_TACTIC': 'naramon', 'AP_POWER': 'zenurik', 'AP_DEFENSE': 'vazarin', 'AP_PRECEPT': 'penjaga',
    'AP_UNIVERSAL': 'universal', 'AP_WARD': 'unairu', 'AP_UMBRA': 'umbra', 'AP_ANY': 'aura',
}
# Used when no mod of the same kind is in WFCD to learn the type name from.
MOD_TYPES = {
    'PRIMARY': 'Primary Mod', 'SECONDARY': 'Secondary Mod', 'MELEE': 'Melee Mod', 'WARFRAME': 'Warframe Mod', 'AURA': 'Warframe Mod',
    'PARAZON': 'Parazon Mod', 'ARCH-GUN': 'Arch-Gun Mod', 'ARCH-MELEE': 'Arch-Melee Mod', 'SENTINEL': 'Companion Mod',
    'KAVAT': 'Companion Mod', 'STANCE': 'Stance Mod', 'ARCHWING': 'Archwing Mod',
}
# Words in a new weapon's internal name that give its class, checked in order; otherwise the category default.
TYPE_WORDS = {
    'Primary': (('shotgun', 'Shotgun'), ('sniper', 'Sniper'), ('launcher', 'Launcher'), ('bow', 'Bow')),
    'Secondary': (('dual', 'Dual Pistols'), ('akimbo', 'Dual Pistols'), ('throw', 'Throwing')),
}
DEFAULT_TYPES = {'Primary': 'Rifle', 'Secondary': 'Pistol', 'Melee': 'Melee', 'Arch-Gun': 'Arch-Gun', 'Arch-Melee': 'Arch-Melee'}
# "Rauta Prime" is a Rauta: same class.
VARIANT = re.compile(r'\s+(?:prime|vandal|wraith)$|^(?:kuva|tenet|coda|prisma|mk1-|rakta|sancti|secura|telos|vaykor|synoid|dex)\s+', re.IGNORECASE)
# Upper omegaAttenuation bound of each Riven disposition (1 to 4 dots); anything above is 5.
DISPOSITION_BOUNDS = (0.695, 0.895, 1.105, 1.305)


def _stats_text(level_stats: Optional[list]) -> List[Dict[str, list]]:
    """WFCD writes the export's line breaks as a literal backslash-n, so equal text compares equal."""
    return [{'stats': [str(s).replace('\r\n', '\\n').replace('\n', '\\n') for s in level.get('stats', [])]} for level in level_stats or []]


def _learned_mod_types(mods: List[Dict[str, Any]], official: Dict[str, Dict[str, Any]]) -> Dict[Tuple[str, str], str]:
    """WFCD's type name for each official (type, compatName), taken from the mods both sources list."""
    seen: Dict[Tuple[str, str], Counter] = {}
    for mod in mods:
        truth = official.get(mod.get('uniqueName'))
        if truth and mod.get('type'):
            seen.setdefault((truth.get('type'), truth.get('compatName')), Counter())[mod['type']] += 1
    return {key: counts.most_common(1)[0][0] for key, counts in seen.items()}


def _new_mod(item: Dict[str, Any], types: Dict[Tuple[str, str], str]) -> Dict[str, Any]:
    kind = item.get('type')
    mod = {
        'uniqueName': item['uniqueName'],
        'name': item['name'],
        'type': types.get((kind, item.get('compatName'))) or MOD_TYPES.get(kind, 'Mod'),
        'compatName': item.get('compatName'),
        'polarity': POLARITIES.get(item.get('polarity'), str(item.get('polarity') or '').lower()),
        'rarity': str(item.get('rarity') or '').capitalize(),
        'baseDrain': item.get('baseDrain'),
        'fusionLimit': item.get('fusionLimit', 0),
        'levelStats': _stats_text(item.get('levelStats')),
        'category': 'Mods',
        'tradable': False,
        'isPrime': False,
        'masterable': False,
        'source': FILL_SOURCE,
    }
    for key in ('description', 'modSet'):
        if item.get(key):
            mod[key] = item[key]
    return mod


def fill_mods(mods: List[Dict[str, Any]], official_mods: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Official values replace WFCD's where they differ, and mods WFCD lacks are added. Returns (mods, revalued, added)."""
    official = {item['uniqueName']: item for item in official_mods if item.get('uniqueName')}
    filled, revalued = [], []
    for mod in mods:
        truth = official.get(mod.get('uniqueName'))
        stats = _stats_text(truth.get('levelStats')) if truth else []
        if stats and mod.get('levelStats') and stats != mod['levelStats']:
            mod = {**mod, 'levelStats': stats}
            revalued.append(mod['name'])
        filled.append(mod)
    known = {mod.get('uniqueName') for mod in mods}
    types = _learned_mod_types(mods, official)
    added = [_new_mod(item, types) for item in official_mods if item.get('uniqueName') not in known and item.get('name') and item.get('levelStats')]
    return filled + added, revalued, [mod['name'] for mod in added]


def _disposition(omega: Any) -> int:
    value = float(omega or 1.0)
    return next((dots for dots, bound in enumerate(DISPOSITION_BOUNDS, start=1) if value <= bound), 5)


def _weapon_type(item: Dict[str, Any], category: str, known_types: Dict[str, str]) -> str:
    base = VARIANT.sub('', item.get('name', '')).strip().lower()
    if base in known_types:
        return known_types[base]
    internal = item.get('uniqueName', '').lower()
    return next((kind for word, kind in TYPE_WORDS.get(category, ()) if word in internal), DEFAULT_TYPES[category])


def _new_weapon(item: Dict[str, Any], category: str, known_types: Dict[str, str]) -> Dict[str, Any]:
    damage = {key: value for key, value in zip(DAMAGE_KEYS, item.get('damagePerShot') or []) if value}
    trigger = str(item.get('trigger') or '')
    weapon = {
        'uniqueName': item['uniqueName'],
        'name': item['name'],
        'description': item.get('description', ''),
        'category': category,
        'type': _weapon_type(item, category, known_types),
        'masteryReq': item.get('masteryReq', 0),
        'totalDamage': item.get('totalDamage', 0),
        'damagePerShot': item.get('damagePerShot', []),
        'damage': {'total': item.get('totalDamage', 0), **damage},
        'criticalChance': item.get('criticalChance', 0),
        'criticalMultiplier': item.get('criticalMultiplier', 0),
        'procChance': item.get('procChance', 0),
        'fireRate': item.get('fireRate', 0),
        'omegaAttenuation': item.get('omegaAttenuation', 1.0),
        'disposition': _disposition(item.get('omegaAttenuation')),
        'trigger': trigger.capitalize() if trigger.isupper() else trigger,
        # One attack from the top-level stats; WFCD adds the alt-fire and heavy attacks once it lists the weapon.
        'attacks': [{
            'name': 'Normal Attack',
            'speed': item.get('fireRate', 0),
            'crit_chance': round(float(item.get('criticalChance') or 0) * 100, 2),
            'crit_mult': item.get('criticalMultiplier', 0),
            'status_chance': round(float(item.get('procChance') or 0) * 100, 2),
            'damage': damage,
        }],
        'tradable': False,
        'isPrime': item['name'].endswith(' Prime'),
        'masterable': True,
        'source': FILL_SOURCE,
    }
    if item.get('noise'):
        weapon['noise'] = str(item['noise']).capitalize()
    for key in ('magazineSize', 'reloadTime', 'multishot', 'accuracy', 'range', 'comboDuration', 'followThrough', 'blockingAngle',
                'windUp', 'slamAttack', 'slamRadialDamage', 'slamRadius', 'slideAttack', 'heavyAttackDamage', 'heavySlamAttack',
                'heavySlamRadialDamage', 'heavySlamRadius'):
        if key in item:
            weapon[key] = item[key]
    return weapon


def fill_weapons(engine: Dict[str, list], official_weapons: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Adds the player weapons WFCD lacks to their file in engine. Parts and pet pieces (no mastery, no damage) are skipped."""
    known = {item.get('uniqueName') for name, _ in WEAPON_FILES.values() for item in engine.get(name, [])}
    added: Dict[str, List[str]] = {}
    for item in official_weapons:
        target = WEAPON_FILES.get(item.get('productCategory'))
        if not target or item.get('uniqueName') in known or not item.get('name') or item.get('excludeFromCodex'):
            continue
        if not item.get('masteryReq') or not item.get('totalDamage'):
            continue
        file_name, category = target
        known_types = {w.get('name', '').lower(): w.get('type') for w in engine.get(file_name, []) if w.get('type')}
        engine.setdefault(file_name, []).append(_new_weapon(item, category, known_types))
        added.setdefault(file_name, []).append(item['name'])
    return added


def _new_warframe(item: Dict[str, Any]) -> Dict[str, Any]:
    warframe = {key: item[key] for key in ('uniqueName', 'name', 'description', 'health', 'shield', 'armor', 'stamina', 'power', 'masteryReq', 'sprintSpeed', 'passiveDescription', 'productCategory') if key in item}
    warframe['abilities'] = [
        {'uniqueName': a.get('abilityUniqueName', ''), 'name': a.get('abilityName', ''), 'description': a.get('description', '')}
        for a in item.get('abilities', [])
    ]
    return {**warframe, 'type': 'Warframe', 'category': 'Warframes', 'sprint': item.get('sprintSpeed'), 'tradable': False, 'isPrime': item['name'].endswith(' Prime'), 'masterable': True, 'source': FILL_SOURCE}


def fill_warframes(warframes: List[Dict[str, Any]], official_warframes: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Warframes only: WFCD's file has no Archwings either, so those stay out."""
    known = {item.get('uniqueName') for item in warframes}
    added = [_new_warframe(item) for item in official_warframes if item.get('productCategory') == 'Suits' and item.get('uniqueName') not in known and item.get('name')]
    return warframes + added, [item['name'] for item in added]


def fill_from_official(engine: Dict[str, list], exports_en: Dict[str, Any]) -> Dict[str, List[str]]:
    """Edits engine (WFCD file name -> items) in place and says what the official export changed or added."""
    def export(name: str) -> list:
        return exports_en.get(name, {}).get(name, [])

    report = {'revalued_mods': [], 'added_mods': [], 'added_weapons': [], 'added_warframes': []}
    if 'Mods.json' in engine:
        engine['Mods.json'], report['revalued_mods'], report['added_mods'] = fill_mods(engine['Mods.json'], export('ExportUpgrades'))
    report['added_weapons'] = [name for names in fill_weapons(engine, export('ExportWeapons')).values() for name in names]
    if 'Warframes.json' in engine:
        engine['Warframes.json'], report['added_warframes'] = fill_warframes(engine['Warframes.json'], export('ExportWarframes'))
    return report
