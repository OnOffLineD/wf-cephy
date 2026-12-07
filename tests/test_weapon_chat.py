import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from scripts.build_store import BuildStore
from scripts.llm_orchestrator import LLMOrchestrator
from scripts.screen_mod_analyzer import ScreenModAnalyzer
from scripts.weapon_chat import CANCEL, FOCUS_TTL_TURNS, WeaponChat

TORID_SETUP = "토리드에 서레이션, 스플릿 체임버, 바이탈 센스, 포인트 스트라이크 꼈어"


@pytest.fixture(scope="module")
def shared_analyzer():
    return ScreenModAnalyzer()


@pytest.fixture
def orc(shared_analyzer, tmp_path):
    shared_analyzer.build_store = BuildStore(str(tmp_path / "builds.json"))
    shared_analyzer.build_store.save_build({
        "weapon": "Vulkar", "kr_name": "불카", "category": "Primary",
        "slots": {"R1_C1": "Vital Sense", "R2_C1": "Serration"},
        "arcane": None, "panel": {}, "panel_has_riven": False, "panel_riven": None,
        "panel_removed": [], "riven": None, "extra": [],
    })
    orchestrator = LLMOrchestrator()
    orchestrator.diagnoser = shared_analyzer
    orchestrator._call_llm = MagicMock(return_value=None)
    with patch("scripts.llm_orchestrator.requests.post", side_effect=requests.ConnectionError()):
        yield orchestrator


def focus_mods(orc):
    return set(orc.weapon_chat.focus_build()["slots"].values())


def test_listing_mods_sets_up_a_draft_without_saving(orc):
    res = orc.chat(TORID_SETUP)
    assert res["type"] == "BUILD_DRAFT"
    assert focus_mods(orc) == {"Serration", "Split Chamber", "Vital Sense", "Point Strike"}
    assert "지속 DPS" in res["report"] and "아직 저장 전" in res["report"]
    assert orc.diagnoser.build_store.get_build("Torid") is None


def test_player_shorthand_is_read_as_mods(orc):
    res = orc.chat("토리드 빌드: 세레, 스챔, 바센, 포스")
    assert res["type"] == "BUILD_DRAFT"
    assert focus_mods(orc) == {"Serration", "Split Chamber", "Vital Sense", "Point Strike"}


def test_what_if_compares_then_apply_and_save_keep_the_change(orc):
    orc.chat(TORID_SETUP)
    res = orc.chat("바이탈 센스 빼고 해머 샷 넣으면?")
    assert res["type"] == "BUILD_WHATIF"
    assert "빼기: 바이탈 센스" in res["report"] and "넣기: 해머 샷" in res["report"]
    assert "➔" in res["report"]
    # A what-if leaves the build alone until it is applied.
    assert "Vital Sense" in focus_mods(orc)

    assert orc.chat("적용해줘")["type"] == "BUILD_DRAFT"
    assert "Hammer Shot" in focus_mods(orc) and "Vital Sense" not in focus_mods(orc)

    assert orc.chat("저장해줘")["type"] == "BUILD_SAVED"
    saved = orc.diagnoser.build_store.get_build("Torid")
    assert "Hammer Shot" in saved["slots"].values()


def test_change_to_wording_swaps_the_right_mods(orc):
    orc.chat(TORID_SETUP)
    res = orc.chat("서레이션을 헤비 칼리버로 바꾸면?")
    assert res["type"] == "BUILD_WHATIF"
    pending = set(orc.weapon_chat.pending["build"]["slots"].values())
    assert "Heavy Caliber" in pending and "Serration" not in pending


def test_cancel_drops_the_what_if(orc):
    orc.chat(TORID_SETUP)
    orc.chat("바이탈 센스 빼고 해머 샷 넣으면?")
    res = orc.chat("취소")
    assert res["type"] == "WEAPON_TALK"
    assert orc.weapon_chat.pending is None
    assert "Vital Sense" in focus_mods(orc)


def test_follow_up_question_talks_about_the_focused_build(orc):
    orc.chat(TORID_SETUP)
    res = orc.chat("이 빌드 치확 몇이야?")
    assert res["type"] == "WEAPON_TALK"
    build = orc.weapon_chat.focus_build()
    cc = orc.weapon_chat._evaluate(build)["final_cc"]
    assert f"{cc * 100:.1f}".rstrip("0").rstrip(".") + "%" in res["report"]
    assert "📊 기준: 채팅으로 맞춘 빌드" in res["report"]


def test_saved_build_can_be_discussed_by_name(orc):
    res = orc.chat("불카 빌드 어때?")
    assert res["type"] == "WEAPON_TALK"
    assert "📊 기준: 저장된 빌드" in res["report"]


def test_change_to_an_unknown_build_asks_for_the_mods(orc):
    res = orc.chat("쿠바 자르에 해머 샷 넣으면?")
    assert res["type"] == "WEAPON_TALK"
    assert "빌드를 모릅니다" in res["report"]


@pytest.mark.parametrize("query", ["그리니어 약점 알려줘", "토리드 어디서 얻어?", "디센디아 축복 뭐 골라"])
def test_guide_questions_are_not_taken_by_weapon_talk(orc, query):
    orc.chat(TORID_SETUP)
    assert orc.chat(query)["type"] == "GUIDE"


def test_smalltalk_is_not_taken_by_weapon_talk(orc):
    orc.chat(TORID_SETUP)
    assert orc.chat("안녕 오디스")["type"] == "SMALLTALK"


def test_focus_fades_after_a_few_turns(orc):
    chat = WeaponChat(orc)
    chat.set_focus({"weapon": "Torid", "kr_name": "토리드", "slots": {}}, saved=False)
    for _ in range(FOCUS_TTL_TURNS):
        chat.tick()
    assert chat.focus_name() == "토리드"
    chat.tick()
    assert chat.focus_build() is None


def test_particles_decide_add_or_remove(orc):
    chat = WeaponChat(orc)
    w_meta = chat._meta("Torid")
    text = "서레이션을 헤비 칼리버로 바꾸면?"
    mentions = chat.find_mods(text, w_meta)
    assert [m["name"] for m in mentions] == ["Serration", "Heavy Caliber"]
    assert chat._roles(text, mentions) == ["remove", "add"]


def test_ab_comparison_separates_both_options_and_applies_choice(orc):
    res = orc.chat("토리드 1안: 세레, 스챔, 바센, 포스 vs 2안: 세레, 스챔, 해머 샷, 헤비 칼리버 뭐가 더 DPS 높아?")
    assert res["type"] == "BUILD_COMPARE"
    assert res["weapon"] == "Torid"
    opts = orc.weapon_chat.pending_compare["options"]
    assert set(opts[0]["slots"].values()) == {"Serration", "Split Chamber", "Vital Sense", "Point Strike"}
    assert set(opts[1]["slots"].values()) == {"Serration", "Split Chamber", "Hammer Shot", "Heavy Caliber"}
    assert "1안" in res["report"] and "2안" in res["report"] and "승자:" in res["report"]

    applied = orc.chat("1안 적용해줘")
    assert applied["type"] == "BUILD_DRAFT"
    assert focus_mods(orc) == {"Serration", "Split Chamber", "Vital Sense", "Point Strike"}


def test_candidate_branch_comparison_on_saved_build(orc):
    orc.diagnoser.build_store.save_build({
        "weapon": "Boar Prime", "kr_name": "보어 프라임", "category": "Primary",
        "slots": {"R1_C1": "Galvanized Hell", "R1_C2": "Ravage", "R1_C3": "Toxic Barrage", "R2_C1": "Primed Point Blank"},
        "arcane": None, "panel": {}, "panel_has_riven": False, "panel_riven": None,
        "panel_removed": [], "riven": None, "extra": [],
    })
    res = orc.chat("내 보어 프라임에서 래비지 빼고 프라임드 래비지 넣는 거랑 블레이즈 넣는 거 중 뭐가 더 세?")
    assert res["type"] == "BUILD_COMPARE"
    assert res["weapon"] == "Boar Prime"
    opts = orc.weapon_chat.pending_compare["options"]
    m1, m2 = set(opts[0]["slots"].values()), set(opts[1]["slots"].values())
    assert "Primed Ravage" in m1 and "Blaze" not in m1 and "Ravage" not in m1
    assert "Blaze" in m2 and "Primed Ravage" not in m2 and "Ravage" not in m2

    saved = orc.weapon_chat.apply_option(0)
    assert saved["type"] == "BUILD_SAVED"
    assert "Primed Ravage" in set(orc.diagnoser.build_store.get_build("Boar Prime")["slots"].values())


def test_primed_prefix_does_not_hijack_focused_weapon_and_follows_up(orc):
    orc.diagnoser.build_store.save_build({
        "weapon": "Boar Prime", "kr_name": "보어 프라임", "category": "Primary",
        "slots": {"R1_C1": "Galvanized Hell", "R1_C2": "Ravage", "R1_C3": "Toxic Barrage", "R2_C1": "Primed Point Blank"},
        "arcane": None, "panel": {}, "panel_has_riven": False, "panel_riven": None,
        "panel_removed": [], "riven": None, "extra": [],
    })
    assert orc.chat("내 보어 프라임 뭐 꼈어?")["type"] == "BUILD_QUERY"
    swap = orc.chat("거기서 래비지 빼고 프라임드 래비지 넣으면?")
    assert swap["type"] == "BUILD_WHATIF"
    assert swap["weapon"] == "Boar Prime"
    follow = orc.chat("그럼 상태이상은 어떻게 돼?")
    assert follow["type"] == "WEAPON_TALK" and follow["weapon"] == "Boar Prime"
    assert "상태이상" in follow["report"]


@pytest.mark.parametrize("phrase", [
    "취소해줘", "취소해 줘", "취소할게요", "음 그냥 취소할게", "아니 됐어",
    "그냥 둘게", "안 바꿀래", "원래대로 돌려줘", "됐어 그냥", "아니요 됐어요",
])
def test_conversational_cancel_and_element_combo_followups(orc, phrase):
    orc.chat(TORID_SETUP)
    orc.chat("바이탈 센스 빼고 해머 샷 넣으면?")
    cancel = orc.chat(phrase)
    assert cancel["type"] == "WEAPON_TALK"
    assert orc.weapon_chat.pending is None
    assert "Vital Sense" in focus_mods(orc)

    elems = orc.chat("아까 맞춘 구성에 속성 뭐 붙어있어?")
    assert elems["type"] == "WEAPON_TALK" and "독성" in elems["report"]

    viral = orc.chat("거기에 바이러스 만들려면 뭐 넣어야 해?")
    assert viral["type"] == "WEAPON_TALK" and "냉기" in viral["report"]


def test_saved_build_can_be_evaluated_for_mission_and_guides_stay_guide(orc):
    orc.diagnoser.build_store.save_build({
        "weapon": "Corinth Prime", "kr_name": "코린트 프라임", "category": "Primary",
        "slots": {"R1_C1": "Primed Point Blank", "R1_C2": "Hell's Chamber"},
        "arcane": None, "panel": {}, "panel_has_riven": False, "panel_riven": None,
        "panel_removed": [], "riven": None, "extra": [],
    })
    res = orc.chat("그거 내 코린트 프라임 들고 가도 될까?")
    assert res["type"] == "WEAPON_TALK" and res["weapon"] == "Corinth Prime"
    orc.chat(TORID_SETUP)
    assert orc.chat("이 빌드로 집정관 가도 될까?")["type"] == "WEAPON_TALK"
    assert orc.chat("이거 두비리 공략 알려줘")["type"] == "GUIDE"
    assert orc.chat("토리드 만들려면 뭐 필요해?")["type"] != "WEAPON_TALK"
    assert orc.chat("그거 만들려면 뭐 필요해?")["type"] != "WEAPON_TALK"
    assert orc.chat("그리니어 약점 속성 뭐야?")["type"] == "GUIDE"
    assert orc.chat("상태이상 종류 뭐 있어?")["type"] == "GUIDE"


def test_explicit_ab_with_removals_preserves_base_build(orc):
    orc.diagnoser.build_store.save_build({
        "weapon": "Boar Prime", "kr_name": "보어 프라임", "category": "Primary",
        "slots": {"R1_C1": "Galvanized Hell", "R1_C2": "Ravage", "R1_C3": "Toxic Barrage", "R2_C1": "Primed Point Blank"},
        "arcane": None, "panel": {}, "panel_has_riven": False, "panel_riven": None,
        "panel_removed": [], "riven": None, "extra": [],
    })
    res = orc.chat("보어 프라임 1안: 래비지 빼고 블레이즈 vs 2안: 래비지 빼고 프라임드 래비지 비교해줘")
    assert res["type"] == "BUILD_COMPARE" and res["weapon"] == "Boar Prime"
    opts = orc.weapon_chat.pending_compare["options"]
    m1, m2 = set(opts[0]["slots"].values()), set(opts[1]["slots"].values())
    assert {"Galvanized Hell", "Toxic Barrage", "Primed Point Blank", "Blaze"} == m1
    assert {"Galvanized Hell", "Toxic Barrage", "Primed Point Blank", "Primed Ravage"} == m2


def test_cancel_regex_has_no_redos_on_repeated_fillers():
    t0 = time.perf_counter()
    assert CANCEL.match("음" * 1000 + "x") is None
    assert CANCEL.match("음 " * 500 + "x") is None
    assert time.perf_counter() - t0 < 0.2
