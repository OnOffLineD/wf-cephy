"""Scores one mod slot's OCR text against candidate mod names.

A slot's text holds several OCR passes joined by '|||'. Each pass, and each line of a pass, is compared in
jamo form against every candidate name with fuzz.ratio and fuzz.partial_ratio. The comparisons run as one
rapidfuzz cdist call per scorer (C++, all cores) instead of a Python loop over every pair; the scores are
the same floats the per-pair loop produced.
"""
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from rapidfuzz import fuzz, process

from scripts.jamo_matcher import decompose_hangul

VARIANT_PREFIXES = (
    '갈바나이즈드 ', '프라임드 ', '프라이머리 ', '세컨더리 ', '아말감 ', '새크리피셜 ', '움브랄 ',
    'galvanized ', 'primed ', 'primary ', 'secondary ', 'amalgam ', 'sacrificial ', 'umbral ',
)
# Prefix kind -> how a display name starts. Prefixes not listed here (프라이머리, 움브랄, ...) are always accepted.
PREFIX_KINDS = (
    ('primed', ('프라임드 ', 'primed ')),
    ('galvanized', ('갈바나이즈드 ', 'galvanized ')),
    ('amalgam', ('아말감 ', 'amalgam ')),
    ('sacrificial', ('새크리피셜 ', 'sacrificial ')),
)
# Words in the slot text that show a variant prefix on the card.
PREFIX_HINTS = {
    'primed': ['프라임', '라임드', '임드', '표라임', '프래임', 'primed'],
    'galvanized': ['갈바', '바나', '이즈드', '길바', 'galv'],
    'amalgam': ['아말', 'amalgam'],
    'sacrificial': ['새크', '재크', '세크', '사크', '크리피', '리피셜', '리피설', 'sacrific'],
}
FACTION_MOD_PREFIXES = ['클렌즈 ', 'cleanse ', '베인 ', 'bane ', '익스펠 ', 'expel ', '스마이트 ', 'smite ']
FACTIONS = ('infested', 'corpus', 'grineer', 'corrupted')
# Words in the slot text that name a faction.
FACTION_HINTS = {
    'infested': ['인페', '페스', '스티드', '감염', 'infested'],
    'corpus': ['코퍼', '퍼스', 'corpus'],
    'grineer': ['그리', '니어', 'grineer'],
    'corrupted': ['커럽', '오로', 'corrupted'],
}
# Words in a faction mod's name that say which faction it is for.
FACTION_NAME_WORDS = {
    'infested': ['인페스티드', 'infested'],
    'corpus': ['코퍼스', 'corpus'],
    'grineer': ['그리니어', 'grineer'],
    'corrupted': ['커럽티드', '오로킨', 'corrupted'],
}
# The bonus for a matching faction checks fewer words than FACTION_NAME_WORDS (no 오로킨).
FACTION_BONUS_WORDS = {
    'infested': ['인페스티드', 'infested'],
    'corpus': ['코퍼스', 'corpus'],
    'grineer': ['그리니어', 'grineer'],
    'corrupted': ['커럽티드', 'corrupted'],
}

MIN_PARTIAL_QUERY = 6
RETURN_ALL_MIN_SCORE = 52.0


class SlotCandidates(list):
    """A candidate list that keeps its precomputed table, so the slots of one screenshot share it."""
    _table: Optional['CandidateTable'] = None


class CandidateTable:
    """Everything about the candidates that does not depend on the slot text."""

    def __init__(self, candidates: Sequence[Tuple[str, str, Dict[str, Any]]]):
        self.mods = [mod for _, _, mod in candidates]
        self.jamos = [jamo for jamo, _, _ in candidates]
        self.jamo_len = np.array([len(j) for j in self.jamos], dtype=np.float64)[None, :]
        self.skip_pvp: List[bool] = []
        self.prefix_kind: List[Optional[str]] = []  # None: not prefixed; '' : prefixed, always accepted
        self.faction: List[Optional[str]] = []  # faction mods only: the faction it names, or None
        self.is_faction_mod: List[bool] = []
        self.faction_bonus: List[Tuple[bool, ...]] = []
        suffixes = []
        for _, display, mod in candidates:
            disp_low = display.lower()
            self.skip_pvp.append(bool(mod.get('is_pvp') or 'pvpmods' in str(mod.get('uniqueName', '')).lower() or mod.get('conclave')))
            is_prefixed = disp_low.startswith(VARIANT_PREFIXES) and (' ' in disp_low)
            suffixes.append(decompose_hangul(disp_low.split(' ', 1)[1].replace(' ', '')) if is_prefixed else '')
            kind = None
            if is_prefixed:
                kind = next((k for k, starts in PREFIX_KINDS if disp_low.startswith(starts)), '')
            self.prefix_kind.append(kind)
            is_faction = any(disp_low.startswith(fp) for fp in FACTION_MOD_PREFIXES)
            self.is_faction_mod.append(is_faction)
            self.faction.append(next((f for f in FACTIONS if any(w in disp_low for w in FACTION_NAME_WORDS[f])), None) if is_faction else None)
            self.faction_bonus.append(tuple(any(w in disp_low for w in FACTION_BONUS_WORDS[f]) for f in FACTIONS))
        self.suffixes = suffixes
        self.suffix_idx = [i for i, s in enumerate(suffixes) if s]
        self.suffix_jamos = [suffixes[i] for i in self.suffix_idx]
        self.suffix_len = np.array([len(s) for s in self.suffix_jamos], dtype=np.float64)[None, :]


def candidate_table(candidates: Sequence[Any]) -> CandidateTable:
    if isinstance(candidates, SlotCandidates):
        if candidates._table is None:
            candidates._table = CandidateTable(candidates)
        return candidates._table
    return CandidateTable(candidates)


def slot_text_jamos(s_text: str) -> List[str]:
    """Each OCR pass is a variant, and so is each of its lines: a mod name is often clean on one line next to noise."""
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
    return q_jamos


def _partial_weight(cand_len: np.ndarray, q_len: np.ndarray) -> np.ndarray:
    # A short name fully inside long noisy text proves little, so partial matches need real coverage.
    return np.minimum(1.0, 0.55 + 0.75 * cand_len / np.maximum(q_len, 1))


def _cdist(queries: List[str], choices: List[str], scorer) -> np.ndarray:
    if not queries or not choices:
        return np.zeros((len(queries), len(choices)), dtype=np.float64)
    return process.cdist(queries, choices, scorer=scorer, dtype=np.float64, workers=-1)


def _variant_scores(q_jamos: List[str], table: CandidateTable) -> Tuple[np.ndarray, np.ndarray]:
    """(per OCR variant x candidate score matrix, best plain ratio against each candidate's suffix)."""
    n_c = len(table.jamos)
    q_len = np.array([len(q) for q in q_jamos], dtype=np.float64)[:, None]
    long_q = [i for i, q in enumerate(q_jamos) if len(q) >= MIN_PARTIAL_QUERY]

    ratio = _cdist(q_jamos, table.jamos, fuzz.ratio)
    scores = ratio.copy()  # short variants are scored by ratio alone
    suffix_best = np.zeros(n_c, dtype=np.float64)
    if table.suffix_idx:
        suf_ratio = _cdist(q_jamos, table.suffix_jamos, fuzz.ratio)
        suffix_best[table.suffix_idx] = suf_ratio.max(axis=0)
    if not long_q:
        return scores, suffix_best

    lq = [q_jamos[i] for i in long_q]
    lq_len = q_len[long_q]
    pr = _cdist(lq, table.jamos, fuzz.partial_ratio) * _partial_weight(table.jamo_len, lq_len)
    long_scores = np.maximum(ratio[long_q], pr * 0.90)
    if table.suffix_idx:
        s = table.suffix_idx
        suf_pr = _cdist(lq, table.suffix_jamos, fuzz.partial_ratio) * _partial_weight(table.suffix_len, lq_len)
        long_scores[:, s] = long_scores[:, s] * 0.40 + np.maximum(suf_ratio[long_q], suf_pr) * 0.60
    scores[long_q] = long_scores
    return scores, suffix_best


def match_slot(s_text: str, candidates: Sequence[Any], return_all: bool = False) -> Any:
    """Best candidate as (mod, score), or with return_all every (score, mod) scoring at least 52, best first."""
    q_jamos = slot_text_jamos(s_text)
    if not q_jamos:
        return [] if return_all else (None, 0.0)
    table = candidate_table(candidates)
    if not table.jamos:
        return [] if return_all else (None, 0.0)

    s_low = s_text.lower()
    has_prefix = {kind: any(k in s_low for k in words) for kind, words in PREFIX_HINTS.items()}
    any_prefix_hint = any(has_prefix.values())
    has_faction = [any(k in s_low for k in FACTION_HINTS[f]) for f in FACTIONS]

    scores, suffix_best = _variant_scores(q_jamos, table)
    # Agreement across OCR passes beats one lucky pass: the best variant counts 70%, the top three's mean 30%.
    top = np.sort(scores, axis=0)[::-1][:3].T.tolist()
    suffix_best = suffix_best.tolist()

    best_mod = None
    best_score = 0.0
    matches = []
    for i, top_scores in enumerate(top):
        if table.skip_pvp[i]:
            continue
        mod_faction = table.faction[i]
        if mod_faction and any(has and mod_faction != f for has, f in zip(has_faction, FACTIONS)):
            # The text names another faction, so this Cleanse/Bane/Expel/Smite mod is not the one.
            continue

        cand_score = top_scores[0] * 0.7 + (sum(top_scores) / len(top_scores)) * 0.3
        kind = table.prefix_kind[i]
        if table.suffixes[i]:
            # Mods sharing a prefix are only told apart by the rest of the name.
            cand_score += (suffix_best[i] - 50.0) * 0.2
        if kind is not None:
            prefix_ok = has_prefix[kind] if kind else True
            if not prefix_ok:
                cand_score -= 22.0
            elif cand_score > 0:
                cand_score += 8.0
        elif any_prefix_hint and cand_score > 0:
            # The slot shows a variant prefix, so the plain mod is less likely.
            cand_score -= 8.0
        if table.is_faction_mod[i]:
            if any(has and bonus for has, bonus in zip(has_faction, table.faction_bonus[i])):
                cand_score += 15.0

        mod = table.mods[i]
        if return_all:
            if cand_score >= RETURN_ALL_MIN_SCORE:
                matches.append((cand_score, mod))
        elif cand_score > best_score:
            best_score = cand_score
            best_mod = mod

    if return_all:
        matches.sort(key=lambda x: x[0], reverse=True)
        return matches
    return best_mod, best_score
