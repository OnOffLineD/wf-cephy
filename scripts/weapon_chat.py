"""Talking about one weapon: the build the operator set up, what-if mod swaps, and chat about it.

The damage engine supplies every number. The model only phrases them, and a line of its answer
that quotes a number missing from the weapon sheet is dropped, as on the guide path.
"""
import copy
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from rapidfuzz import fuzz

from scripts.build_store import GRID_SLOTS, RIVEN_MOD
from scripts.jamo_matcher import decompose_hangul
from scripts.path_config import get_path

ALIASES_PATH = 'data/mod_chat_aliases.json'
# A weapon stays the subject of the conversation for this many chat turns after it last came up.
FOCUS_TTL_TURNS = 8
FUZZY_MIN_RATIO = 88.0
FUZZY_MIN_CHARS = 3
WEAPON_MIN_RATIO = 92.0
# Fewer mods than this read as a swap or a question, not as a whole build.
MIN_SETUP_MODS = 3
MAX_WINDOW_TOKENS = 4
MAX_NOTES = 3
GUIDE_CONTEXT_CHARS = 1200
WEAPON_CATEGORIES = {'primary', 'secondary', 'melee', 'arch-gun', 'arch-melee'}
ELEMENT_KR = {
    'heat': '화염', 'cold': '냉기', 'electric': '전기', 'toxin': '독성', 'blast': '폭발', 'radiation': '방사능',
    'gas': '가스', 'magnetic': '자성', 'viral': '바이러스', 'corrosive': '부식', 'impact': '충격', 'puncture': '관통',
    'slash': '베기', 'void': '보이드', 'tau': '타우',
}
PHYSICAL = {'impact', 'puncture', 'slash'}
CATEGORY_KR = {'primary': '주무기', 'secondary': '보조무기', 'melee': '근접 무기', 'arch-gun': '아크건', 'arch-melee': '아크 근접'}

MOD_PREFIX_TOKENS = {
    '프라임드', '갈바나이즈드', '갈바', '아말감', '아콘', '움브랄',
    '프라이머리', '세컨더리', '밀리', '리벤', '아케인',
    'primed', 'galvanized', 'amalgam', 'umbral',
}
COMBO_RECIPES = {
    '바이러스': ('viral', '바이러스', ('cold', 'toxin')),
    '부식': ('corrosive', '부식', ('electric', 'toxin')),
    '가스': ('gas', '가스', ('heat', 'toxin')),
    '자성': ('magnetic', '자성', ('cold', 'electric')),
    '폭발': ('blast', '폭발', ('cold', 'heat')),
    '방사능': ('radiation', '방사능', ('electric', 'heat')),
}

TOKEN = re.compile(r"[가-힣A-Za-z0-9'&\-]+")
PARTICLE = re.compile(r'(으로|에서|이랑|하고|까지|부터|은|는|이|가|을|를|에|의|로|와|과|도|만|랑|엔)$')

REMOVE_AFTER = re.compile(r'^\s*(을|를|은|는|이|가)?\s*(빼|뺀|뺄|제거|없애|없앤|떼|말고|대신|버리|내리|해제)')
CHANGE_TO_AFTER = re.compile(r'^\s*(으로|로)\s*(바꾸|바꿔|바꾼|교체|변경|갈아)')
ONLY_PARTICLE = re.compile(r'^\s*(을|를|은|는)?\s*$')
ADD_VERB = re.compile(r'넣|끼|껴|꼈|추가|달아|달면|꽂|장착|쓰면|써\s*보|바꾸|바꿔|교체|대신|빼|뺀|제거')
DECLARE = re.compile(r'꼈|끼웠|껴\s*놨|넣었|달았|맞췄|맞춰\s*놨|세팅했|구성했|장착했|이렇게|빌드\s*(는|:)|세팅\s*(은|:)|구성\s*(은|:)')
CONDITIONAL = re.compile(r'면|어때|어떨|할까|나을|낫|비교|\?')
APPLY = re.compile(r'적용|반영|^\s*(그걸로|그거로|그렇게|그\s*구성으로)\s*(해|해줘|바꿔|바꿔줘|가자|할게)')
SAVE = re.compile(r'(저장|기억)\s*(해|하자|부탁)')
CANCEL = re.compile(
    r'^\s*(?:(?:[음아어]+|그냥|아니요?|그럼)(?:\s+|[,.]\s*))*'
    r'(?:취소|됐어|안\s*할래|안\s*바꿀|원래대로|그냥\s*둘|그냥\s*둬)'
)
EXPLICIT_BUILD_PRONOUN = re.compile(r'(?:이|그|내|지금|맞춘)\s*(?:빌드|세팅|구성)')
PRONOUN = re.compile(r'이거|그거|거기서|거기에|거긴|얘|걔|이\s*무기|그\s*무기|이\s*빌드|그\s*빌드|내\s*빌드|이\s*세팅|그\s*세팅|지금\s*빌드|이\s*구성|그\s*구성|맞춘\s*구성|아까\s*맞춘|방금|아까')
TALK_TOPIC = re.compile(
    r'빌드|세팅|모딩|어때|어떰|괜찮|쓸만|쓸 만|평가|바꾸|바꿀|개선|보완|부족|아쉬|약해|강해|세져|장점|단점|'
    r'치확|치명|치피|크리|상확|상태\s*이상|멀티샷|멀샷|속성|원소|부식|바이러스|화염|냉기|전기|독성|자성|가스|폭발|방사능|'
    r'dps|딜|화력|데미지|대미지|강철의\s*길|스틸|레벨캡|그리니어|코퍼스|인페|머머|센티언트|추천|뭐\s*넣|뭘\s*넣|뭐\s*끼|뭘\s*끼|'
    r'들고\s*가|가도\s*될|써도\s*될|쓸\s*수\s*있|충분|먹힐|출격|집정관|네트라셀|아르키메디아|붙어\s*있|'
    r'리벤|아케인|연사|탄창|재장전|올리|높이', re.I)
# Words that only make sense about a build, so they may refer to it without naming the weapon.
BUILD_ONLY = re.compile(r'빌드|세팅|모딩|치확|치명타\s*확률|치피|치명타\s*배수|상확|상태\s*이상|속성|원소|구성|멀티샷|멀샷|dps|화력|딜|리벤|아케인|연사|탄창|재장전', re.I)
# These ask where to get things, which the guide and the drop tables answer.
NOT_BUILD_TALK = re.compile(r'어디서|어디가|파밍|얻|드랍|드롭|구해|구하|청사진|부품|제작|만들|파는|팔아|가격|플레|시세')
# A named boss or mode makes an unnamed question a guide question, unless it points at the build.
GUIDE_SUBJECT = re.compile(r'집정관|아콘|보스|테랄|삼돌|프로핏|익스플로이터|로팔|리치|시스터|퀘스트|미션|파밍|결속|디센디아|페리타|두비리|샤드')
FACTION_GUIDE_WORD = re.compile(r'그리니어|코퍼스|인페|센티언트|머머|약점|효과|상성|종류')

COMPARE_CUE = re.compile(r'vs\.?|비교|뭐가\s*더|어느\s*게|어떤\s*게|어느\s*쪽|어떤\s*쪽|둘\s*중|더\s*세|더\s*높|더\s*나|더\s*좋|낫|나을', re.I)
EXPLICIT_AB = re.compile(
    r'(?:^|\s)(?:1|A|a)\s*안\s*[:：\-]?\s*(.+?)\s*(?:vs\.?|VS\.?|대|,|/|그리고|랑|이랑)?\s*(?:2|B|b)\s*안\s*[:：\-]?\s*(.+)$',
    re.S,
)
OPTION_SELECT = re.compile(r'([12])\s*안(?:\s*(?:으로|로|을|를))?\s*(?:적용|반영|선택|저장|해줘|해|할게|갈게|쓸게|쓰자|가자|할래)')
CURRENT_BUILD_REF = re.compile(r'(?:현재|기존|지금|원래|내)\s*(?:빌드|세팅|구성)')
SHARED_REMOVE_SPLIT = re.compile(r'(.+?)\s*(?:넣는\s*거|끼는\s*거|쓰는\s*거|하는\s*거|거)(?:랑|이랑|와|과|하고)\s*(.+)')

TOPIC_CRIT = re.compile(r'치명|치확|치피|크리', re.I)
TOPIC_STATUS = re.compile(r'상태\s*이상|상확')
TOPIC_ELEMENT = re.compile(r'속성|원소|부식|바이러스|화염|냉기|전기|독성|자성|가스|폭발|방사능')
TOPIC_DAMAGE = re.compile(r'dps|딜|화력|데미지|대미지', re.I)


def _compact(text: str) -> str:
    return re.sub(r'[^0-9a-z가-힣]', '', str(text).lower())


def _strip_particle(word: str) -> str:
    stripped = PARTICLE.sub('', word)
    return stripped if len(stripped) >= 2 else word


def _tokens(text: str) -> List[Tuple[int, int, str]]:
    return [(m.start(), m.end(), m.group(0)) for m in TOKEN.finditer(text)]


def _pct(value: float) -> str:
    return f"{value * 100:.1f}".rstrip('0').rstrip('.') + '%'


def _num(value: float) -> str:
    return f"{value:,.0f}"


def _ratio(value: float) -> str:
    return f"{value:.2f}".rstrip('0').rstrip('.')


def _gain(before: float, after: float) -> str:
    if before <= 0:
        return ''
    change = (after - before) / before * 100.0
    return ' (변화 없음)' if abs(change) < 0.05 else f" ({change:+.1f}%)"


class WeaponChat:
    def __init__(self, orchestrator: Any, aliases_path: str = ALIASES_PATH):
        self.orc = orchestrator
        self.turn = 0
        # {'build': dict, 'saved': bool, 'turn': int}: the weapon being talked about.
        self.focus: Optional[Dict[str, Any]] = None
        # {'build': dict, 'saved': bool, 'turn': int, 'base': dict}: a what-if waiting for "적용".
        self.pending: Optional[Dict[str, Any]] = None
        # {'options': [dict, dict], 'labels': [str, str], 'saved': bool, 'turn': int, 'weapon': str}
        self.pending_compare: Optional[Dict[str, Any]] = None
        path = get_path(aliases_path) if not os.path.isabs(aliases_path) else aliases_path
        self.aliases = self._load_aliases(path)
        self._pools: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _load_aliases(path: str) -> Dict[str, List[str]]:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        return {_compact(k): list(v) for k, v in (data.get('aliases') or {}).items() if isinstance(v, list)}

    # --- State ---

    @property
    def diag(self) -> Optional[Any]:
        diag = getattr(self.orc, 'diagnoser', None)
        if diag is None or not hasattr(diag, 'indexer') or not hasattr(diag, 'build_store'):
            return None
        return diag

    def tick(self) -> None:
        self.turn += 1

    def set_focus(self, build: Dict[str, Any], saved: bool = True) -> None:
        self.focus = {'build': build, 'saved': saved, 'turn': self.turn}
        if self.pending and self.pending['build']['weapon'] != build['weapon']:
            self.pending = None
        if self.pending_compare and self.pending_compare['weapon'] != build['weapon']:
            self.pending_compare = None

    def focus_build(self) -> Optional[Dict[str, Any]]:
        if self.focus and self.turn - self.focus['turn'] <= FOCUS_TTL_TURNS:
            return self.focus['build']
        return None

    def focus_hint(self) -> Optional[str]:
        """A line for other prompts, so smalltalk can remember which weapon was just discussed."""
        build = self.focus_build()
        if not build:
            return None
        state = '저장된 빌드' if self.focus['saved'] else '채팅으로 맞춘 빌드, 저장 전'
        return f"[지금 이야기 중인 무기: {self._weapon_label(build)} ({state})]"

    def focus_name(self) -> Optional[str]:
        build = self.focus_build()
        return self._weapon_label(build) if build else None

    def describe_focus(self) -> str:
        """The build under discussion as slot lines, for "뭐 꼈어?" about a build not saved yet."""
        build = self.focus_build()
        if not build:
            return "지금 이야기 중인 빌드가 없습니다."
        state = "저장된 빌드" if self.focus['saved'] else "채팅으로 맞춘 구성, 아직 저장 전"
        return "\n".join([f"**{self._weapon_label(build)}** ({state})", *self._slot_lines(build)])

    def _pending_live(self) -> bool:
        return bool(self.pending) and self.turn - self.pending['turn'] <= FOCUS_TTL_TURNS

    def _compare_live(self) -> bool:
        return bool(self.pending_compare) and self.turn - self.pending_compare['turn'] <= FOCUS_TTL_TURNS

    # --- Names ---

    @staticmethod
    def _weapon_label(build_or_meta: Dict[str, Any]) -> str:
        return build_or_meta.get('kr_name') or build_or_meta.get('weapon') or build_or_meta.get('name', '')

    def _mod_label(self, name: str) -> str:
        if name == RIVEN_MOD:
            return '리벤 모드'
        diag = self.diag
        mod = diag.indexer.mods_index.get(name.lower()) if diag else None
        return (mod or {}).get('kr_name') or name

    def _find_weapon(self, text: str) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, int]]]:
        """The weapon named in the text and where it sits, so its words are not read as mods."""
        indexer = self.diag.indexer
        toks = _tokens(text)
        focus = self.focus_build()
        focus_meta = self._meta(focus['weapon']) if (focus and focus.get('weapon')) else None
        focus_exact = self._pool(focus_meta)['exact'] if focus_meta else {}
        for size in (3, 2, 1):
            for i in range(len(toks) - size + 1):
                window = toks[i:i + size]
                raw = ''.join(t[2] for t in window)
                keys = [raw, ''.join(t[2] for t in window[:-1]) + _strip_particle(window[-1][2])]
                for key in dict.fromkeys(keys):
                    if len(key) < 2:
                        continue
                    if size == 1 and key.lower() in MOD_PREFIX_TOKENS:
                        continue
                    meta = indexer.match_weapon_strict(key, min_ratio=WEAPON_MIN_RATIO)
                    if meta and str(meta.get('category', '')).lower() in WEAPON_CATEGORIES:
                        if size == 1 and focus_exact:
                            ck = _compact(key)
                            exact_weapon = ck in (_compact(meta.get('name', '')), _compact(meta.get('kr_name', '')))
                            if not exact_weapon and any(m.startswith(ck) for m in focus_exact):
                                continue
                        return meta, (window[0][0], window[-1][1])
        return None, None

    def _meta(self, weapon: str) -> Dict[str, Any]:
        return self.diag.indexer.weapons_index.get(weapon.lower()) or {'name': weapon}

    # --- Mods named in chat ---

    def _pool(self, w_meta: Dict[str, Any]) -> Dict[str, Any]:
        cached = self._pools.get(w_meta['name'])
        if cached is not None:
            return cached
        diag = self.diag
        engine = getattr(diag, 'damage_engine', None)
        mods: Dict[str, Dict[str, Any]] = {}
        for _, name in diag.mod_choices(w_meta):
            mod = diag.indexer.mods_index.get(name.lower())
            if not mod or mod.get('is_arcane'):
                continue
            if engine is not None and not engine.is_mod_compatible(w_meta, mod):
                continue
            mods[name] = mod
        exact: Dict[str, str] = {}
        for name, mod in mods.items():
            for label in (name, mod.get('kr_name')):
                if label:
                    exact.setdefault(_compact(label), name)
        jamo = [(decompose_hangul(_compact(mod.get('kr_name') or name)), name) for name, mod in mods.items()]
        pool = {'mods': mods, 'exact': exact, 'jamo': jamo}
        self._pools[w_meta['name']] = pool
        return pool

    def _lookup(self, key: str, pool: Dict[str, Any]) -> Optional[str]:
        for name in self.aliases.get(key, []):
            if name == RIVEN_MOD or name in pool['mods']:
                return name
        return pool['exact'].get(key)

    @staticmethod
    def _joined(text: str, window: List[Tuple[int, int, str]]) -> bool:
        """Words of one name sit next to each other: "스플릿 체임버", not "서레이션, 스플릿"."""
        return all(not text[a[1]:b[0]].strip() for a, b in zip(window, window[1:]))

    @staticmethod
    def _window_keys(window: List[Tuple[int, int, str]]) -> List[Tuple[str, str]]:
        """(key, particle) pairs: the words as typed, then without the last word's particle ("체임버를")."""
        last = window[-1][2]
        stem = _strip_particle(last)
        raw = _compact(''.join(t[2] for t in window))
        keys = [(raw, '')]
        if stem != last:
            keys.append((_compact(''.join(t[2] for t in window[:-1]) + stem), last[len(stem):]))
        return keys

    def _fuzzy(self, text: str, toks: List[Tuple[int, int, str]], i: int, pool: Dict[str, Any]) -> Optional[Tuple[int, str, str]]:
        best: Optional[Tuple[float, int, str, str]] = None
        for size in range(min(3, len(toks) - i), 0, -1):
            window = toks[i:i + size]
            if not self._joined(text, window):
                continue
            for key, particle in self._window_keys(window):
                if len(key) < FUZZY_MIN_CHARS:
                    continue
                decomposed = decompose_hangul(key)
                for jamo, name in pool['jamo']:
                    if abs(len(jamo) - len(decomposed)) > 3:
                        continue
                    score = fuzz.ratio(decomposed, jamo)
                    if score >= FUZZY_MIN_RATIO and (best is None or (score, size) > (best[0], best[1])):
                        best = (score, size, name, particle)
        return (best[1], best[2], best[3]) if best else None

    def find_mods(self, text: str, w_meta: Dict[str, Any], skip: Optional[Tuple[int, int]] = None) -> List[Dict[str, Any]]:
        """Mods named in the text that this weapon can equip, in the order they appear.

        'particle' keeps what was cut off the name ("로" of "헤비 칼리버로"), since it tells add from remove.
        """
        pool = self._pool(w_meta)
        toks = [t for t in _tokens(text) if not (skip and t[0] < skip[1] and t[1] > skip[0])]
        found, i = [], 0
        while i < len(toks):
            hit = None
            for size in range(min(MAX_WINDOW_TOKENS, len(toks) - i), 0, -1):
                window = toks[i:i + size]
                if size > 1 and not self._joined(text, window):
                    continue
                for key, particle in self._window_keys(window):
                    name = self._lookup(key, pool)
                    if name:
                        hit = (size, name, particle)
                        break
                if hit:
                    break
            hit = hit or self._fuzzy(text, toks, i, pool)
            if hit:
                size, name, particle = hit
                found.append({'start': toks[i][0], 'end': toks[i + size - 1][1], 'name': name, 'particle': particle})
                i += size
            else:
                i += 1
        return found

    @staticmethod
    def _roles(text: str, mentions: List[Dict[str, Any]]) -> List[str]:
        """'remove' or 'add' for each mention: "A 빼고 B", "A 대신 B", "A를 B로 바꾸면"."""
        roles: List[str] = []
        afters: List[str] = []
        for idx, mention in enumerate(mentions):
            end = mentions[idx + 1]['start'] if idx + 1 < len(mentions) else len(text)
            after = mention.get('particle', '') + text[mention['end']:end]
            afters.append(after)
            if REMOVE_AFTER.match(after):
                roles.append('remove')
            elif CHANGE_TO_AFTER.match(after):
                # In "A를 B로 바꾸면" the mods just before B, joined to it by a bare particle, go out.
                j = idx - 1
                while j >= 0 and roles[j] == 'add?' and ONLY_PARTICLE.match(afters[j]):
                    roles[j] = 'remove'
                    j -= 1
                roles.append('add')
            else:
                roles.append('add?')
        return ['add' if r == 'add?' else r for r in roles]

    # --- Builds and numbers ---

    def _base_build(self, w_meta: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], bool]:
        """The build a change applies to: the one under discussion, else the saved one."""
        build = self.focus_build()
        if build and build['weapon'].lower() == w_meta['name'].lower():
            return build, self.focus['saved']
        stored = self.diag.build_store.get_build(w_meta['name'])
        return (stored, True) if stored else (None, False)

    def _evaluate(self, build: Dict[str, Any]) -> Dict[str, Any]:
        return self.diag.evaluate_saved_build(build)

    def _mod_objs(self, build: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [m for m in self.diag._resolve_build_mods(build) if m.get('name') != RIVEN_MOD]

    def _slot_lines(self, build: Dict[str, Any]) -> List[str]:
        slots = build.get('slots', {})
        label = lambda s: self._mod_label(slots[s]) if slots.get(s) else '(빈 칸)'
        lines = []
        if slots.get('stance'):
            lines.append(f"• 스탠스: {label('stance')}")
        if slots.get('exilus'):
            lines.append(f"• 엑실러스: {label('exilus')}")
        lines.append("• 1행: " + " / ".join(label(s) for s in GRID_SLOTS[:4]))
        lines.append("• 2행: " + " / ".join(label(s) for s in GRID_SLOTS[4:]))
        if build.get('arcane'):
            arcane = self.diag._arcane_info(build['arcane']) if hasattr(self.diag, '_arcane_info') else None
            lines.append(f"• 아케인: {(arcane or {}).get('kr_name') or build['arcane']}")
        return lines

    @staticmethod
    def _element_text(metrics: Dict[str, Any]) -> str:
        shares = ((metrics.get('elements') or {}).get('shares')) or {}
        parts = [f"{ELEMENT_KR.get(t, t)} {_pct(v)}" for t, v in sorted(shares.items(), key=lambda kv: kv[1], reverse=True) if v >= 0.005]
        return ", ".join(parts[:5]) or "정보 없음"

    @staticmethod
    def _combos(metrics: Dict[str, Any]) -> List[str]:
        pairs = ((metrics.get('elements') or {}).get('pairs')) or []
        return [f"{ELEMENT_KR.get(a, a)}+{ELEMENT_KR.get(b, b)}→{ELEMENT_KR.get(n, n)}" for a, b, n in pairs]

    def _stat_lines(self, metrics: Dict[str, Any], w_meta: Dict[str, Any]) -> List[str]:
        is_melee = str(w_meta.get('category', '')).lower() in ('melee', 'arch-melee')
        crit = f"치명타 {_pct(metrics.get('final_cc', 0))} ×{_ratio(metrics.get('final_cd', 0))}"
        status = f"상태이상 {_pct(metrics.get('final_status', 0))}"
        rate = f"{'공격 속도' if is_melee else '연사'} {_ratio(metrics.get('final_fr', 0))}"
        parts = [crit, status, rate] if is_melee else [crit, status, f"멀티샷 {_ratio(metrics.get('final_ms', 1))}", rate]
        lines = ["• " + " / ".join(parts), f"• 속성: {self._element_text(metrics)}"]
        lines.append(f"• 지속 DPS `{_num(metrics.get('sustained_dps', 0))}` / 순간 DPS `{_num(metrics.get('burst_dps', 0))}`")
        return lines

    def observations(self, build: Dict[str, Any], metrics: Dict[str, Any], w_meta: Dict[str, Any]) -> List[str]:
        """Plain facts about the build that a player would point out first. No advice beyond the facts."""
        notes = []
        mods = self._mod_objs(build)
        slots = build.get('slots', {})
        is_melee = str(w_meta.get('category', '')).lower() in ('melee', 'arch-melee')
        total = lambda key: sum(float(m.get(key) or 0.0) for m in mods)
        empty = sum(1 for s in GRID_SLOTS if not slots.get(s))
        if empty:
            notes.append(f"모드 칸 {empty}개가 비어 있습니다.")
        incompatible = metrics.get('incompatible_mods') or []
        if incompatible:
            names = [self._mod_label(m if isinstance(m, str) else m.get('name', '')) for m in incompatible]
            notes.append(f"이 무기에 적용되지 않는 모드가 있습니다: {', '.join(names)}.")
        if RIVEN_MOD in slots.values() and not build.get('riven'):
            notes.append("리벤 수치를 몰라 리벤은 계산에서 빠졌습니다.")
        if total('damage') <= 0:
            notes.append("기본 피해를 올리는 모드가 없습니다.")
        if not is_melee and total('multishot') <= 0:
            notes.append("멀티샷 모드가 없습니다.")
        cc, base_cc = float(metrics.get('final_cc', 0)), float(w_meta.get('crit_chance') or 0)
        has_crit_mods = total('crit_chance') > 0 or total('crit_damage') > 0
        if has_crit_mods and cc < 0.25:
            notes.append(f"치명타 모드가 있지만 최종 치명타 확률이 {_pct(cc)}라 효율이 낮습니다.")
        elif cc >= 1.0:
            notes.append(f"치명타 확률이 {_pct(cc)}라 모든 공격이 치명타이고, 넘는 만큼 한 단계 높은 치명타가 나옵니다.")
        elif not has_crit_mods and base_cc >= 0.25:
            notes.append(f"기본 치명타 확률이 {_pct(base_cc)}로 높은 편인데 치명타 모드가 없습니다.")
        status, base_status = float(metrics.get('final_status', 0)), float(w_meta.get('status_chance') or 0)
        if status >= 1.0:
            notes.append(f"상태이상 확률이 {_pct(status)}라 매 공격에 상태이상이 걸립니다.")
        elif total('status') <= 0 and base_status >= 0.3:
            notes.append(f"기본 상태이상 확률이 {_pct(base_status)}로 높은 편인데 상태이상 확률 모드가 없습니다.")
        shares = ((metrics.get('elements') or {}).get('shares')) or {}
        if shares and all(t in PHYSICAL for t, v in shares.items() if v > 0.005):
            notes.append("속성 모드가 없어 물리 피해만 들어갑니다.")
        combos = self._combos(metrics)
        if combos:
            notes.append(f"속성 합성: {', '.join(combos)}.")
        return notes

    def sheet(self, build: Dict[str, Any], metrics: Dict[str, Any], w_meta: Dict[str, Any], saved: bool) -> str:
        """Everything the model may say about the weapon, as plain lines."""
        category = CATEGORY_KR.get(str(w_meta.get('category', '')).lower(), w_meta.get('category', ''))
        base = (f"피해 {_ratio(float(w_meta.get('total_damage') or 0))}, 치명타 {_pct(float(w_meta.get('crit_chance') or 0))} "
                f"×{_ratio(float(w_meta.get('crit_mult') or 0))}, 상태이상 {_pct(float(w_meta.get('status_chance') or 0))}, "
                f"연사 {_ratio(float(w_meta.get('fire_rate') or 0))}")
        lines = [
            f"[무기] {self._weapon_label(build)} ({build['weapon']}) / {category} {w_meta.get('type') or ''}".rstrip(),
            f"[빌드 출처] {'저장된 빌드' if saved else '채팅으로 맞춘 빌드 (저장 전)'}, 모드는 최대 랭크로 계산",
            f"[코덱스 기본값] {base}",
            "[장착 모드]",
            *self._slot_lines(build),
            "[모드 적용 후]",
            *self._stat_lines(metrics, w_meta),
            f"• 최고점 `{_num(metrics.get('max_crit_hit', 0))}` / 최저점 `{_num(metrics.get('min_hit', 0))}`",
        ]
        full = metrics.get('full_stack') or {}
        if full.get('assumptions'):
            lines.append(f"• 풀스택 추정 순간 DPS `{_num(full.get('burst_dps', 0))}` ({', '.join(full['assumptions'])})")
        notes = self.observations(build, metrics, w_meta)
        if notes:
            lines.append("[진단]")
            lines.extend(f"- {n}" for n in notes)
        return "\n".join(lines)

    def _elemental_combo_hint(self, text: str, metrics: Dict[str, Any]) -> Optional[str]:
        """Grounds combo questions ('바이러스 만들려면 뭐 넣어야 해?') in the build's current elements."""
        for kw, (combo_key, combo_kr, (elem_a, elem_b)) in COMBO_RECIPES.items():
            if kw not in text:
                continue
            shares = ((metrics.get('elements') or {}).get('shares')) or {}
            active = {t for t, v in shares.items() if v >= 0.005}
            kr_a, kr_b = ELEMENT_KR.get(elem_a, elem_a), ELEMENT_KR.get(elem_b, elem_b)
            if combo_key in active:
                return f"현재 빌드에 이미 {combo_kr}({kr_a}+{kr_b}) 속성이 합성되어 있습니다."
            has_a, has_b = elem_a in active, elem_b in active
            if has_a and not has_b:
                return f"현재 빌드에 {kr_a} 속성이 이미 있으므로 {kr_b} 속성 모드를 추가하면 {combo_kr}가 합성됩니다."
            if has_b and not has_a:
                return f"현재 빌드에 {kr_b} 속성이 이미 있으므로 {kr_a} 속성 모드를 추가하면 {combo_kr}가 합성됩니다."
            return f"{combo_kr} 속성을 만들려면 {kr_a} 모드와 {kr_b} 모드를 함께 장착해야 합니다."
        return None

    # --- Model helpers ---

    def _model_lines(self, system_prompt: str, user_prompt: str, known: str, query: str, max_lines: int) -> Tuple[str, Optional[str]]:
        """The model's sentences with invented numbers removed, and its mood tag."""
        response = self.orc._call_llm(system_prompt, user_prompt, temperature=0.4)
        if not response:
            return "", None
        tag = re.search(r'\[MOOD:[^\]]*\]', response)
        seen, lines = set(), []
        for line in re.sub(r'\[MOOD:[^\]]*\]', '', response).splitlines():
            line = line.strip()
            if line and line not in seen and not line.startswith(('|', '#')):
                seen.add(line)
                lines.append(line)
        text = self.orc._without_invented_numbers("\n".join(lines), known, query)
        kept = [l for l in text.splitlines() if l.strip()][:max_lines]
        return "\n".join(kept), (tag.group(0) if tag else None)

    def _system_prompt(self, task: str) -> str:
        from scripts.llm_orchestrator import CONVERSATION_STYLE, MOOD_INSTRUCTION
        persona = self.orc._persona_prompt() or "당신은 워프레임 함선의 인공지능 세팔론 오디스입니다."
        return f"{persona}\n{MOOD_INSTRUCTION}\n{CONVERSATION_STYLE}\n{task}"

    def _lead(self, query: str, facts: str, default: str) -> Tuple[str, Optional[str]]:
        task = (
            "오퍼레이터가 무기 모드 구성을 바꿔 보았고, 시스템이 계산한 결과가 [계산 결과]에 있습니다. "
            "결과를 본 소감을 1~2문장으로 말하세요. 숫자는 [계산 결과]에 있는 것만 그대로 쓰고, 표나 목록은 쓰지 마세요."
        )
        text, tag = self._model_lines(self._system_prompt(task), f"[계산 결과]\n{facts}\n\n오퍼레이터: {query}", facts, query, 2)
        return (text or default), tag

    def _reply(self, query: str, report: str, reply_type: str, mood_tag: Optional[str] = None, **extra) -> Dict[str, Any]:
        parsed = self.orc.emotion_parser.parse(f"{mood_tag or ''} {report}".strip())
        clean = parsed.get('clean_text', report)
        self.orc.memory.add_turn(query, clean)
        return {'type': reply_type, 'report': clean, 'mood': parsed.get('mood', 'tactical'),
                'intensity': parsed.get('intensity', 1), **extra}

    # --- Commands: set up a build, compare options, try a change, apply, save ---

    def _build_from_mods(
        self, w_meta: Dict[str, Any], mods: List[str], previous: Optional[Dict[str, Any]] = None
    ) -> Tuple[Dict[str, Any], List[str]]:
        """Constructs a fresh draft build from an ordered list of mod names."""
        previous = previous or {}
        slots = dict(zip(GRID_SLOTS, mods[:8]))
        notes = []
        if len(mods) > 8:
            slots['exilus'] = mods[8]
            notes.append(f"9번째로 말씀하신 {self._mod_label(mods[8])}은(는) 엑실러스 칸에 넣었습니다.")
        if len(mods) > 9:
            notes.append("칸이 모자라 " + ", ".join(self._mod_label(m) for m in mods[9:]) + "은(는) 넣지 못했습니다.")
        has_riven = RIVEN_MOD in slots.values()
        build = {
            'weapon': w_meta['name'], 'kr_name': w_meta.get('kr_name', ''), 'category': w_meta.get('category', ''),
            'slots': slots, 'extra': [], 'arcane': previous.get('arcane'), 'panel': previous.get('panel') or {},
            'panel_has_riven': has_riven, 'riven': previous.get('riven') if has_riven else None, 'source': 'chat',
        }
        return build, notes

    def _apply_mod_changes(
        self, base: Dict[str, Any], adds: List[str], removes: List[str]
    ) -> Tuple[Dict[str, Any], List[str], List[str], List[str], Optional[str]]:
        """Applies remove/add mod lists to a cloned build without mutating base."""
        new = copy.deepcopy(base)
        new.setdefault('slots', {})
        notes, freed, removed, placed = [], [], [], []
        for mod in removes:
            slot = next((s for s, n in new['slots'].items() if n == mod and s != 'stance'), None)
            if slot:
                del new['slots'][slot]
                freed.append(slot)
                removed.append(mod)
            else:
                notes.append(f"{self._mod_label(mod)}은(는) 지금 빌드에 없습니다.")
        for mod in adds:
            if mod in new['slots'].values():
                notes.append(f"{self._mod_label(mod)}은(는) 이미 장착되어 있습니다.")
                continue
            slot = freed.pop(0) if freed else next((s for s in GRID_SLOTS if not new['slots'].get(s)), None)
            if slot is None:
                return new, removed, placed, notes, self._mod_label(mod)
            new['slots'][slot] = mod
            placed.append(mod)
        new['panel_has_riven'] = RIVEN_MOD in new['slots'].values()
        if new['panel_has_riven'] and not new.get('riven'):
            notes.append("리벤 수치를 몰라 리벤은 계산에서 빠집니다.")
        return new, removed, placed, notes, None

    @staticmethod
    def _split_compare_clauses(text: str, span: Optional[Tuple[int, int]]) -> Optional[Tuple[str, str]]:
        """Splits a 2-option comparison query into (clause_1, clause_2)."""
        body = (text[:span[0]] + ' ' + text[span[1]:]).strip() if span else text.strip()
        m_ab = EXPLICIT_AB.search(body)
        if m_ab:
            return m_ab.group(1).strip(), m_ab.group(2).strip()
        if not COMPARE_CUE.search(body):
            return None
        parts = re.split(r'\s+(?:vs\.?|대)\s+', body, maxsplit=1, flags=re.I)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            return parts[0].strip(), parts[1].strip()
        m_cand = SHARED_REMOVE_SPLIT.search(body)
        if m_cand:
            return m_cand.group(1).strip(), m_cand.group(2).strip()
        return None

    def _try_compare(
        self, query: str, text: str, target: Dict[str, Any], span: Optional[Tuple[int, int]]
    ) -> Optional[Dict[str, Any]]:
        split = self._split_compare_clauses(text, span)
        if not split:
            return None
        clause_1, clause_2 = split
        mentions_1 = self.find_mods(clause_1, target)
        mentions_2 = self.find_mods(clause_2, target)
        base, saved = self._base_build(target)

        use_current_1 = not mentions_1 and bool(CURRENT_BUILD_REF.search(clause_1)) and base is not None
        use_current_2 = not mentions_2 and bool(CURRENT_BUILD_REF.search(clause_2)) and base is not None
        if (not mentions_1 and not use_current_1) or (not mentions_2 and not use_current_2):
            return None

        roles_1 = self._roles(clause_1, mentions_1)
        roles_2 = self._roles(clause_2, mentions_2)
        adds_1 = list(dict.fromkeys(m['name'] for m, r in zip(mentions_1, roles_1) if r == 'add'))
        rems_1 = list(dict.fromkeys(m['name'] for m, r in zip(mentions_1, roles_1) if r == 'remove'))
        adds_2 = list(dict.fromkeys(m['name'] for m, r in zip(mentions_2, roles_2) if r == 'add'))
        rems_2 = list(dict.fromkeys(m['name'] for m, r in zip(mentions_2, roles_2) if r == 'remove'))

        is_full_ab = (
            not rems_1 and not rems_2
            and len(adds_1) >= 2 and len(adds_2) >= 2
            and not use_current_1 and not use_current_2
        )

        if is_full_ab:
            build_1, notes_1 = self._build_from_mods(target, adds_1, base)
            build_2, notes_2 = self._build_from_mods(target, adds_2, base)
            desc_1 = " / ".join(self._mod_label(m) for m in adds_1)
            desc_2 = " / ".join(self._mod_label(m) for m in adds_2)
            all_notes = notes_1 + notes_2
            return self.compare_options(query, target, build_1, build_2, desc_1, desc_2, None, False, all_notes)

        if base is None:
            name = self._weapon_label(target)
            return self._reply(query, (
                f"아직 {name} 빌드를 모릅니다. 두 구성을 각각 모드 목록으로 알려주시거나 "
                f"(예: '{name} 1안: 세레, 스챔 vs 2안: 세레, 해머 샷'), 모딩 화면을 먼저 스캔해 주십시오."
            ), 'WEAPON_TALK')

        # Candidate-mod branch comparison on base: share a leading removal ("래비지 빼고 A랑 B 중").
        if rems_1 and adds_1 and not rems_2 and adds_2:
            rems_2 = list(rems_1)

        if use_current_1:
            build_1, rem_1, add_1, n1, ov1 = copy.deepcopy(base), [], [], [], None
        else:
            build_1, rem_1, add_1, n1, ov1 = self._apply_mod_changes(base, adds_1, rems_1)
        if use_current_2:
            build_2, rem_2, add_2, n2, ov2 = copy.deepcopy(base), [], [], [], None
        else:
            build_2, rem_2, add_2, n2, ov2 = self._apply_mod_changes(base, adds_2, rems_2)

        if ov1 or ov2:
            name = self._weapon_label(base)
            return self._reply(query, f"{name} 빌드에 빈 칸이 없어 {ov1 or ov2}을(를) 추가 비교할 수 없습니다. 뺄 모드도 함께 말씀해 주십시오.", 'WEAPON_TALK')

        def _change_label(rem: List[str], add: List[str], fallback: str) -> str:
            parts = []
            if rem:
                parts.append("빼기: " + ", ".join(self._mod_label(m) for m in rem))
            if add:
                parts.append("넣기: " + ", ".join(self._mod_label(m) for m in add))
            return " / ".join(parts) if parts else fallback

        desc_1 = _change_label(rem_1, add_1, "현재 구성 유지")
        desc_2 = _change_label(rem_2, add_2, "현재 구성 유지")
        return self.compare_options(query, target, build_1, build_2, desc_1, desc_2, base, saved, n1 + n2)

    def compare_options(
        self,
        query: str,
        w_meta: Dict[str, Any],
        build_1: Dict[str, Any],
        build_2: Dict[str, Any],
        desc_1: str,
        desc_2: str,
        base: Optional[Dict[str, Any]],
        saved: bool,
        notes: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Evaluates two build candidates side-by-side and stores them for quick apply."""
        name = self._weapon_label(w_meta)
        m1, m2 = self._evaluate(build_1), self._evaluate(build_2)
        s1, s2 = float(m1.get('sustained_dps', 0)), float(m2.get('sustained_dps', 0))
        b1, b2 = float(m1.get('burst_dps', 0)), float(m2.get('burst_dps', 0))
        winner_idx = 0 if s1 > s2 or (s1 == s2 and b1 >= b2) else 1
        tie = abs(s1 - s2) < 0.5 and abs(b1 - b2) < 0.5

        if base is not None:
            self.set_focus(base, saved)
        else:
            self.set_focus(build_1 if winner_idx == 0 else build_2, saved=False)
        self.pending = None
        self.pending_compare = {
            'options': [build_1, build_2],
            'labels': [desc_1, desc_2],
            'saved': saved if base is not None else False,
            'turn': self.turn,
            'weapon': w_meta['name'],
        }

        def _opt_lines(idx: int, desc: str, m: Dict[str, Any]) -> List[str]:
            return [
                f"• **{idx}안** ({desc})",
                f"  지속 DPS `{_num(m.get('sustained_dps', 0))}` / 순간 DPS `{_num(m.get('burst_dps', 0))}` | "
                f"치명타 {_pct(m.get('final_cc', 0))} ×{_ratio(m.get('final_cd', 0))} | 상태이상 {_pct(m.get('final_status', 0))} | "
                f"속성 {self._element_text(m)}",
            ]

        if tie:
            verdict_line = "⚖️ 두 구성의 기대 DPS가 동일합니다."
            default_lead = f"{name} 1안과 2안의 DPS가 같습니다."
        else:
            win_num, lose_dps, win_dps = (1, s2, s1) if winner_idx == 0 else (2, s1, s2)
            diff_txt = _gain(lose_dps, win_dps)
            verdict_line = f"🏆 **승자: {win_num}안** (지속 DPS 기준 `{_num(win_dps)}` vs `{_num(lose_dps)}`{diff_txt})"
            default_lead = f"{name} 기준 {win_num}안이 지속 DPS `{_num(win_dps)}`로 더 높습니다."

        rows = [
            f"⚔️ **[{name} 1안 vs 2안 모딩 비교]**",
            *_opt_lines(1, desc_1, m1),
            *_opt_lines(2, desc_2, m2),
            verdict_line,
        ]
        for n in dict.fromkeys(notes or []):
            rows.append(f"📝 {n}")
        rows.append("✅ 선택하려면 '1안 적용해줘' / '2안 적용해줘'라고 말씀하시거나 아래 버튼을 눌러 주십시오.")
        facts = "\n".join(rows)
        lead, tag = self._lead(query, facts, default_lead)
        return self._reply(
            query, f"{lead}\n\n{facts}", 'BUILD_COMPARE', tag,
            weapon=w_meta['name'], options=[desc_1, desc_2],
        )

    def apply_option(self, index: int, query: Optional[str] = None, save: bool = False) -> Dict[str, Any]:
        """Applies option 0 or 1 from the latest 1안 vs 2안 comparison."""
        cmp_data, self.pending_compare = self.pending_compare, None
        if not cmp_data or not (0 <= index < len(cmp_data.get('options', []))):
            return self._reply(query or '적용', "적용할 비교안이 없습니다.", 'WEAPON_TALK')
        build = cmp_data['options'][index]
        opt_num = index + 1
        name = self._weapon_label(build)
        if save or cmp_data.get('saved'):
            self.diag.build_store.save_build(build)
            self.set_focus(self.diag.build_store.get_build(build['weapon']) or build, saved=True)
            return self._reply(query or f'{opt_num}안 적용', f"💾 {name} 빌드를 {opt_num}안 구성으로 저장했습니다.",
                               'BUILD_SAVED', weapon=build['weapon'])
        self.set_focus(build, saved=False)
        return self._reply(
            query or f'{opt_num}안 적용',
            f"✅ {name} 빌드를 {opt_num}안 구성으로 맞췄습니다. 기억해 두려면 '저장해줘'라고 말씀해 주십시오.",
            'BUILD_DRAFT', weapon=build['weapon'],
        )

    def handle_command(self, query: str) -> Optional[Dict[str, Any]]:
        if self.diag is None:
            return None
        text = query.strip()
        if (self._pending_live() or self._compare_live()) and CANCEL.match(text) and not OPTION_SELECT.search(text):
            self.pending = None
            self.pending_compare = None
            return self._reply(query, "알겠습니다. 빌드는 바꾸지 않고 그대로 두겠습니다.", 'WEAPON_TALK')

        if self._compare_live() and not COMPARE_CUE.search(text):
            m_opt = OPTION_SELECT.search(text)
            if m_opt:
                return self.apply_option(int(m_opt.group(1)) - 1, query, save=bool(SAVE.search(text)))

        weapon, span = self._find_weapon(text)
        focus = self.focus_build()
        target = weapon or (self._meta(focus['weapon']) if focus else None)
        if target:
            compared = self._try_compare(query, text, target, span if weapon else None)
            if compared:
                return compared

        mentions = self.find_mods(text, target, span) if target else []

        if not mentions:
            if self._pending_live() and APPLY.search(text):
                return self.apply_pending(query)
            if focus and SAVE.search(text) and not re.search(r'숙제|할\s*일|목록', text):
                return self.save_focus(query)
            return None

        roles = self._roles(text, mentions)
        adds = list(dict.fromkeys(m['name'] for m, r in zip(mentions, roles) if r == 'add'))
        removes = list(dict.fromkeys(m['name'] for m, r in zip(mentions, roles) if r == 'remove'))
        base, saved = self._base_build(target)
        declares = bool(DECLARE.search(text))
        acts = bool(ADD_VERB.search(text)) or declares
        listed = acts or ',' in text or ':' in text or len(adds) >= 4
        if len(adds) >= MIN_SETUP_MODS and not removes and listed and (declares or base is None or not CONDITIONAL.search(text)):
            return self.setup_build(query, target, adds)
        if base is not None and acts:
            return self.what_if(query, target, base, saved, adds, removes)
        if base is None and acts:
            name = self._weapon_label(target)
            return self._reply(query, (
                f"아직 {name} 빌드를 모릅니다. 모딩 화면을 스캔하시거나 "
                f"'{name} 빌드: 서레이션, 스플릿 체임버, …'처럼 모드를 모두 알려 주시면 그 구성으로 계산하겠습니다."
            ), 'WEAPON_TALK')
        return None

    def setup_build(self, query: str, w_meta: Dict[str, Any], mods: List[str]) -> Dict[str, Any]:
        previous, _ = self._base_build(w_meta)
        build, notes = self._build_from_mods(w_meta, mods, previous)
        metrics = self._evaluate(build)
        self.set_focus(build, saved=False)
        self.pending = None
        self.pending_compare = None
        name = self._weapon_label(build)
        observations = self.observations(build, metrics, w_meta)
        body = [f"🛠️ **[{name} 빌드 맞춤]** (채팅으로 맞춘 구성, 아직 저장 전)", *self._slot_lines(build), *self._stat_lines(metrics, w_meta)]
        body += [f"📝 {n}" for n in (notes + observations)[:MAX_NOTES + len(notes)]]
        body.append("💾 이 구성을 기억해 두려면 '저장해줘'라고 말씀하시거나 아래 버튼을 눌러 주십시오.")
        facts = "\n".join(body)
        lead, tag = self._lead(query, facts, f"알려주신 구성으로 {name} 빌드를 맞춰 계산했습니다.")
        return self._reply(query, f"{lead}\n\n{facts}", 'BUILD_DRAFT', tag, weapon=build['weapon'])

    def what_if(self, query: str, w_meta: Dict[str, Any], base: Dict[str, Any], saved: bool,
                adds: List[str], removes: List[str]) -> Dict[str, Any]:
        name = self._weapon_label(base)
        new, removed, placed, notes, overflow = self._apply_mod_changes(base, adds, removes)
        if overflow:
            current = ", ".join(self._mod_label(new['slots'][s]) for s in GRID_SLOTS if new['slots'].get(s))
            self.set_focus(base, saved)
            return self._reply(query, (
                f"{name} 빌드에 빈 칸이 없습니다. {overflow}을(를) 넣으려면 뺄 모드도 함께 말씀해 주십시오. "
                f"(예: '{self._mod_label(new['slots'][GRID_SLOTS[0]])} 빼고 {overflow} 넣으면?')\n• 지금 구성: {current}"
            ), 'WEAPON_TALK')
        self.set_focus(base, saved)
        if not removed and not placed:
            return self._reply(query, " ".join(notes) or "바꿀 모드를 찾지 못했습니다.", 'WEAPON_TALK')

        before, after = self._evaluate(base), self._evaluate(new)
        self.pending = {'build': new, 'saved': saved, 'turn': self.turn, 'base': base}
        self.pending_compare = None
        change = []
        if removed:
            change.append("빼기: " + ", ".join(self._mod_label(m) for m in removed))
        if placed:
            change.append("넣기: " + ", ".join(self._mod_label(m) for m in placed))
        rows = [
            f"🔧 **[{name} 빌드 변경 시뮬레이션]**",
            f"• {' / '.join(change)}",
            f"• 지속 DPS: `{_num(before.get('sustained_dps', 0))}` ➔ `{_num(after.get('sustained_dps', 0))}`{_gain(before.get('sustained_dps', 0), after.get('sustained_dps', 0))}",
            f"• 순간 DPS: `{_num(before.get('burst_dps', 0))}` ➔ `{_num(after.get('burst_dps', 0))}`{_gain(before.get('burst_dps', 0), after.get('burst_dps', 0))}",
            f"• 치명타: {_pct(before.get('final_cc', 0))} ×{_ratio(before.get('final_cd', 0))} ➔ {_pct(after.get('final_cc', 0))} ×{_ratio(after.get('final_cd', 0))}",
            f"• 상태이상: {_pct(before.get('final_status', 0))} ➔ {_pct(after.get('final_status', 0))}",
            f"• 속성: {self._element_text(before)} ➔ {self._element_text(after)}",
        ]
        rows += [f"📝 {n}" for n in notes]
        rows.append("✅ 이 구성으로 바꾸려면 '적용해줘'라고 말씀하시거나 아래 버튼을 눌러 주십시오.")
        facts = "\n".join(rows)
        diff = after.get('sustained_dps', 0) - before.get('sustained_dps', 0)
        default = ("바꿔 보니 지속 화력이 올라갑니다." if diff > 0 else "바꿔 보니 지속 화력이 내려갑니다." if diff < 0
                   else "바꿔도 지속 화력은 그대로입니다.")
        lead, tag = self._lead(query, facts, default)
        return self._reply(query, f"{lead}\n\n{facts}", 'BUILD_WHATIF', tag, weapon=base['weapon'])

    def apply_pending(self, query: Optional[str] = None) -> Dict[str, Any]:
        """Makes the last what-if the build under discussion; a saved build is saved again."""
        pending, self.pending = self.pending, None
        if not pending:
            return self._reply(query or '적용', "적용할 변경안이 없습니다.", 'WEAPON_TALK')
        build = pending['build']
        name = self._weapon_label(build)
        if pending['saved']:
            self.diag.build_store.save_build(build)
            self.set_focus(self.diag.build_store.get_build(build['weapon']) or build, saved=True)
            return self._reply(query or '적용', f"💾 {name} 빌드를 바꾼 구성으로 저장했습니다.", 'BUILD_SAVED', weapon=build['weapon'])
        self.set_focus(build, saved=False)
        return self._reply(query or '적용', f"✅ {name} 빌드를 바꾼 구성으로 맞췄습니다. 기억해 두려면 '저장해줘'라고 말씀해 주십시오.",
                           'BUILD_DRAFT', weapon=build['weapon'])

    def save_focus(self, query: Optional[str] = None) -> Dict[str, Any]:
        build = self.focus_build()
        if not build:
            return self._reply(query or '저장', "저장할 빌드가 없습니다.", 'WEAPON_TALK')
        name = self._weapon_label(build)
        if self.focus['saved']:
            return self._reply(query or '저장', f"{name} 빌드는 이미 저장되어 있습니다.", 'WEAPON_TALK')
        self.diag.build_store.save_build(build)
        self.set_focus(self.diag.build_store.get_build(build['weapon']) or build, saved=True)
        return self._reply(query or '저장', f"💾 {name} 빌드를 저장했습니다. 이제 '{name} 뭐 꼈어?'처럼 물어보셔도 됩니다.",
                           'BUILD_SAVED', weapon=build['weapon'])

    # --- Talk about the build ---

    def _talk_target(self, text: str) -> Tuple[Optional[Dict[str, Any]], bool]:
        weapon, _ = self._find_weapon(text)
        focus = self.focus_build()
        if weapon:
            if focus and focus['weapon'].lower() == weapon['name'].lower():
                return focus, self.focus['saved']
            stored = self.diag.build_store.get_build(weapon['name'])
            return (stored, True) if stored else (None, False)
        if not focus:
            return None, False
        if EXPLICIT_BUILD_PRONOUN.search(text):
            return focus, self.focus['saved']
        if PRONOUN.search(text) and not GUIDE_SUBJECT.search(text):
            return focus, self.focus['saved']
        if BUILD_ONLY.search(text) and not GUIDE_SUBJECT.search(text) and not FACTION_GUIDE_WORD.search(text):
            return focus, self.focus['saved']
        return None, False

    def handle_talk(self, query: str) -> Optional[Dict[str, Any]]:
        if self.diag is None:
            return None
        text = query.strip()
        is_combo_question = any(kw in text for kw in COMBO_RECIPES) and ('만들' in text or '합성' in text or '조합' in text)
        if (NOT_BUILD_TALK.search(text) and not is_combo_question) or (not TALK_TOPIC.search(text) and not is_combo_question):
            return None
        build, saved = self._talk_target(text)
        if not build:
            return None
        w_meta = self._meta(build['weapon'])
        metrics = self._evaluate(build)
        self.set_focus(build, saved)
        sheet = self.sheet(build, metrics, w_meta, saved)
        combo_hint = self._elemental_combo_hint(text, metrics)
        if combo_hint:
            sheet = f"{sheet}\n[원소 조합 답변 근거]\n- {combo_hint}"
        guide = self._guide_context(text)
        answer, tag = self._talk_answer(query, sheet, guide)
        if not answer:
            answer = self._fallback_answer(text, build, metrics, w_meta, combo_hint=combo_hint)
        basis = "📊 기준: " + ("저장된 빌드" if saved else "채팅으로 맞춘 빌드") + ", 모드 최대 랭크 · 코덱스 기본값으로 계산"
        return self._reply(query, f"{answer}\n\n{basis}", 'WEAPON_TALK', tag, weapon=build['weapon'])

    def _guide_context(self, text: str) -> str:
        try:
            chunks = self.orc.rag_retriever.retrieve(text, top_k=3)
        except Exception:
            return ""
        parts, used = [], 0
        for chunk in chunks:
            if chunk.get('type') != 'wiki':
                continue
            body = chunk.get('text') or chunk.get('content') or ''
            if used + len(body) > GUIDE_CONTEXT_CHARS:
                break
            parts.append(f"[{chunk.get('doc_title', '')} - {chunk.get('section', '')}]\n{body}")
            used += len(body)
        return "\n\n".join(parts)

    def _talk_answer(self, query: str, sheet: str, guide: str) -> Tuple[str, Optional[str]]:
        task = (
            "지금 오퍼레이터와 그의 무기 빌드에 대해 이야기하고 있습니다.\n"
            "규칙:\n"
            "- 질문에 첫 문장에서 바로 답하고, 근거가 되는 수치를 한두 개 곁들이세요.\n"
            "- 수치와 모드 이름은 [무기 데이터]에 있는 것만 쓰세요. 새 숫자를 계산하거나 지어내지 마세요.\n"
            "- 개선 조언은 [진단]이나 [참고 공략]에 근거가 있을 때만 하세요.\n"
            "- 2~5문장으로 말하듯이 답하고, 표나 제목, 목록은 쓰지 마세요."
        )
        context = self.orc.memory.get_context_for_prompt()
        live = self.orc._live_context_block() if hasattr(self.orc, '_live_context_block') else ""
        parts = [f"[최근 대화 기록]\n{context}" if context else "", live, f"[무기 데이터]\n{sheet}"]
        if guide:
            parts.append(f"[참고 공략]\n{guide}")
        parts.append(f"오퍼레이터: {query}\n세팔론 오디스:")
        known = "\n".join(p for p in (sheet, guide, live) if p)
        return self._model_lines(self._system_prompt(task), "\n\n".join(p for p in parts if p), known, query, 6)

    def _fallback_answer(
        self, text: str, build: Dict[str, Any], metrics: Dict[str, Any], w_meta: Dict[str, Any],
        combo_hint: Optional[str] = None,
    ) -> str:
        """Without the model: the lines of the sheet that answer the question."""
        name = self._weapon_label(build)
        lines = [f"{name} 빌드를 살펴봤습니다."]
        cc, cd = metrics.get('final_cc', 0), metrics.get('final_cd', 0)
        topical = False
        if TOPIC_CRIT.search(text):
            lines.append(f"• 치명타 확률 {_pct(cc)}, 치명타 배수 ×{_ratio(cd)}입니다.")
            topical = True
        if TOPIC_STATUS.search(text):
            lines.append(f"• 상태이상 확률은 {_pct(metrics.get('final_status', 0))}입니다.")
            topical = True
        if TOPIC_ELEMENT.search(text):
            combos = self._combos(metrics)
            lines.append(f"• 속성 비중: {self._element_text(metrics)}" + (f" (합성: {', '.join(combos)})" if combos else ""))
            if combo_hint:
                lines.append(f"• {combo_hint}")
            topical = True
        if TOPIC_DAMAGE.search(text):
            lines.append(f"• 지속 DPS `{_num(metrics.get('sustained_dps', 0))}`, 순간 DPS `{_num(metrics.get('burst_dps', 0))}`, "
                         f"최고점 `{_num(metrics.get('max_crit_hit', 0))}`입니다.")
            topical = True
        if not topical:
            lines += self._stat_lines(metrics, w_meta)
        notes = self.observations(build, metrics, w_meta)
        if notes:
            lines.append("📝 짚어볼 점: " + " ".join(notes[:MAX_NOTES]))
        return "\n".join(lines)
