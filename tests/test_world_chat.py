from unittest.mock import MagicMock, patch

import pytest
import requests

from scripts.build_store import BuildStore
from scripts.llm_orchestrator import LLMOrchestrator
from scripts.world_state_tracker import WorldStateTracker
from tests.test_world_state import RAW


@pytest.fixture(autouse=True)
def llm_offline():
    with patch("scripts.llm_orchestrator.requests.post", side_effect=requests.ConnectionError()):
        yield


@pytest.fixture
def tracker(tmp_path):
    t = WorldStateTracker(data_file=str(tmp_path / "c.json"))
    t.load_checklist()
    t._fetch_endpoint = lambda ep: RAW[ep]
    return t


@pytest.fixture
def orc(tracker):
    o = LLMOrchestrator()
    o.todo_tracker = tracker
    return o


@pytest.mark.parametrize("query", ["지금 지구 어때", "지구가 지금 밤이야 낮이야", "아이돌론 지금 낮이야 밤이야"])
def test_cetus_questions_are_world_status(orc, query):
    res = orc.chat(query)
    assert res["type"] == "WORLD_STATUS"
    assert ("낮" in res["report"] or "밤" in res["report"]) and "남았습니다" in res["report"]


@pytest.mark.parametrize("query", ["오늘 두비리는?", "지금 두비리 나선 뭐야?"])
def test_duviri_questions_name_spiral_and_warframes(orc, query):
    res = orc.chat(query)
    assert res["type"] == "WORLD_STATUS"
    assert "나선" in res["report"] and "Ivara" in res["report"]


@pytest.mark.parametrize("query, expected", [
    ("오늘 출격 뭐야?", "Raptor"),
    ("이번 주 집정관 누구야?", "보리얼"),
    ("이번 주 인카논 뭐야?", "Braton"),
    ("바로 키티어 왔어?", "바로 키티어"),
    ("지금 현황 전체 알려줘", "Kronia"),
])
def test_world_questions(orc, query, expected):
    res = orc.chat(query)
    assert res["type"] == "WORLD_STATUS" and expected in res["report"]


@pytest.mark.parametrize("query", ["두비리 공략 알려줘", "두비리에서 워프레임 어떻게 얻어?"])
def test_guide_questions_about_world_topics_stay_guide(orc, query):
    assert orc.chat(query)["type"] == "GUIDE"


# "출격은?" counts as a follow-up only right after a world answer.
@pytest.mark.parametrize("query", ["출격 추천 무기", "집정관 약점", "오늘 출격 돌거야", "아콘 샤드", "아까 출격 끝내고 왔지", "출격은?"])
def test_world_router_leaves_other_messages_alone(orc, query):
    assert orc._answer_world_query(query) is None


@pytest.mark.parametrize("follow_up, expected", [("그럼 두비리는?", "Ivara"), ("출격은?", "Raptor"), ("바로는?", "바로 키티어")])
def test_short_follow_up_after_world_answer(orc, follow_up, expected):
    assert orc.chat("지금 지구 어때")["type"] == "WORLD_STATUS"
    res = orc.chat(follow_up)
    assert res["type"] == "WORLD_STATUS" and expected in res["report"]


@pytest.mark.parametrize("query", ["오늘 남은 숙제 뭐야?", "할 일 뭐 남았어?"])
def test_checklist_questions_list_what_is_left(orc, tracker, query):
    before = tracker.load_checklist()
    res = orc.chat(query)
    assert res["type"] == "CHECKLIST_STATUS" and "시마리스" in res["report"]
    assert tracker.load_checklist() == before


def test_done_order_ticks_the_item_without_the_model(orc, tracker):
    res = orc.chat("출격 다 깼어")
    assert res["type"] == "TODO_DONE" and res["action"] == "COMPLETE"
    assert [i["id"] for i in tracker.load_checklist() if i["done"]] == ["daily_sortie"]


def test_delete_order_asks_first(orc, tracker):
    res = orc.chat("아르키메디아 숙제 삭제해줘")
    assert res["type"] == "TODO_CONFIRM" and res["tool"] == "delete_todo" and res["item_id"] == "weekly_eda"
    assert "weekly_eda" in [i["id"] for i in tracker.load_checklist()]


def test_pronoun_add_uses_the_topic_just_asked_about(orc, tracker):
    orc.chat("오늘 출격 뭐야?")
    res = orc.chat("알았어 그거 오늘 숙제에 넣어줘")
    assert res["type"] == "TODO_DONE" and "[출격]" in res["report"]
    texts = [i["text"] for i in tracker.load_checklist()]
    assert "출격" in texts and not any("알았어" in t or "그거" in t for t in texts)


def test_offline_world_answer_falls_back_to_estimate(orc, tracker):
    tracker._fetch_endpoint = MagicMock(side_effect=requests.ConnectionError())
    res = orc.chat("지금 지구 어때")
    assert res["type"] == "WORLD_STATUS" and "추정" in res["report"]


def test_world_answer_without_tracker_uses_estimate():
    res = LLMOrchestrator().chat("아이돌론 지금 낮이야 밤이야")
    assert res["type"] == "WORLD_STATUS" and "추정" in res["report"]


def test_smalltalk_prompt_gets_cached_state_todos_and_builds(orc, tracker, tmp_path):
    tracker.fetch_live_events()
    store = BuildStore(str(tmp_path / "builds.json"))
    store.save_build({"weapon": "Soma", "kr_name": "소마", "slots": {"R1_C1": "Serration"}})
    orc.diagnoser = MagicMock(build_store=store)
    tracker._fetch_endpoint = MagicMock(side_effect=AssertionError("no network in smalltalk"))
    orc._call_llm = MagicMock(return_value="[MOOD:happy:1] 네")
    orc.chat_smalltalk("오늘 좀 심심하네")
    user_prompt = orc._call_llm.call_args[0][1]
    block = orc._live_context_block()
    assert block in user_prompt and len(block) <= 250
    assert "보리얼" in block and "남은 숙제" in block and "소마" in block
    tracker._fetch_endpoint.assert_not_called()


def test_guide_follow_up_carries_the_last_topic(orc):
    orc.memory.add_turn("코퍼스 상대 추천 무기 알려줘", "...")
    orc.rag_retriever = MagicMock()
    orc.rag_retriever.retrieve.return_value = []
    orc.chat_guide("그럼 쿠바 그리니어는?")
    query = orc.rag_retriever.retrieve.call_args[0][0]
    assert "쿠바 그리니어" in query and "무기" in query
