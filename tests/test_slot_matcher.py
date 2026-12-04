"""slot_matcher.match_slot must score exactly like the per-pair loop it replaced."""
import random
import re
from typing import Any, List

import pytest

from scripts.screen_mod_analyzer import ScreenModAnalyzer
from scripts.slot_matcher import SlotCandidates, match_slot


def reference_match(s_text: str, candidates: List[Any], return_all: bool = False) -> Any:
    """The per-pair loop slot_matcher replaced, kept verbatim as the reference."""
    from scripts.jamo_matcher import decompose_hangul
    from rapidfuzz import fuzz

    # Each OCR pass is a variant, and so is each of its lines: a mod name is often clean on one line next to noise.
    raw_variants = []
    for chunk in s_text.split('|||'):
        lines = [l for l in chunk.splitlines() if l.strip()]
        if lines:
            raw_variants.append(' '.join(lines))
        if len(lines) > 1:
            raw_variants.extend(lines)
    q_jamos = []
    for v in raw_variants:
        # OCR reads the syllable 이 as 0 next to Hangul (드라0브, 나0 즈드).
        cleaned = re.sub(r'(?<=[가-힣])0+', '이', v)
        cleaned = re.sub(r'[^가-힣a-zA-Z\s]', ' ', cleaned)
        cleaned = re.sub(r'(?<![a-zA-Z])[a-zA-Z]{1,2}(?![a-zA-Z])', ' ', cleaned)
        jamo = decompose_hangul(cleaned.lower().replace(' ', '').replace('\t', ''))
        if jamo and jamo not in q_jamos:
            q_jamos.append(jamo)

    if not q_jamos:
        return [] if return_all else (None, 0.0)

    def partial_weight(cand_len: int, q_len: int) -> float:
        # A short name fully inside long noisy text proves little, so partial matches need real coverage.
        return min(1.0, 0.55 + 0.75 * cand_len / max(q_len, 1))

    prefixes = ('갈바나이즈드 ', '프라임드 ', '프라이머리 ', '세컨더리 ', '아말감 ', '새크리피셜 ', '움브랄 ', 'galvanized ', 'primed ', 'primary ', 'secondary ', 'amalgam ', 'sacrificial ', 'umbral ')
    best_mod = None
    best_score = 0.0
    matches = []

    s_low = s_text.lower()
    has_primed = any(k in s_low for k in ['프라임', '라임드', '임드', '표라임', '프래임', 'primed'])
    has_galv = any(k in s_low for k in ['갈바', '바나', '이즈드', '길바', 'galv'])
    has_amalgam = ('아말' in s_low or 'amalgam' in s_low)
    has_sacrificial = any(k in s_low for k in ['새크', '재크', '세크', '사크', '크리피', '리피셜', '리피설', 'sacrific'])

    # Faction detection in slot text
    has_infested = any(k in s_low for k in ['인페', '페스', '스티드', '감염', 'infested'])
    has_corpus = any(k in s_low for k in ['코퍼', '퍼스', 'corpus'])
    has_grineer = any(k in s_low for k in ['그리', '니어', 'grineer'])
    has_corrupted = any(k in s_low for k in ['커럽', '오로', 'corrupted'])

    for cand_jamo, cand_display, mod in candidates:
        # Skip PvP / Conclave mods
        if mod.get('is_pvp') or 'pvpmods' in str(mod.get('uniqueName', '')).lower() or mod.get('conclave'):
            continue

        disp_low = cand_display.lower()
        is_prefixed = disp_low.startswith(prefixes) and (' ' in disp_low)
        suffix_jamo = decompose_hangul(disp_low.split(' ', 1)[1].replace(' ', '')) if is_prefixed else ''
        cand_score = 0.0

        prefix_ok = True
        if is_prefixed:
            if disp_low.startswith(('프라임드 ', 'primed ')):
                prefix_ok = has_primed
            elif disp_low.startswith(('갈바나이즈드 ', 'galvanized ')):
                prefix_ok = has_galv
            elif disp_low.startswith(('아말감 ', 'amalgam ')):
                prefix_ok = has_amalgam
            elif disp_low.startswith(('새크리피셜 ', 'sacrificial ')):
                prefix_ok = has_sacrificial

        # Faction Mod Disambiguation (Cleanse, Bane, Expel, Smite)
        is_faction_mod = any(disp_low.startswith(fp) for fp in ['클렌즈 ', 'cleanse ', '베인 ', 'bane ', '익스펠 ', 'expel ', '스마이트 ', 'smite '])
        if is_faction_mod:
            mod_faction = None
            if any(w in disp_low for w in ['인페스티드', 'infested']):
                mod_faction = 'infested'
            elif any(w in disp_low for w in ['코퍼스', 'corpus']):
                mod_faction = 'corpus'
            elif any(w in disp_low for w in ['그리니어', 'grineer']):
                mod_faction = 'grineer'
            elif any(w in disp_low for w in ['커럽티드', '오로킨', 'corrupted']):
                mod_faction = 'corrupted'

            # If text has a specific faction keyword, drop mismatched faction mods
            if has_infested and mod_faction and mod_faction != 'infested':
                continue
            if has_corpus and mod_faction and mod_faction != 'corpus':
                continue
            if has_grineer and mod_faction and mod_faction != 'grineer':
                continue
            if has_corrupted and mod_faction and mod_faction != 'corrupted':
                continue

        variant_scores = []
        for q_j in q_jamos:
            r = fuzz.ratio(q_j, cand_jamo)
            if len(q_j) < 6:
                variant_scores.append(r)
                continue
            pr = fuzz.partial_ratio(q_j, cand_jamo) * partial_weight(len(cand_jamo), len(q_j))

            if suffix_jamo:
                suf_pr = fuzz.partial_ratio(q_j, suffix_jamo) * partial_weight(len(suffix_jamo), len(q_j))
                suf_r = fuzz.ratio(q_j, suffix_jamo)
                s_val = max(r, pr * 0.90) * 0.40 + max(suf_r, suf_pr) * 0.60
            else:
                s_val = max(r, pr * 0.90)

            variant_scores.append(s_val)

        # Agreement across OCR passes beats one lucky pass.
        variant_scores.sort(reverse=True)
        top_scores = variant_scores[:3]
        cand_score = variant_scores[0] * 0.7 + (sum(top_scores) / len(top_scores)) * 0.3
        if suffix_jamo:
            # Mods sharing a prefix are only told apart by the rest of the name.
            cand_score += (max(fuzz.ratio(q_j, suffix_jamo) for q_j in q_jamos) - 50.0) * 0.2

        if is_prefixed:
            if not prefix_ok:
                cand_score -= 22.0
            elif prefix_ok and cand_score > 0:
                cand_score += 8.0
        elif (has_primed or has_galv or has_amalgam or has_sacrificial) and cand_score > 0:
            # The slot shows a variant prefix, so the plain mod is less likely.
            cand_score -= 8.0

        if is_faction_mod:
            if has_infested and any(w in disp_low for w in ['인페스티드', 'infested']):
                cand_score += 15.0
            elif has_corpus and any(w in disp_low for w in ['코퍼스', 'corpus']):
                cand_score += 15.0
            elif has_grineer and any(w in disp_low for w in ['그리니어', 'grineer']):
                cand_score += 15.0
            elif has_corrupted and any(w in disp_low for w in ['커럽티드', 'corrupted']):
                cand_score += 15.0

        if return_all:
            if cand_score >= 52.0:
                matches.append((cand_score, mod))
        elif cand_score > best_score:
            best_score = cand_score
            best_mod = mod

    if return_all:
        matches.sort(key=lambda x: x[0], reverse=True)
        return matches

    return best_mod, best_score


NOISE_LINES = ['+165% 피해', '+90% 치명타 확률', '10', '랭크', '+60% 멀티샷', '극성', '모드 업그레이드', '+120% 치명타 피해',
               '수용량 14', '인페스티드', '코퍼스', '그리니어', '오로킨', 'ab', 'Crita-armatox', '드라0브']
HINTS = ['프라임드', '갈바', '아말감', '새크리피셜', '감염', 'primed', '']
HANGUL = [chr(c) for c in range(0xAC00, 0xD7A4, 37)]


def _garble(rng, text, p):
    return ''.join(rng.choice(HANGUL) if ch != ' ' and rng.random() < p else ch for ch in text)


def _slot_text(rng, names):
    name = rng.choice(names)
    passes = []
    for _ in range(rng.randint(1, 11)):
        lines = [_garble(rng, name, rng.choice([0.0, 0.1, 0.3]))]
        lines += [_garble(rng, rng.choice(NOISE_LINES), 0.1) for _ in range(rng.randint(0, 5))]
        if rng.random() < 0.3:
            lines.append(rng.choice(HINTS))
        rng.shuffle(lines)
        passes.append('\n'.join(lines))
    return ' ||| '.join(passes)


@pytest.fixture(scope='module')
def analyzer():
    return ScreenModAnalyzer()


def _candidate_lists(analyzer):
    lists = []
    for query in ['소마 프라임', '쿠바 자르', '니카나 프라임', '라토 프라임', '토리드']:
        w_meta = analyzer.indexer.fuzzy_match_weapon(query)
        lists.append((query, analyzer._build_slot_candidates(w_meta, w_meta['category'].lower())))
    return lists


def _key(matches):
    return [(score, mod['name'], id(mod)) for score, mod in matches]


def test_match_slot_scores_like_the_reference_loop(analyzer):
    rng = random.Random(20261205)
    for label, cands in _candidate_lists(analyzer):
        assert isinstance(cands, SlotCandidates)
        names = [c[1] for c in cands]
        for _ in range(25):
            text = _slot_text(rng, names)
            assert _key(match_slot(text, cands, return_all=True)) == _key(reference_match(text, list(cands), return_all=True)), (label, text)
            new_mod, new_score = match_slot(text, cands)
            ref_mod, ref_score = reference_match(text, list(cands))
            assert (new_mod is ref_mod, new_score) == (True, ref_score), (label, text)


def test_plain_list_and_edge_cases_match_the_reference(analyzer):
    _, cands = _candidate_lists(analyzer)[0]
    plain = list(cands)
    for text in ['', '   ', '|||', '0', '12 34', '서레이션', 'ab cd', '프라임드 ||| 갈바 |||  ']:
        assert _key(match_slot(text, plain, return_all=True)) == _key(reference_match(text, plain, return_all=True))
        assert match_slot(text, plain) == reference_match(text, plain)
    assert match_slot('서레이션', [], return_all=True) == reference_match('서레이션', [], return_all=True)
    assert match_slot('서레이션', []) == reference_match('서레이션', [])


def test_all_mods_candidates_match_the_reference(analyzer):
    """The weapon-inference path scores slots against every mod, PvP ones included."""
    from scripts.jamo_matcher import decompose_hangul
    cands, seen = SlotCandidates(), set()
    for mod in analyzer.indexer.mods_index.values():
        name = mod.get('name')
        if not name or name in seen:
            continue
        seen.add(name)
        if mod.get('kr_name'):
            cands.append((decompose_hangul(mod['kr_name'].replace(' ', '')), mod['kr_name'], mod))
        cands.append((decompose_hangul(name.lower().replace(' ', '')), name, mod))
    rng = random.Random(7)
    names = [c[1] for c in cands]
    hits = 0
    for _ in range(6):
        text = _slot_text(rng, names)
        new = match_slot(text, cands, return_all=True)
        hits += len(new)
        assert _key(new) == _key(reference_match(text, list(cands), return_all=True))
        assert match_slot(text, cands) == reference_match(text, list(cands))
    assert hits > 0
