"""WFCD lags game updates; the official export fills the gap (Update 45: Tau)."""
import json

import pytest

from scripts.official_fill import FILL_SOURCE, fill_from_official, fill_mods, fill_warframes, fill_weapons
from scripts.update_game_data import format_report
from scripts.warframe_damage_engine import WarframeDamageEngine
from scripts.wf_data_indexer import WFDataIndexer
from tests.test_game_data import FakeServer, updater_for, workspace  # noqa: F401  (fixture)


def wfcd_mod(unique, name, stats, mod_type='Secondary Mod', compat='Pistol'):
    return {'uniqueName': unique, 'name': name, 'type': mod_type, 'compatName': compat, 'fusionLimit': 5, 'levelStats': [{'stats': stats}]}


def official_mod(unique, name, stats, kind='SECONDARY', compat='Pistol', polarity='AP_TACTIC'):
    return {'uniqueName': unique, 'name': name, 'type': kind, 'compatName': compat, 'polarity': polarity, 'rarity': 'UNCOMMON', 'baseDrain': 6, 'fusionLimit': 5, 'levelStats': [{'stats': stats}]}


def test_official_mod_values_replace_wfcd_ones():
    mods = [wfcd_mod('/pummel', 'Pummel', ['+120% <DT_IMPACT_COLOR>Impact'])]
    official = [official_mod('/pummel', 'Pummel', ['+180% <DT_IMPACT_COLOR>Impact', '+60% Damage'])]
    filled, revalued, added = fill_mods(mods, official)
    assert filled[0]['levelStats'] == [{'stats': ['+180% <DT_IMPACT_COLOR>Impact', '+60% Damage']}]
    assert revalued == ['Pummel'] and added == []


def test_export_line_breaks_are_not_a_change():
    # WFCD keeps the export's line breaks as a literal backslash-n.
    mods = [wfcd_mod('/scope', 'Argon Scope', ['On Weak Point Hit:\\n+135% Critical Chance when Aiming for 9s'], 'Primary Mod', 'Rifle')]
    official = [official_mod('/scope', 'Argon Scope', ['On Weak Point Hit:\r\n+135% Critical Chance when Aiming for 9s'], 'PRIMARY', 'Rifle')]
    _, revalued, _ = fill_mods(mods, official)
    assert revalued == []


def test_missing_mod_is_added_in_wfcd_shape():
    mods = [wfcd_mod('/hornet', 'Hornet Strike', ['+220% Damage'])]
    official = [official_mod('/hornet', 'Hornet Strike', ['+220% Damage']),
                official_mod('/sensate', 'Sensate Shot', ['+90% <DT_SENTIENT_COLOR>Tau Damage'])]
    filled, _, added = fill_mods(mods, official)
    new = filled[-1]
    assert added == ['Sensate Shot']
    # The type name is learned from mods both sources list.
    assert (new['type'], new['compatName'], new['polarity'], new['rarity']) == ('Secondary Mod', 'Pistol', 'naramon', 'Uncommon')
    assert new['source'] == FILL_SOURCE


def test_shotgun_class_comes_from_the_base_weapon_or_the_internal_name():
    engine = {'Primary.json': [{'uniqueName': '/rauta', 'name': 'Rauta', 'type': 'Shotgun', 'category': 'Primary'}], 'Melee.json': []}
    official = [
        {'uniqueName': '/PrimeRauta', 'name': 'Rauta Prime', 'productCategory': 'LongGuns', 'masteryReq': 14, 'totalDamage': 130, 'damagePerShot': [26, 26, 78], 'criticalChance': 0.1, 'criticalMultiplier': 2, 'procChance': 0.3, 'fireRate': 0.8, 'multishot': 10, 'trigger': 'SEMI', 'omegaAttenuation': 1.2},
        {'uniqueName': '/Sentients/SentBryskoShotgun/Player', 'name': 'Vondar', 'productCategory': 'LongGuns', 'masteryReq': 14, 'totalDamage': 128, 'damagePerShot': [102.4, 25.6], 'criticalChance': 0.27, 'criticalMultiplier': 2.3, 'procChance': 0.11, 'fireRate': 1.33, 'multishot': 6},
        {'uniqueName': '/Sentients/SentEntTonfa/Weapon', 'name': 'Dabormu', 'productCategory': 'Melee', 'masteryReq': 14, 'totalDamage': 215, 'damagePerShot': [0, 53.75, 161.25], 'heavyAttackDamage': 860},
        {'uniqueName': '/Kitgun/Part', 'name': 'Catchmoon', 'productCategory': 'Pistols', 'masteryReq': 0, 'totalDamage': 0},
        {'uniqueName': '/rauta', 'name': 'Rauta', 'productCategory': 'LongGuns', 'masteryReq': 8, 'totalDamage': 130},
    ]
    added = fill_weapons(engine, official)
    assert added == {'Primary.json': ['Rauta Prime', 'Vondar'], 'Melee.json': ['Dabormu']}
    rauta, vondar = engine['Primary.json'][1:]
    assert (rauta['type'], vondar['type'], engine['Melee.json'][0]['type']) == ('Shotgun', 'Shotgun', 'Melee')
    assert rauta['trigger'] == 'Semi' and rauta['disposition'] == 4
    assert rauta['attacks'][0] == {'name': 'Normal Attack', 'speed': 0.8, 'crit_chance': 10.0, 'crit_mult': 2, 'status_chance': 30.0, 'damage': {'impact': 26, 'puncture': 26, 'slash': 78}}
    assert engine['Melee.json'][0]['heavyAttackDamage'] == 860


def test_only_warframes_are_added_not_archwings():
    official = [
        {'uniqueName': '/Brysko', 'name': 'Brysko', 'productCategory': 'Suits', 'health': 675, 'shield': 200, 'armor': 600, 'power': 175,
         'abilities': [{'abilityUniqueName': '/a1', 'abilityName': "Deadman's Hand", 'description': 'cards'}]},
        {'uniqueName': '/Odonata', 'name': '<ARCHWING> Odonata', 'productCategory': 'SpaceSuits'},
    ]
    warframes, added = fill_warframes([], official)
    assert added == ['Brysko']
    assert warframes[0]['abilities'] == [{'uniqueName': '/a1', 'name': "Deadman's Hand", 'description': 'cards'}]
    assert (warframes[0]['type'], warframes[0]['armor']) == ('Warframe', 600)


def test_refresh_writes_the_filled_data_and_reports_it(workspace):  # noqa: F811
    server = FakeServer()
    upgrades = {'ExportUpgrades': [{'uniqueName': f'/ExportUpgrades{i}', 'name': f'ExportUpgrades{i}'} for i in range(1000)]
                + [official_mod('/sensate', 'Sensate Rounds', ['+90% <DT_SENTIENT_COLOR>Tau Damage'], 'PRIMARY', 'Rifle')]}
    server.overrides['ExportUpgrades_en'] = upgrades
    report = updater_for(workspace, server).update()
    mods = json.loads((workspace / 'raw_wfcd' / 'Mods.json').read_text(encoding='utf-8'))
    assert 'Sensate Rounds' in [m['name'] for m in mods]
    assert report['official_fill']['added_mods'] == ['Sensate Rounds']
    assert '새 모드 1개' in format_report(report)


def test_fill_leaves_engine_alone_when_wfcd_is_current():
    engine = {'Mods.json': [wfcd_mod('/m', 'M', ['+10% Damage'])], 'Warframes.json': []}
    exports = {'ExportUpgrades': {'ExportUpgrades': [official_mod('/m', 'M', ['+10% Damage'])]}}
    assert fill_from_official(engine, exports) == {'revalued_mods': [], 'added_mods': [], 'added_weapons': [], 'added_warframes': []}


# --- Tau damage (Sensate mods) ---

def test_sensate_mod_is_read_as_tau_damage(tmp_path):
    (tmp_path / 'Mods.json').write_text(json.dumps([wfcd_mod('/s', 'Sensate Rounds', ['+90% <DT_SENTIENT_COLOR>Tau Damage'], 'Primary Mod', 'Rifle')]), encoding='utf-8')
    mod = WFDataIndexer(data_dir=str(tmp_path)).mods_index['sensate rounds']
    assert mod['tau'] == pytest.approx(0.9)
    assert mod['elemental_damage'] == pytest.approx(0.9)


def test_tau_is_added_like_an_element_but_pairs_with_none():
    weapon = dict(name='W', category='Primary', total_damage=100.0, crit_chance=0.1, crit_mult=2.0, fire_rate=1.0, base_multishot=1.0, attacks=[dict(damage=dict(impact=100.0))])
    mods = [dict(name='Sensate Rounds', tau=0.9, elemental_damage=0.9, slot_index=0), dict(name='Hellfire', heat=0.9, elemental_damage=0.9, slot_index=1)]
    engine = WarframeDamageEngine()
    el = engine.compute_metrics(weapon, mod_objs=mods)['elements']
    assert el['types']['tau'] == pytest.approx(90.0)
    assert el['types']['heat'] == pytest.approx(90.0)
    assert el['pairs'] == []
    plain = engine.compute_metrics(weapon, mod_objs=mods[1:])
    assert engine.compute_metrics(weapon, mod_objs=mods)['sustained_dps'] > plain['sustained_dps']
