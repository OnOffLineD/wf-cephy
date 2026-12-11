import re
# The HTTP calls live in llm_providers; tests patch requests.post through this module's name.
import requests  # noqa: F401
from typing import Dict, Any, Optional
import os
import random

from scripts.build_store import BuildStore
from scripts.drop_lookup import DROP_QUESTION, DropIndex
from scripts.guide_retriever import GuideRetriever
from scripts.llm_providers import ApiKeyStore, LLMClient, extract_json_object, label_schema, tool_call_schema
from scripts.path_config import get_path
from scripts.short_term_memory import ShortTermMemory
from scripts.persona_manager import PersonaManager
from scripts.emotion_parser import EmotionParser
from scripts.update_game_data import GameDataUpdater, format_report, only_refetch_needed
from scripts.weapon_chat import WeaponChat
from scripts.world_state_tracker import WorldStateTracker, parse_world_state

LLM_LOADING_MESSAGE = "대화 엔진을 메모리에 적재 중입니다. 잠시 후 다시 말씀해 주십시오, 오퍼레이터님."

MOOD_INSTRUCTION = (
    "답변 맨 첫머리에 반드시 현재 감정과 감정 정도(1=약, 2=중, 3=강)를 "
    "[MOOD:tactical|proud|worried|happy|glitch:1|2|3] 형식의 태그로 쓰세요."
)
# Shared by every free-text answer, so smalltalk, guides and weapon talk sound like one speaker.
CONVERSATION_STYLE = (
    "대화 방식: '오퍼레이터님'은 첫 마디에만 한 번 부르고 매 문장 앞에 반복하지 마세요. "
    "질문에 먼저 답하고, 이어 갈 거리가 있으면 마지막에 짧게 한 번만 되물으세요. "
    "[최근 대화 기록]에 나온 무기, 보스, 미션은 기억하고 있는 것처럼 자연스럽게 이어 말하세요. "
    "같은 감탄사나 상투적인 인사말을 되풀이하지 마세요."
)

# 대화/잡담 생성 시 맨 앞의 [MOOD:감정:강도(1~3)] 헤더만 GBNF로 고정하고, 뒤따르는 본문은 자유로운 자연어를 허용
CHAT_MOOD_GRAMMAR = (
    'root ::= "[MOOD:" mood ":" intensity "] " text\n'
    'mood ::= "tactical" | "proud" | "worried" | "happy" | "glitch" | "sad" | "angry" | "thinking" | "idle"\n'
    'intensity ::= "1" | "2" | "3"\n'
    'text ::= [^\\x00]+'
)
# Always about Ordis or the app itself.
SMALLTALK_ABOUT_ORDIS = (
    '작동중', '작동 중', '살아있', '켜져', '상태 어때', '오디스 상태', '너 살아', '너 작동', '시스템 상태', '함선 상태',
    '자장가', '인덱싱', '말투', '변주', '인식률', '자연스럽', '챗봇'
)
# About Ordis only when nothing else names a game topic: "코퍼스 함선 미션 어떻게 깨?" is a guide question.
SMALLTALK_ABOUT_ORDIS_WEAK = ('함선', '대화', '똑같', '특이사항', '옥타비아')
STATUS_KEYWORDS = ('작동중', '작동 중', '살아있', '켜져', '상태 어때', '오디스 상태', '너 살아', '너 작동', '시스템 상태', '함선 상태', '특이사항')
# Casual only when the message has no game topic: "누구 잡아야 샤드 나와?" is a question.
SMALLTALK_CASUAL = ('안녕', '반가', '피곤', '배고', '밥', '식사', '고마', '감사', '수고', '심심', '졸려', '누구', '빵')

BUILD_NOT_ABOUT_SAVED = re.compile(r'추천|공략|어떻게|파밍|어디서|얻')
BUILD_LIST = re.compile(r'(저장|스캔)(한|된|해\s*둔)?\s*(무기|빌드)|(빌드|무기)\s*(목록|리스트)')
BUILD_DELETE = re.compile(r'(빌드|저장).*(삭제|지워|지우)')
BUILD_OWNED = re.compile(r'(뭐|뭘|무슨\s*모드)\s*(꼈|끼웠|꽂|달았)|장착(한|된|했|중)|끼고\s*있|꼈(어|지|나|더라)|내\s*빌드|저장된\s*빌드')
BUILD_MODS = re.compile(r'(모드|리벤|아케인|빌드|세팅)\s*(뭐|뭘|알려|보여|옵션)')
# "소마 세팅 뭐가 좋아?" asks for advice, not for what the user saved.
BUILD_ADVICE = re.compile(r'좋아|좋은|좋을|괜찮|최고|베스트|메타|국룰|쓸만|쓸 만|써야|껴야|끼워야')
BUILD_DAMAGE = re.compile(r'(dps|화력|데미지|대미지|딜)\s*(이|은|는)?\s*(얼마|몇|나와|알려|뭐|어때)|얼마나\s*나와', re.I)
BUILD_PRONOUN = re.compile(r'그\s*무기|그거|방금|아까|마지막')
BUILD_LEAD_DEFAULT = "오퍼레이터님, 저장된 기록을 찾아왔습니다."
DROP_LEAD = "오퍼레이터님, 드롭 표를 확인했습니다."
NO_DATA_REPLY = (
    "[MOOD:worried] 오퍼레이터님, 그 내용은 아직 제 공략 자료에 없습니다. "
    "추측으로 말씀드렸다가 틀리면 전장에서 곤란해지니, 위키나 커뮤니티에서 한 번 확인해 주십시오."
)
# Simple arithmetic: "37에 2배수는?", "37의 3배", "12 곱하기 3", "7+5".
MULTIPLE_QUESTION = re.compile(r'(\d+(?:\.\d+)?)\s*(?:에|의)\s*(\d+(?:\.\d+)?)\s*배')
ARITH_QUESTION = re.compile(r'(\d+(?:\.\d+)?)\s*(\+|-|\*|x|×|/|÷|더하기|빼기|곱하기|나누기)\s*(\d+(?:\.\d+)?)')
ARITH_SYMBOLS = {'+': '+', '더하기': '+', '-': '-', '빼기': '-', '*': '×', 'x': '×', '×': '×', '곱하기': '×',
                 '/': '÷', '÷': '÷', '나누기': '÷'}


def _number_text(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.4f}".rstrip('0').rstrip('.')


def simple_math_reply(text: str) -> Optional[str]:
    """Ordis' answer to a plain arithmetic question, computed here so a small model can't get it wrong."""
    q = text.strip().lower()
    m = MULTIPLE_QUESTION.search(q)
    if m:
        a, op, b = float(m.group(1)), '×', float(m.group(2))
    else:
        m = ARITH_QUESTION.search(q)
        if not m:
            return None
        a, op, b = float(m.group(1)), ARITH_SYMBOLS[m.group(2)], float(m.group(3))
    expr = f"{_number_text(a)} {op} {_number_text(b)}"
    if op == '÷' and b == 0:
        return f"[MOOD:glitch:2] 오퍼레이터님, {expr}... 0으로 나누라니요! 연산 회로가 무한 루프에 빠질 뻔했습니다. 그건 정의되지 않습니다!"
    result = {'+': a + b, '-': a - b, '×': a * b, '÷': a / b if b else 0.0}[op]
    return f"[MOOD:proud:1] 오퍼레이터님, {expr} = {_number_text(result)}입니다! 세팔론 연산 회로가 눈 깜짝할 새에 계산을 마쳤습니다."
GUIDE_MAX_CHUNKS = 3
GUIDE_MAX_CONTEXT_CHARS = 2400
GUIDE_MIN_RELATIVE_SCORE = 0.5
# Another doc must score close to the best one, or it only drags in an unrelated topic.
GUIDE_MIN_RELATIVE_SCORE_OTHER_DOC = 0.8
QUESTION_WORDS = ('?', '뭐', '뭘', '무슨', '어떤', '어디', '어떻게', '어케', '언제', '왜', '얼마', '몇', '알려', '추천', '설명', '방법', '법')
GUIDE_KEYWORDS = (
    '무기', '추천', '티어', '출격', '스펙', '성유물', '렐릭', '드랍', '패턴', '약점', '스토리', '퀘스트', '선행', '공략', '기믹', '보스', '파밍',
    '오버가드', '엑시무스', '아콜', '어콜', '프로핏', '테랄', '3랄', '삼돌', '익스플로이터', '로팔', '집정관', '아콘', '뉴워', '두번째꿈', '갈챔', '곱연산', '속성',
    '두비리', '강길', '스틸패스', '스틸 패스', '강철의 길', '모딩', '세팅', '레이텀', '토리드', '펠락스', '펜모어', '인카논', '부식', '바이러스', '생존', '이동방어', '방어',
    '섬멸', '포획', '도청', '첩보', '구출', '감청', '교란', '네트라셀', '아르키메디아', '미션', '샤드', '엔도', '포르마', '크레딧', '쿠바', '오로킨', '리벤',
    '레일잭', '아크윙', '낚시', '길드', '초보', '뉴비', '방깎', '방깍', '인페', '코퍼스', '그리니어', '센티언트',
    # 2025-2026 updates (U40-U44).
    '업데이트', '패치', '신규', '나린', '폴리', '우리엘', '놋코', '오락시아', '시리우스', '오리온', '시트린', '밴쉬',
    '얼음의 결속', '아이스바인드', '크라이오벨', '디센디아', '페리타', '베스퍼', '아트라멘텀', '조르바', '멜리카',
    '엔트로픽', '유반', '폰티스', '프록시마', '달란트', '빈퀴부스', '총검', '접합', '특성 잠금', '갈바',
    # Update 45: Tau. Not '렌드' or a bare 'ips': they sit inside '트렌드' and 'tips'.
    '타우', '포르낙스', '브리스코', '라이카', '코어크래커', '센세이트', '바인드', '매로', '킨바운드', '포르타우',
    '호크라', '본다르', '다보르무', '레인 & 샤인', '쿨레르보', '라우타', '비트리카', 'ips 모드', 'ips모드', '충격 모드', '관통 모드', '베기 모드',
)
TODO_MARKERS = ('돌아야', '해야', '가야', '잡아야', '깨야', '파밍해야', '사야', '돌거야', '갈거야', '할거야', '돌자', '가자', '잡을래', '잡으러', '가볼까', '시작할게', '출발', '달릴거', '숙제', '클리어', '완료', '다 했', '다했', '끝냈',
                '할 일', '할일', '추가', '등록', '체크리스트', '목록에', '일정에', '적어줘', '넣어줘')
# Markers that only a checklist message uses. The rest ("클리어", "추가", "해야") also turn up in game talk,
# so next to a game keyword they no longer decide TODO: "카스케이드 섬멸 클리어 조건 정리" is a guide topic.
TODO_STRONG_MARKERS = ('숙제', '할 일', '할일', '체크리스트', '목록에', '일정에', '돌거야', '갈거야', '할거야', '돌자', '가자',
                       '잡을래', '잡으러', '가볼까', '시작할게', '달릴거', '해야겠', '돌아야겠', '가야겠', '깨야겠', '잡아야겠',
                       '해야지', '돌아야지', '깨야지', '다 했', '다했', '끝냈', '완료했', '클리어했', '다 돌았', '돌았어', '깼어')
# A direct order to add ("추가해줘", "등록해") is carried out at once; "~해야겠다" still gets a confirm button.
TODO_EXPLICIT_ADD = re.compile(r'(추가|등록|넣어|적어)\s*(해|줘|하자|주세요)')
# Plain reports and orders about an existing item; parsed by rule first so a failed model call can't turn them into a guide.
TODO_EXPLICIT_DONE = re.compile(r'(다\s*깼|깼어|완료\s*했|완료\s*[.!~]*$|클리어\s*했|다\s*했|다\s*돌았|끝냈)')
TODO_EXPLICIT_DELETE = re.compile(r'(삭제|지워|목록에서\s*빼)\s*(해\s*)?(줘|주세요|줄래)?\s*[.!~]*$')

# Live world state ("지금 지구 어때", "이번 주 집정관 누구야?"), answered from WorldStateTracker, not the guide docs.
WORLD_TOPIC_PATTERNS = (
    ('cetus', re.compile(r'지구|시터스|아이돌론|에이돌론|평원|낮\s*(이야|이에요|인가|인지|이냐|밤)|밤\s*(이야|이에요|인가|인지|이냐|낮)')),
    ('duviri', re.compile(r'두비리|나선|순회\s*워프')),
    ('sortie', re.compile(r'출격|소티')),
    ('archon', re.compile(r'집정관|아콘')),
    ('incarnon', re.compile(r'인카논')),
    # '바로' is also "right away", so only the trader's name or a bare question counts.
    ('void_trader', re.compile(r'키\s*티어|보이드\s*상인|(^|\s)바로\s*(는|가|도|키|왔|언제|어디|$|\?)')),
    ('all', re.compile(r'현황|월드\s*(상태|이벤트)')),
)
WORLD_TOPIC_LABELS = {'cetus': '아이돌론 사냥', 'duviri': '두비리', 'sortie': '출격', 'archon': '집정관',
                      'incarnon': '인카논', 'void_trader': '바로 키티어'}
WORLD_NOW = re.compile(r'지금|오늘|현재|이번\s*주|금주|요즘|실시간')
# "왔어?" asks about the trader; "끝내고 왔지" reports a run.
WORLD_ARRIVED = r'왔(어|냐|니|나|어요)\s*[?.!~]*$'
WORLD_STATE_WORDS = re.compile(r'나선|순회|낮|밤|현황|와\s*있|언제\s*와|도착|남았|남은\s*시간|몇\s*시간|' + WORLD_ARRIVED)
WORLD_ASK = re.compile(r'\?|뭐|뭘|무슨|누구|어때|어떤|언제|몇|알려|보여|있어|이야|이에요|인가|인지|이냐|어디|(은|는|냐)\s*$|' + WORLD_ARRIVED)
# Guide questions about the same topics ("두비리 공략", "집정관 약점") stay with the guide.
WORLD_NOT = re.compile(r'공략|어떻게|어케|방법|추천|약점|패턴|보상|얻|파밍|빌드|세팅|모딩|스펙|팁|조건|드랍|드롭|선행|퀘스트|(?<!키)(?<!키 )티어|설명|좋은|뭐가\s*좋')
# A short follow-up ("그럼 두비리는?") within this many turns of a world answer is about the world too.
WORLD_FOLLOW_UP_TURNS = 3
WORLD_FOLLOW_UP_MAX_CHARS = 20
CHECKLIST_WORDS = re.compile(r'숙제|할\s*일|체크\s*리스트')
CHECKLIST_ASK = re.compile(r'남은|남았|뭐|뭘|몇|목록|현황|보여|알려|어디까지|있어|\?')
# "그럼 쿠바 그리니어는?", "그 중에서 제일 센 건?": the topic comes from the last turn.
FOLLOW_UP_START = re.compile(r'^\s*(그럼|그러면|그리고|그\s*중에?서?|그중에?서?|그건)(?=\s|$)')
FOLLOW_UP_FILLERS = ('그럼', '그러면', '그리고', '그중', '그중에', '그중에서', '그건', '지금', '혹시')
# What was asked about carries over; a faction named in the follow-up replaces the old one.
FOLLOW_UP_ASPECTS = ('무기', '약점', '공략', '보상', '빌드', '파밍', '스펙', '패턴', '드랍', '세팅', '모딩', '속성', '티어', '워프레임')
FOLLOW_UP_FACTIONS = ('코퍼스', '그리니어', '인페', '센티언트', '오로킨', '쿠바', '머머', '나르메르')
LIVE_CONTEXT_MAX_CHARS = 250
LIVE_CONTEXT_MAX_BUILDS = 5

# [Step 1] 1-Token 도메인 분류를 위한 GBNF 문법 제약 (출력 토큰을 3가지 도메인 중 하나로만 강제)
INTENT_GRAMMAR = 'root ::= "GUIDE" | "SMALLTALK" | "TODO"'
INTENT_LABELS = ('GUIDE', 'SMALLTALK', 'TODO')
INTENT_SCHEMA = label_schema(INTENT_LABELS)
# Without a grammar a hosted model may add a word or wrap the label in JSON, so the label is searched for.
INTENT_LABEL_IN_TEXT = re.compile(r'(?<![A-Z])(GUIDE|SMALLTALK|TODO)(?![A-Z])')
# Without a grammar the reply shape has to be spelled out.
TOOL_JSON_FORMAT_HINT = '설명 없이 {"tool": "도구 이름", "args": {"인자 이름": "값"}} 형식의 JSON 한 줄만 출력하라.'
# A 2B model can't guess what bare labels mean, so each gets a definition and a few examples.
INTENT_PROMPT = (
    "사용자 메시지를 아래 셋 중 하나로 분류하고 그 단어만 답하라.\n"
    "GUIDE: 워프레임 게임 공략, 아이템 파밍처, 보스, 미션, 장비, 시스템에 대한 질문\n"
    "TODO: 사용자가 게임 숙제를 하겠다고 하거나, 끝냈다고 하거나, 목록에서 빼달라고 하는 말\n"
    "SMALLTALK: 인사, 기분, 일상 이야기, 오디스에게 하는 말\n"
    "예시:\n"
    '"넥스 시스템 어디서 얻어?" -> GUIDE\n'
    '"레일잭 처음인데 뭐부터 해?" -> GUIDE\n'
    '"이따 저녁 먹고 나이트웨이브 해야겠다" -> TODO\n'
    '"아까 서킷 다 돌고 왔어" -> TODO\n'
    '"오늘 날씨 진짜 덥다" -> SMALLTALK\n'
    '"오디스 너 오늘 귀엽네" -> SMALLTALK'
)
# A reply to "어떤 무기인가요?" is a name with a particle or two, so a long message is something else.
WEAPON_ANSWER_MAX_CHARS = 25
WEAPON_ANSWER_MAX_WORDS = 4
NOT_A_WEAPON_ANSWER = ('작동', '살아', '상태', '켜져', '도와', '공략', '약점', '보스', '출격')

# Words that point back at the last topic; the latest keywords from memory fill them in.
TOOL_PRONOUNS = ('거기서', '그거', '그 무기', '거긴', '그 미션', '그 보스', '거기는', '이거', '방금', '아까')

# [Step 2] 도메인별 동적 필터링 도구 레지스트리
DOMAIN_TOOLS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "TODO": {
        "add_todo": {"desc": "새로운 할 일/숙제를 추가", "args": ["task"]},
        "complete_todo": {"desc": "기존 할 일/숙제를 완료 체크", "args": ["task"]},
        "delete_todo": {"desc": "할 일/숙제를 목록에서 삭제", "args": ["task"]},
    },
    "GUIDE": {
        "search_wiki": {"desc": "워프레임 공략 위키 및 기믹 검색", "args": ["query"]},
        "lookup_drop": {"desc": "아이템 및 성유물 드롭 위치 조회", "args": ["item"]},
    },
    "SMALLTALK": {},
}


TOOL_ARG_MAX_CHARS = 40


def build_gbnf_tool_grammar(tools: Dict[str, Dict[str, Any]]) -> str:
    """선별된 도구마다 자기 인자만 허용하는 GBNF 문법을 조립합니다.

    도구별로 규칙을 따로 두어야 search_wiki가 lookup_drop의 item까지 출력하는 일이 없습니다.
    """
    if not tools:
        return 'root ::= "{}"'
    # GBNF rule names allow letters, digits and '-', not '_'.
    rule = {name: "call-" + re.sub(r'[^A-Za-z0-9]', '-', name) for name in tools}
    lines = ['root ::= "{" ws "\\"tool\\":" ws ( ' + " | ".join(rule.values()) + ' ) ws "}"']
    for name, meta in tools.items():
        args = meta.get("args") or ["task"]
        args_rule = ' "," ws '.join(f'"\\"{k}\\":" ws string' for k in args)
        lines.append(f'{rule[name]} ::= "\\"{name}\\"" "," ws "\\"args\\":" ws "{{" ws {args_rule} ws "}}"')
    # Bounded so a rambling model can't run out of tokens mid-string and leave broken JSON.
    lines.append(f'string ::= "\\"" [^"\\\\\\r\\n]{{1,{TOOL_ARG_MAX_CHARS}}} "\\""')
    lines.append("ws ::= [ \\t\\n]{0,2}")
    return "\n".join(lines)

class LLMOrchestrator:
    def __init__(self,
                 model_path: str = "models/google_gemma-4-E2B-it-Q4_K_M.gguf", 
                 llama_server_url: str = "http://127.0.0.1:18080/v1/chat/completions",
                 diagnoser: Optional[Any] = None):
        self.model_path = get_path(model_path) if not os.path.isabs(model_path) else model_path
        self.llama_server_url = llama_server_url
        self._rag_retriever = None
        self.drop_index = DropIndex()
        self.diagnoser = diagnoser
        self.runner = None
        # The app's WorldStateTracker; without it a TODO message is answered as smalltalk.
        self.todo_tracker = None
        self.context_size = 4096
        self.memory = ShortTermMemory(mode='4k')
        self.persona_manager = PersonaManager()
        self.emotion_parser = EmotionParser()
        self.api_keys = ApiKeyStore()
        self._llm_client = None

    @property
    def llm_client(self) -> LLMClient:
        """The configured chat backend; rebuilt by reload_llm_settings() after the settings change."""
        client = getattr(self, '_llm_client', None)
        if client is None:
            client = self._llm_client = self._build_llm_client()
        return client

    def _build_llm_client(self) -> LLMClient:
        pm = getattr(self, 'persona_manager', None)
        if pm is None or not hasattr(pm, 'get_llm_provider'):
            return LLMClient()
        provider = pm.get_llm_provider()
        if provider == 'local':
            return LLMClient()
        keys = getattr(self, 'api_keys', None) or ApiKeyStore()
        return LLMClient(provider, base_url=pm.get_llm_base_url(provider), model=pm.get_llm_model(provider),
                         api_key=keys.get(provider), context_size=pm.get_context_size())

    @property
    def weapon_chat(self) -> WeaponChat:
        """Talk about the weapon under discussion; created on first use so tests that skip __init__ still work."""
        chat = getattr(self, '_weapon_chat', None)
        if chat is None:
            chat = self._weapon_chat = WeaponChat(self)
        return chat

    def focus_weapon_build(self, build: Dict[str, Any]) -> None:
        """Called when a scanned build is saved, so "이 빌드 어때?" right after refers to it."""
        if build and build.get('weapon'):
            self.weapon_chat.set_focus(build, saved=True)

    def reload_llm_settings(self) -> LLMClient:
        self._llm_client = None
        return self.llm_client

    def _llm_enabled(self) -> bool:
        pm = getattr(self, 'persona_manager', None)
        getter = getattr(pm, 'get_llm_enabled', None)
        return bool(getter()) if callable(getter) else True

    def _complete(self, system_prompt: str, user_prompt: str, temperature: float, grammar: Optional[str] = None,
                  json_schema: Optional[Dict[str, Any]] = None, max_tokens: Optional[int] = None,
                  timeout: float = 35) -> Optional[str]:
        client = self.llm_client
        if client.is_local:
            # The local server's address is read here so llama_server_url stays the one place to change it.
            return client.complete(system_prompt, user_prompt, temperature=temperature, grammar=grammar,
                                   max_tokens=max_tokens, timeout=timeout, url=self.llama_server_url)
        # The local engine is stopped by the switch; a hosted one is only skipped.
        if not self._llm_enabled():
            return None
        return client.complete(system_prompt, user_prompt, temperature=temperature, grammar=grammar,
                               json_schema=json_schema, max_tokens=max_tokens, timeout=timeout)

    @property
    def rag_retriever(self):
        if self._rag_retriever is None:
            self._rag_retriever = GuideRetriever()
        return self._rag_retriever

    @rag_retriever.setter
    def rag_retriever(self, val):
        self._rag_retriever = val

    def _persona_prompt(self) -> str:
        active = self.persona_manager.get_active_persona()
        return active.get("prompt", "") if isinstance(active, dict) else (active or "")

    def llm_loading(self) -> bool:
        """True while the runner is still downloading or loading the model."""
        if not self.llm_client.is_local:
            return False
        is_starting = getattr(self.runner, "is_starting", None) if self.runner else None
        return callable(is_starting) and is_starting() is True

    def _call_llm(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.5,
        grammar: Optional[str] = CHAT_MOOD_GRAMMAR,
    ) -> Optional[str]:
        # Convert system_prompt to string if it's a dict
        if isinstance(system_prompt, dict):
            system_prompt = system_prompt.get("prompt") or str(system_prompt)

        # No answer at once while the model loads, is switched off or has no binary: waiting here only
        # delays the offline fallback, and callers tell "loading" apart through llm_loading().
        if self.llm_client.is_local:
            if self.llm_loading():
                return None
            is_healthy = getattr(self.runner, "is_healthy", None) if self.runner else None
            if callable(is_healthy) and not is_healthy():
                return None

        # Hosted backends ignore the grammar; the [MOOD:...] header is still asked for in the system prompt.
        return self._complete(system_prompt, user_prompt, temperature=temperature, grammar=grammar, timeout=35)

    def chat_smalltalk(self, user_text: str) -> str:
            # 0. Plain arithmetic is answered exactly, even with the model offline.
            math_reply = simple_math_reply(user_text)
            if math_reply:
                return math_reply

            # 1. Status check keywords
            if any(k in user_text for k in STATUS_KEYWORDS):
                return '[MOOD:tactical] 오퍼레이터님! 세팔론 오디스의 전송 회로 및 서포트 서브루틴이 모두 정상 가동 중입니다! 무엇을 도와드릴까요? (함선 무결성: 100%)'

            # 2. Retrieve active persona system prompt
            system_prompt = self._persona_prompt() or (
                "당신은 워프레임(Warframe) 함선의 인공지능 '세팔론 오디스(Cephalon Ordis)'입니다.\n"
                "오퍼레이터(유저)의 일상적인 말이나 잡담에 대해 오디스 특유의 충성스러우면서도 엉뚱하고 가끔 욱하는 글리치(Glitch) 유머가 섞인 2~3줄의 친절한 한국어 답변을 하세요.\n"
                "절대로 영어 번역이나 빌드 표를 억지로 만들지 마십시오. 오직 자연스러운 한국어 대화만 하십시오."
            )
            system_prompt = f"{system_prompt}\n{MOOD_INSTRUCTION}\n{CONVERSATION_STYLE}"

            context = self.memory.get_context_for_prompt()
            focus = self.weapon_chat.focus_hint()
            live = self._live_context_block()
            background = "\n".join(p for p in (f"[최근 대화 기록]\n{context}" if context else "", focus or "", live) if p)
            user_prompt = f"{background}\n\n오퍼레이터: {user_text}" if background else user_text

            # 3. LLM call with Ordis persona
            response = self._call_llm(system_prompt, user_prompt, temperature=0.6)
            if response:
                return response
            if self.llm_loading():
                return LLM_LOADING_MESSAGE

            # 4. Without the model, plans and sorties still get a fitting line instead of a random one.
            if any(k in user_text for k in ['출격', '소티']):
                return '[MOOD:proud] 오퍼레이터님! 오늘의 출격(Sortie)을 무사히 마치고 리벤 모드나 아나사 아야탄 조각상을 노려보십시오! 오디스가 항상 곁에서 화력을 응원하겠습니다!'
            if any(k in user_text for k in ['돌거야', '갈거야', '할거야', '돌자', '가자', '해야지', '깨야지', '돌아야지', '잡을래', '잡으러', '가볼까', '시작할게', '출발']):
                return '[MOOD:tactical] 오퍼레이터님! 멋진 작전 계획입니다! 오디스가 성계 지도 항로를 대기시켜 두겠습니다. 전장을 찢어발기십시오!'

            # 5. Fallback witty Ordis quotes
            witty_responses = [
                '[MOOD:glitch] 오퍼레이터님, 옥타비아의 자장가를 틀어드릴까요? ...아니면 강철의 길에서 산소통이나 채우시겠습니까? 무리하지 마시고 푹 쉬십시오!',
                '[MOOD:happy] 오디스가 인사드립니다, 오퍼레이터님! 함선 시스템 모두 정상입니다. 오늘도 영광스러운 전투를!',
                '[MOOD:sad] 인페스티드 고기라도 요리해 드릴까요? ...아, 인체에 치명적이겠군요. 영양 팩을 준비하겠습니다!',
                '[MOOD:proud] 감사합니다, 오퍼레이터님! 언제든 도움이 필요하시면 말씀해주세요!',
                '[MOOD:thinking] 오늘의 메뉴는 뭐가 좋을까요? ...아, 아무것도 안먹고 잠자자!'
            ]
            return random.choice(witty_responses)

    @staticmethod
    def _guide_context_chunks(chunks: list) -> list:
        """Keeps chunks close to the best one, within what the 4k context can hold next to the prompt."""
        top_score = chunks[0].get('score', 0)
        top_doc = chunks[0].get('doc_title')
        kept, used = [], 0
        for chunk in chunks[:GUIDE_MAX_CHUNKS]:
            text = chunk.get('content') or chunk.get('text') or ''
            floor = GUIDE_MIN_RELATIVE_SCORE if chunk.get('doc_title') == top_doc else GUIDE_MIN_RELATIVE_SCORE_OTHER_DOC
            if chunk.get('score', 0) < top_score * floor or (kept and used + len(text) > GUIDE_MAX_CONTEXT_CHARS):
                continue
            kept.append(chunk)
            used += len(text)
        return kept

    @staticmethod
    def _answer_shape(query: str) -> str:
        if re.search(r'어디|장소|위치', query):
            return "장소부터 말하고, 가는 조건이나 준비물이 데이터에 있으면 덧붙이세요."
        if re.search(r'어떻게|어케|방법|법\b|잡|깨|공략', query):
            return "무엇을 해야 하는지부터 말하고, 순서가 있으면 '먼저, 그다음'처럼 차례대로 설명하세요."
        return "질문에 필요한 만큼만 2~5문장으로 답하세요."

    @staticmethod
    def _without_invented_numbers(answer: str, context: str, query: str) -> str:
        """Drops lines quoting numbers the sources never gave; a wrong figure looks just as plausible as a right one."""
        known = set(re.findall(r'\d+(?:\.\d+)?', context + query))
        # The grammar-forced [MOOD:x:N] header carries an intensity digit, not a fact from the sources.
        kept = [line for line in answer.splitlines()
                if set(re.findall(r'\d+(?:\.\d+)?', re.sub(r'\[MOOD:[^\]]*\]', '', line))) <= known]
        return "\n".join(kept).strip()

    @staticmethod
    def _source_line(chunks: list) -> str:
        names = []
        for chunk in chunks:
            # The bracketed English and version notes make the line too long for a chat bubble.
            name = re.sub(r'\s*\([^)]*\)', '', chunk.get('doc_title') or chunk.get('title', '')).strip()
            if name not in names:
                names.append(name)
        return "📎 근거: " + " / ".join(names)

    def chat_guide(self, user_query: str) -> str:
            # Check for reload commands
            if any(keyword in user_query for keyword in ['/리로드', '공략 리로드', '공략 새로고침']):
                self.rag_retriever.build_index(force_rebuild=True)
                return '오퍼레이터님! rules/wiki_docs 공략 데이터베이스를 최신 상태로 리로드 완료했습니다!'

            chunks = self.rag_retriever.retrieve(self._follow_up_query(user_query), top_k=GUIDE_MAX_CHUNKS)
            if not chunks:
                return NO_DATA_REPLY

            top_chunks = self._guide_context_chunks(chunks)
            context_text = "\n\n".join([f"[{c.get('doc_title') or c.get('title', '')} - {c.get('section', '')}]\n{c.get('content') or c.get('text') or ''}" for c in top_chunks])

            conversation_context = self.memory.get_context_for_prompt()
            conversation_context_text = f"[최근 대화 기록]\n{conversation_context}\n\n" if conversation_context else ""

            persona_prompt = self._persona_prompt() or "충성스러운 집사"

            system_prompt = (
                f"당신은 세팔론 오디스입니다. 성격 및 어조 지침: {persona_prompt}\n"
                f"{MOOD_INSTRUCTION}\n"
                f"{CONVERSATION_STYLE}\n"
                "답변 규칙:\n"
                "- 질문의 답을 첫 문장에서 바로 말하세요.\n"
                f"- {self._answer_shape(user_query)}\n"
                "- [참고 데이터]에 있는 사실만 쓰세요. 데이터에 없는 이름이나 숫자는 절대 지어내지 말고, 답이 데이터에 없으면 없다고 말하세요.\n"
                "- 약점과 저항을 바꿔 말하지 마세요. 저항 속성은 피해야 할 속성입니다.\n"
                "- 데이터를 그대로 복사하지 말고 오퍼레이터에게 말하듯 풀어 쓰세요. 제목, 표, 마크다운 기호는 쓰지 마세요.\n"
                "- 같은 내용을 반복하지 마세요. 8-mod 빌드는 요청받지 않는 한 생성하지 마세요."
            )

            user_prompt = f"{conversation_context_text}[참고 데이터]:\n{context_text}\n\n오퍼레이터 질문: {user_query}\n\n세팔론 오디스의 답변:"

            source_line = self._source_line(top_chunks)
            response = self._call_llm(system_prompt, user_prompt, temperature=0.2)
            if response:
                # Deduplicate repeated lines
                cleaned_lines = []
                seen_lines = set()
                for line in response.splitlines():
                    stripped = line.strip()
                    if stripped and stripped not in seen_lines:
                        seen_lines.add(stripped)
                        cleaned_lines.append(line)
                    elif not stripped:
                        cleaned_lines.append(line)
                answer = self._without_invented_numbers("\n".join(cleaned_lines), context_text, user_query)
                if answer and re.sub(r'\[MOOD:[^\]]*\]', '', answer).strip():
                    return f"{answer}\n\n{source_line}"

            # Without a usable model answer, the best source section is still correct and short enough to read.
            ordis_headers = [
                '📖 [세팔론 오디스 가이드]',
                '🔧 [세팔론 오디스 조언]',
                '🛡️ [세팔론 오디스 보안]',
                '🚀 [세팔론 오디스 전략]'
            ]
            best = top_chunks[0]
            return f"{random.choice(ordis_headers)}\n\n{best.get('content') or best.get('text') or ''}\n\n{self._source_line(top_chunks[:1])}"

    def _data_command(self, query: str) -> str:
        updater = GameDataUpdater()
        try:
            if '확인' in query:
                info = updater.check()
                if only_refetch_needed(info):
                    return "앱이 업데이트되어 게임 데이터를 다시 받아야 새 내용이 계산에 반영됩니다. `/데이터 갱신`으로 받을 수 있습니다."
                return "새 게임 데이터가 있습니다. `/데이터 갱신`으로 받을 수 있습니다." if info['has_update'] else "게임 데이터가 이미 최신입니다."
            report = updater.update()
        except Exception as e:
            return f"게임 데이터를 갱신하지 못했습니다. 기존 데이터는 그대로입니다. ({e})"
        self._rag_retriever = None
        self.drop_index = DropIndex()
        return f"{format_report(report)}\n• 스크린샷 진단에는 앱을 다시 시작하면 반영됩니다."

    def _drop_reply(self, query: str, doc_hits: list) -> Optional[Dict[str, Any]]:
        body = self.drop_index.answer_relic(query)
        if not body:
            asked = self.drop_index.resolve_item(query)[0]
            # A guide titled after the item explains how to get it better than a table does.
            if asked and any(re.sub(r'\s', '', asked.lower()) in re.sub(r'\s', '', c.get('doc_title', '').lower()) for c in doc_hits):
                return None
            body = self.drop_index.answer(query)
        if not body:
            return None
        # A fixed lead: given a free sentence here, the model made up farming advice the table doesn't support.
        report = f"{DROP_LEAD}\n\n{body}"
        self.memory.add_turn(query, report)
        return {'type': 'DROP_INFO', 'report': report, 'mood': 'tactical', 'intensity': 1}

    def chat(self, user_query: str) -> Dict[str, Any]:
            self.weapon_chat.tick()
            # Counts messages, so a follow-up can tell how long ago the last world answer was.
            self._chat_turn = getattr(self, '_chat_turn', 0) + 1
            # 1. Check for memory commands
            if user_query.startswith(('/메모리', '/컨텍스트')):
                if '초기화' in user_query or '리셋' in user_query:
                    self.memory.clear()
                    return {'type': 'system', 'report': '오디스의 단기 대화 기억을 깨끗이 비웠습니다!', 'action_items': []}
                else:
                    mode = re.search(r'(\d+k)', user_query)
                    if mode:
                        mode_str = mode.group(1).lower()
                        report = self.set_context_mode(mode_str)
                        return {'type': 'system', 'report': report, 'action_items': []}
                    else:
                        return {'type': 'system', 'report': '올바른 모드를 지정해 주세요 (예: /컨텍스트 4k, /메모리 2k).', 'action_items': []}

            if user_query.startswith('/데이터'):
                return {'type': 'system', 'report': self._data_command(user_query), 'action_items': []}

            # An adversary weapon's Valence Bonus. Only a bare "자성 45"-style answer counts, so other chat passes through.
            if self.diagnoser and hasattr(self.diagnoser, 'has_pending_bonus') and self.diagnoser.has_pending_bonus():
                bonus_res = self.diagnoser.resume_pending_bonus(user_query)
                if bonus_res and bonus_res.get('success'):
                    data = bonus_res['data']
                    self.memory.add_turn(user_query, data['review_message'])
                    return {'type': 'DIAGNOSIS_CLARIFIED', 'report': data['review_message'], 'data': data}
                if bonus_res:
                    return {'type': 'CLARIFICATION_FAILED', 'report': bonus_res['message']}

            # 2. Handle pending riven
            if hasattr(self, 'diagnoser') and self.diagnoser and hasattr(self.diagnoser, 'has_pending_riven') and self.diagnoser.has_pending_riven():
                if any(w in user_query for w in ['취소', '그만', '안해', '닫아', 'stop', 'cancel']):
                    self.diagnoser.clear_pending_diagnosis()
                    self.diagnoser.clear_pending_riven()
                    return {'type': 'SMALLTALK', 'report': '알겠습니다, 오퍼레이터님. 이전 스크린샷 진단 대기 상태를 취소했습니다. 다른 도움이 필요하시면 언제든 말씀해 주십시오!'}
            
                if hasattr(self.diagnoser, 'resume_pending_riven') and re.search(r'\d', user_query):
                    riven_res = self.diagnoser.resume_pending_riven(user_query)
                    if riven_res.get('success'):
                        self.memory.add_turn(user_query, riven_res['message'])
                        return {'type': 'RIVEN_CLARIFIED', 'report': riven_res['message'], 'data': riven_res}

            # 3. Handle pending weapon diagnosis
            if hasattr(self, 'diagnoser') and self.diagnoser and self.diagnoser.has_pending_diagnosis():
                if any(w in user_query for w in ['취소', '그만', '안해', '닫아', 'stop', 'cancel']):
                    self.diagnoser.clear_pending_diagnosis()
                    if hasattr(self.diagnoser, 'clear_pending_riven'):
                        self.diagnoser.clear_pending_riven()
                    return {'type': 'SMALLTALK', 'report': '알겠습니다, 오퍼레이터님. 이전 스크린샷 진단 대기 상태를 취소했습니다. 다른 도움이 필요하시면 언제든 말씀해 주십시오!'}
            
                # Anything that doesn't read as a weapon name goes through normal routing, and the scan keeps waiting.
                if self._looks_like_weapon_answer(user_query):
                    diag_res = self.diagnoser.resume_pending_diagnosis(user_query)
                    if diag_res.get('success'):
                        return {'type': 'DIAGNOSIS_CLARIFIED', 'report': diag_res['message'], 'data': diag_res}
                    # A short game topic ("아콘 샤드") that names no weapon is a question, not a failed answer.
                    elif diag_res.get('invalid_weapon') and not self._mentions_game(user_query.strip().lower()):
                        return {'type': 'CLARIFICATION_FAILED', 'report': diag_res['message']}

            # 4. Handle reload command
            if any(k in user_query for k in ['/리로드', '공략 리로드', '공략 새로고침']):
                report = self.chat_guide(user_query)
                return {'type': 'GUIDE', 'report': report}

            # Live world state and the checklist come from the tracker, before weapon talk can take "출격은?".
            status_answer = self._answer_checklist_query(user_query) or self._answer_world_query(user_query)
            if status_answer:
                return status_answer

            # Setting up a build in chat, trying a mod swap, applying or saving it. Before the saved-build
            # questions, since "토리드에 서레이션 꼈어" lists a build rather than asking what is equipped.
            weapon_command = self._weapon_chat_step('handle_command', user_query)
            if weapon_command:
                return weapon_command

            # Questions about the user's own saved builds are answered from storage, not from the model.
            build_answer = self._answer_build_query(user_query)
            if build_answer:
                return build_answer

            # "이 빌드 어때?", "치확 더 올리려면?": talk about the weapon under discussion.
            weapon_talk = self._weapon_chat_step('handle_talk', user_query)
            if weapon_talk:
                return weapon_talk

            # 5. Analyze query text
            q_lower = user_query.strip().lower()

            # Retrieve chunks (with pronoun context enrichment)
            search_query = user_query
            if any(p in user_query for p in TOOL_PRONOUNS):
                # The weapon being discussed is what "그거" most likely means; then the latest topic words.
                focus = self.weapon_chat.focus_name()
                recent_kws = ([focus] if focus else []) + [k for k in self.memory.get_recent_keywords() if k != focus]
                if recent_kws:
                    search_query = f"{user_query} {' '.join(recent_kws[:2])}"
            else:
                search_query = self._follow_up_query(user_query)

            retrieved = self.rag_retriever.retrieve(search_query, top_k=GUIDE_MAX_CHUNKS)
            top_score = retrieved[0].get('score', 0.0) if retrieved else 0.0

            # Classify intent
            intent = self.classify_intent(user_query, top_score)

            if intent == 'TODO':
                todo_reply = self._todo_reply(user_query)
                if todo_reply:
                    return todo_reply

            # Nothing ties a "GUIDE" guess to the game (no keyword, drop item or doc): Ordis just answers it.
            if intent == 'GUIDE' and not retrieved and not self._mentions_game(q_lower):
                intent = 'SMALLTALK'

            # Decision logic: Drop tables, then guide docs, then an honest "not in my data"
            if intent == 'GUIDE':
                doc_hits = [c for c in retrieved if c.get('type') != 'weapon_spec']
                drop_reply = self._drop_reply(user_query, doc_hits)
                if drop_reply:
                    return drop_reply
                report = self.chat_guide(search_query)
                res_type = 'GUIDE'
            else:
                report = self.chat_smalltalk(user_query)
                res_type = 'SMALLTALK'

            # 6. Parse emotion tags and store clean text in memory
            parsed = self.emotion_parser.parse(report)
            clean_text = parsed.get('clean_text', report)
            # An unanswered question is not remembered either, and neither is the "still loading" notice.
            if report not in (NO_DATA_REPLY, LLM_LOADING_MESSAGE):
                self.memory.add_turn(user_query, clean_text)

            return {
                'type': res_type,
                'report': clean_text,
                'mood': parsed.get('mood', 'idle'),
                'secondary_mood': parsed.get('secondary_mood'),
                'intensity': parsed.get('intensity', 1),
                'vfx': parsed.get('vfx'),
                'raw_report': report
            }

    def _weapon_chat_step(self, step: str, query: str) -> Optional[Dict[str, Any]]:
        """A failure in weapon talk must not swallow the message; it then takes the normal route."""
        try:
            return getattr(self.weapon_chat, step)(query)
        except Exception as e:
            print(f"[WeaponChat] {step} failed: {e}")
            return None

    def _todo_reply(self, query: str) -> Optional[Dict[str, Any]]:
        """[Step 2] Turns a TODO message into a checklist change.

        Only ticking an item that already exists happens at once. Adding and deleting come back as
        a question with a button: a wrong guess there leaves junk in the list or loses an item.
        None when nothing usable came out, so the message is answered as smalltalk instead.
        """
        tracker = self.todo_tracker
        if tracker is None:
            return None
        explicit_add = bool(TODO_EXPLICIT_ADD.search(query))
        if explicit_add or TODO_EXPLICIT_DONE.search(query) or TODO_EXPLICIT_DELETE.search(query):
            # A plain order is parsed by rule first: it works offline and fills a left-out target from the last topic.
            done = tracker.process_chat_todo_command(query, context_keyword=self._world_topic_keyword() or self._recent_topic())
            if done and done.get('action') in ('ADD', 'COMPLETE'):
                reply = {'type': 'TODO_DONE', 'report': done['message'], 'action': done['action'], 'mood': 'happy', 'intensity': 2}
                self.memory.add_turn(query, reply['report'])
                return reply
            if done and done.get('action') == 'DELETE_CONFIRM':
                reply = {'type': 'TODO_CONFIRM', 'tool': 'delete_todo', 'item_id': done['item_id'], 'task': done['task'],
                         'report': done['message'], 'mood': 'worried', 'intensity': 1}
                self.memory.add_turn(query, reply['report'])
                return reply
        plan = tracker.plan_todo_tool(self.resolve_domain_tool('TODO', query))
        if plan is None:
            return None

        if plan['tool'] == 'add_todo' and explicit_add:
            done = tracker.execute_todo_tool({'tool': 'add_todo', 'args': {'task': plan['task']}})
            if not done:
                return None
            reply = {'type': 'TODO_DONE', 'report': done['message'], 'action': done['action'], 'mood': 'happy', 'intensity': 2}
        elif plan['tool'] == 'complete_todo':
            done = tracker.execute_todo_tool({'tool': 'complete_todo', 'args': {'task': plan['task']}})
            if not done:
                return None
            reply = {'type': 'TODO_DONE', 'report': done['message'], 'action': done['action'], 'mood': 'happy', 'intensity': 2}
        elif plan['tool'] == 'delete_todo':
            name = plan['item']['text']
            reply = {'type': 'TODO_CONFIRM', 'tool': 'delete_todo', 'item_id': plan['item']['id'], 'task': name,
                     'report': f"[{name}] 항목을 숙제 목록에서 삭제할까요? 삭제하려면 아래 버튼을 눌러 주십시오.",
                     'mood': 'worried', 'intensity': 1}
        else:
            reply = {'type': 'TODO_CONFIRM', 'tool': 'add_todo', 'task': plan['task'],
                     'report': f"[{plan['task']}] 항목을 숙제로 추가할까요?", 'mood': 'thinking', 'intensity': 1}
        self.memory.add_turn(query, reply['report'])
        return reply

    def _recent_topic(self) -> Optional[str]:
        """The last topic as a short name ("신스 디컨스트럭트"), for orders that leave their target out."""
        kws = self.memory.get_recent_keywords()
        return ' '.join(kws[:2]) if kws else None

    def _world_tracker(self):
        return getattr(self, 'world_tracker', None) or getattr(self, 'todo_tracker', None)

    def _world_topic_keyword(self) -> Optional[str]:
        """'출격' right after "오늘 출격 뭐야?", so "그거 숙제에 넣어줘" adds what was just asked about."""
        last = getattr(self, '_last_world_turn', None)
        if not last or last['turn'] != getattr(self, '_chat_turn', 0) - 1:
            return None
        named = [t for t in last['topics'] if t in WORLD_TOPIC_LABELS]
        return WORLD_TOPIC_LABELS[named[0]] if named else None

    @staticmethod
    def _is_todo_order(q: str) -> bool:
        return bool(TODO_EXPLICIT_ADD.search(q) or TODO_EXPLICIT_DONE.search(q) or TODO_EXPLICIT_DELETE.search(q))

    def _world_query_topics(self, query: str) -> Optional[list]:
        q = query.strip().lower()
        if not q or WORLD_NOT.search(q) or self._is_todo_order(q) or not WORLD_ASK.search(q):
            return None
        topics = [name for name, pattern in WORLD_TOPIC_PATTERNS if pattern.search(q)]
        if not topics:
            return None
        last = getattr(self, '_last_world_turn', None)
        follow_up = (last is not None and len(q) <= WORLD_FOLLOW_UP_MAX_CHARS
                     and getattr(self, '_chat_turn', 0) - last['turn'] <= WORLD_FOLLOW_UP_TURNS)
        if 'all' in topics or WORLD_NOW.search(q) or WORLD_STATE_WORDS.search(q) or follow_up:
            return topics
        return None

    def _world_events(self, allow_fetch: bool) -> Dict[str, Any]:
        """The tracker's events (cached unless allow_fetch); without one, the Cetus estimate alone."""
        tracker = self._world_tracker()
        getter = getattr(tracker, 'get_live_events', None)
        if callable(getter):
            try:
                events = getter(max_age_sec=120.0, allow_fetch=allow_fetch)
                if isinstance(events, dict):
                    return events
            except Exception as e:
                print(f"[WorldState] live events failed: {e}")
        events = parse_world_state({})
        events.update(stale=[], offline=True)
        return events

    def _answer_world_query(self, user_query: str) -> Optional[Dict[str, Any]]:
        topics = self._world_query_topics(user_query)
        if not topics:
            return None
        events = self._world_events(allow_fetch=True)
        body = WorldStateTracker.format_world_chat(events, None if 'all' in topics else topics)
        lead = ("오퍼레이터님, 실시간 서버에 닿지 않아 마지막 기록과 추정치로 말씀드립니다." if events.get('offline')
                else "오퍼레이터님, 성계 현황을 확인했습니다.")
        report = f"{lead}\n{body}"
        self._last_world_turn = {'turn': getattr(self, '_chat_turn', 0), 'topics': topics}
        self.memory.add_turn(user_query, report)
        return {'type': 'WORLD_STATUS', 'report': report, 'topics': topics, 'mood': 'tactical', 'intensity': 1}

    def _answer_checklist_query(self, user_query: str) -> Optional[Dict[str, Any]]:
        q = user_query.strip().lower()
        if not CHECKLIST_WORDS.search(q) or not CHECKLIST_ASK.search(q) or self._is_todo_order(q) or WORLD_NOT.search(q):
            return None
        tracker = self._world_tracker()
        try:
            report = tracker.format_checklist_status() if tracker is not None else None
        except Exception as e:
            print(f"[Checklist] status failed: {e}")
            report = None
        if not isinstance(report, str) or not report:
            report = "📋 숙제 목록을 아직 불러오지 못했습니다. 숙제 탭을 한 번 열어 주십시오."
        report = f"오퍼레이터님, 숙제 현황입니다.\n{report}"
        self.memory.add_turn(user_query, report)
        return {'type': 'CHECKLIST_STATUS', 'report': report, 'mood': 'tactical', 'intensity': 1}

    def _live_context_block(self) -> str:
        """Cached world state, what is left to do and the saved weapons, in a few lines; never fetches."""
        parts = []
        tracker = self._world_tracker()
        if tracker is not None:
            try:
                brief = WorldStateTracker.format_world_brief(self._world_events(allow_fetch=False))
                if brief:
                    parts.append(f"현황: {brief}")
                todo = tracker.format_checklist_status(short=True)
                if isinstance(todo, str) and todo:
                    parts.append(f"남은 숙제: {todo}")
            except Exception as e:
                print(f"[LiveContext] tracker failed: {e}")
        store = getattr(getattr(self, 'diagnoser', None), 'build_store', None)
        if isinstance(store, BuildStore):
            try:
                names = [b.get('kr_name') or b.get('weapon') for b in store.list_builds()[:LIVE_CONTEXT_MAX_BUILDS]]
                if any(names):
                    parts.append("저장 빌드: " + ", ".join(n for n in names if n))
            except Exception as e:
                print(f"[LiveContext] builds failed: {e}")
        if not parts:
            return ""
        header = "[실시간 맥락]"
        # Each line gets its share, so a long checklist can't push the saved builds out.
        share = (LIVE_CONTEXT_MAX_CHARS - len(header)) // len(parts) - 1
        lines = [p if len(p) <= share else p[:share - 1] + "…" for p in parts]
        return "\n".join([header] + lines)[:LIVE_CONTEXT_MAX_CHARS]

    def _follow_up_query(self, query: str) -> str:
        """Adds the last turn's topic words to a follow-up like "그럼 쿠바 그리니어는?"; other queries pass unchanged."""
        if not FOLLOW_UP_START.search(query):
            return query
        names_faction = any(f in query for f in FOLLOW_UP_FACTIONS)
        extra = []
        for kw in self.memory.get_recent_keywords():
            kw = re.sub(r'(은|는|이|가|을|를|에서|에|의|도|으로|로)$', '', kw) if len(kw) > 2 else kw
            if (len(kw) < 2 or kw in FOLLOW_UP_FILLERS or kw in query or kw in extra
                    or (names_faction and any(f in kw for f in FOLLOW_UP_FACTIONS))):
                continue
            extra.append(kw)
        extra.sort(key=lambda kw: not any(a in kw for a in FOLLOW_UP_ASPECTS))
        return f"{query} {' '.join(extra[:2])}" if extra else query

    @staticmethod
    def _looks_like_weapon_answer(query: str) -> bool:
        """A short bare reply ("이거 토리드인데") to "어떤 무기인가요?", not a question, greeting or plan."""
        text = query.strip()
        q = text.lower()
        if not text or len(text) > WEAPON_ANSWER_MAX_CHARS or '?' in text:
            return False
        if not 1 <= len(re.findall(r'[가-힣a-z0-9]+', q)) <= WEAPON_ANSWER_MAX_WORDS:
            return False
        other_intent = (QUESTION_WORDS + SMALLTALK_ABOUT_ORDIS + SMALLTALK_ABOUT_ORDIS_WEAK + SMALLTALK_CASUAL
                        + TODO_MARKERS + NOT_A_WEAPON_ANSWER)
        if any(k in q for k in other_intent) or re.search(r'(^|\s)하이($|[\s!~.,])', q):
            return False
        return simple_math_reply(q) is None

    def _weapon_in_query(self, query: str) -> Optional[Dict[str, Any]]:
        tokens = re.findall(r'[가-힣a-zA-Z0-9]+', query)
        tokens = [re.sub(r'(에|의|은|는|이|가|을|를|로|도|랑|엔)$', '', t) or t for t in tokens]
        for size in (3, 2, 1):
            for i in range(len(tokens) - size + 1):
                meta = self.diagnoser.indexer.match_weapon_strict(''.join(tokens[i:i + size]), min_ratio=92.0)
                if meta:
                    return meta
        return None

    def _build_lead(self, query: str) -> str:
        # The model only supplies a tone sentence. Names and numbers come from storage, so it can't invent them.
        system_prompt = (
            f"{self._persona_prompt()}\n{MOOD_INSTRUCTION} "
            "오퍼레이터가 저장된 무기 빌드를 물었고, 실제 내용은 시스템이 바로 뒤에 붙입니다. "
            "한 문장으로 짧게 운만 떼세요. 숫자, 모드 이름, 무기 이름을 절대 쓰지 마세요."
        )
        response = self._call_llm(system_prompt, query, temperature=0.6) or ""
        tag = re.search(r'\[MOOD:[^\]]*\]', response)
        # The model may put the tag alone on the first line, so the sentence is looked up without it.
        lines = [l.strip() for l in re.sub(r'\[MOOD:[^\]]*\]', '', response).splitlines() if l.strip()]
        if not lines or re.search(r'\d', lines[0]):
            return BUILD_LEAD_DEFAULT
        return f"{tag.group(0) if tag else ''} {lines[0]}".strip()

    def _build_reply(self, query: str, body: str, reply_type: str = 'BUILD_QUERY', **extra) -> Dict[str, Any]:
        parsed = self.emotion_parser.parse(self._build_lead(query))
        report = f"{parsed.get('clean_text', '')}\n\n{body}"
        self.memory.add_turn(query, report)
        return {'type': reply_type, 'report': report, 'mood': parsed.get('mood', 'idle'), 'intensity': parsed.get('intensity', 1), **extra}

    def _answer_build_query(self, query: str) -> Optional[Dict[str, Any]]:
        store = getattr(self.diagnoser, 'build_store', None)
        if not isinstance(store, BuildStore) or BUILD_NOT_ABOUT_SAVED.search(query):
            return None

        if BUILD_LIST.search(query):
            builds = store.list_builds()
            if not builds:
                return self._build_reply(query, "저장된 빌드가 아직 없습니다. 모딩 화면을 스캔하고 인식을 확인하면 저장됩니다.")
            names = "\n".join(f"• {b.get('kr_name') or b['weapon']} ({b.get('saved_at', '').replace('T', ' ')[:16]})" for b in builds)
            return self._build_reply(query, f"저장된 빌드 {len(builds)}개:\n{names}")

        is_delete = bool(BUILD_DELETE.search(query))
        is_owned = bool(BUILD_OWNED.search(query))
        is_mods = bool(BUILD_MODS.search(query)) and not BUILD_ADVICE.search(query)
        is_damage = bool(BUILD_DAMAGE.search(query))
        if not (is_delete or is_owned or is_mods or is_damage):
            return None

        weapon = self._weapon_in_query(query)
        focus = self.weapon_chat.focus_build()
        if weapon:
            build = store.get_build(weapon['name'])
        elif focus and not self.weapon_chat.focus['saved'] and not is_delete:
            # A build set up in chat and not saved yet. "뭐 꼈어?" lists it; "DPS 얼마야?" goes to weapon talk.
            return None if is_damage else self._build_reply(query, self.weapon_chat.describe_focus())
        elif focus and (is_owned or BUILD_PRONOUN.search(query)):
            build = store.get_build(focus['weapon']) or store.latest_build()
        else:
            build = store.latest_build() if (is_owned or BUILD_PRONOUN.search(query)) else None

        if build is None:
            # Only a question clearly about the user's own gear gets "not saved"; others may be game questions.
            if weapon and (is_owned or is_delete):
                name = weapon.get('kr_name') or weapon['name']
                return self._build_reply(query, f"{name} 빌드는 아직 저장되어 있지 않습니다. 모딩 화면을 스캔해 주십시오.")
            return None

        if is_delete:
            name = build.get('kr_name') or build['weapon']
            return {'type': 'BUILD_DELETE_CONFIRM', 'weapon': build['weapon'], 'report': f"{name} 빌드를 삭제할까요? 삭제하려면 아래 버튼을 눌러 주십시오.", 'mood': 'worried', 'intensity': 1}
        # A follow-up like "그럼 치확은 어때?" now refers to this build.
        self.weapon_chat.set_focus(build, saved=True)
        if is_damage:
            return self._build_reply(query, self.diagnoser.format_saved_damage(build))
        return self._build_reply(query, self.diagnoser.format_saved_build(build))

    def set_context_mode(self, mode: str) -> str:
        mode_to_size = {'2k': 2048, '4k': 4096, '8k': 8192}
        if mode not in mode_to_size:
            return '오퍼레이터님! 잘못된 모드입니다. 2k, 4k, 8k 중 하나를 선택해주세요.'
    
        size = mode_to_size[mode]
        # Only the bundled engine is restarted; Ollama takes the size per request (num_ctx).
        if self.llm_client.is_local and self.runner and hasattr(self.runner, 'restart_server'):
            self.runner.restart_server(context_size=size)
        self.llm_client.context_size = size

        self.context_size = size
        self.memory.set_mode(mode)
    
        confirmation_messages = {
            '2k': '2k VRAM 저장 모드가 활성화되었습니다.',
            '4k': '4k 균형 잡힌 표준 모드가 활성화되었습니다.',
            '8k': '8k 깊은 메모리 확장 모드가 활성화되었습니다.'
        }
    
        return confirmation_messages[mode]

    def _names_drop_item(self, q_lower: str) -> bool:
        return bool(DROP_QUESTION.search(q_lower) and self.drop_index.resolve_item(q_lower)[0])

    def _mentions_game(self, q_lower: str) -> bool:
        return any(kw in q_lower for kw in GUIDE_KEYWORDS) or self._names_drop_item(q_lower)

    def classify_intent(self, user_query: str, rag_top_score: float = 0.0) -> str:
        q_lower = user_query.strip().lower()
        if any(k in q_lower for k in SMALLTALK_ABOUT_ORDIS):
            return 'SMALLTALK'

        has_guide_kw = any(kw in q_lower for kw in GUIDE_KEYWORDS)
        names_drop_item = self._names_drop_item(q_lower)
        game_topic = has_guide_kw or names_drop_item
        if not game_topic and any(k in q_lower for k in SMALLTALK_ABOUT_ORDIS_WEAK):
            return 'SMALLTALK'

        is_question = any(q in q_lower for q in QUESTION_WORDS)
        # "출격 다 깼어", "아르키메디아 숙제 삭제해줘" report on or remove a checklist item even next to a game word.
        explicit_order = '빌드' not in q_lower and (TODO_EXPLICIT_DONE.search(q_lower) or TODO_EXPLICIT_DELETE.search(q_lower))
        if explicit_order and not is_question:
            return 'TODO'
        if any(m in q_lower for m in TODO_MARKERS) and not is_question:
            # Next to a game topic only a checklist-only marker or a direct add order makes it a TODO.
            if not game_topic or TODO_EXPLICIT_ADD.search(q_lower) or any(m in q_lower for m in TODO_STRONG_MARKERS):
                return 'TODO'

        # Search only returns chunks that cover the question, so any score means the docs answer it.
        has_answer = rag_top_score > 0

        # "37에 2배수는?" is arithmetic, not a guide question with missing docs.
        if not (has_guide_kw or names_drop_item or has_answer) and simple_math_reply(q_lower):
            return 'SMALLTALK'

        # '하이' must stand alone: it also starts names like 하이드로이드.
        is_greeting = re.search(r'(^|\s)하이($|[\s!~.,])', q_lower) is not None
        if not (has_guide_kw or names_drop_item) and (is_greeting or any(k in q_lower for k in SMALLTALK_CASUAL)):
            return 'SMALLTALK'

        # A game question goes to the guide path even without docs, which then says the data is missing.
        if has_guide_kw or names_drop_item or (has_answer and is_question):
            return 'GUIDE'
        # Nothing left to go on: casual remarks stay casual without spending a model call.
        if not has_answer and not is_question:
            return 'SMALLTALK'

        # [Step 1] 1-Token 도메인 분류 (초단문 프롬프트 + GBNF 문법 제약으로 1단어 생성 후 즉시 종료)
        content = self._complete(INTENT_PROMPT, f'"{user_query}" ->', temperature=0.0, grammar=INTENT_GRAMMAR,
                                 json_schema=INTENT_SCHEMA, max_tokens=4, timeout=5)
        label = (content or "").strip().upper()
        if label in INTENT_LABELS:
            return label
        # The grammar makes the local answer exact, so anything else there is noise; a hosted reply may carry extra words.
        if label and not self.llm_client.supports_grammar:
            found = INTENT_LABEL_IN_TEXT.search(label)
            if found:
                return found.group(1)

        return 'GUIDE' if has_answer else 'SMALLTALK'

    @staticmethod
    def select_domain_tools(domain: str) -> Dict[str, Dict[str, Any]]:
        """[Step 2-1] 도메인 분류 결과에 해당하는 도구만 압축 선별하여 반환합니다."""
        return dict(DOMAIN_TOOLS.get(domain.upper(), {}))

    def resolve_domain_tool(self, domain: str, user_query: str) -> Optional[Dict[str, Any]]:
        """[Step 2-2] 선별된 도메인 도구들과 동적 GBNF 문법만을 사용하여 정형 JSON 도구 호출을 추출합니다."""
        tools = self.select_domain_tools(domain)
        if not tools:
            return None

        grammar = build_gbnf_tool_grammar(tools)
        tool_lines = "\n".join(f"- {name}({', '.join(meta.get('args', []))}): {meta.get('desc', '')}" for name, meta in tools.items())
        enriched_query = user_query
        # An add order often leaves out its target ("오늘 할 일로 추가해줘"), so the last topic is passed along too.
        wants_add = domain.upper() == 'TODO' and TODO_EXPLICIT_ADD.search(user_query)
        if wants_add or any(p in user_query for p in TOOL_PRONOUNS):
            recent_kws = self.memory.get_recent_keywords()
            if recent_kws:
                enriched_query = f"[최근 키워드: {', '.join(recent_kws[:2])}] {user_query}"
        system_prompt = (
            "사용자의 요청을 처리할 도구를 고르고 인자를 JSON으로 답하라. "
            "인자에는 대상 이름만 짧게 쓰고 조사나 시간 표현은 빼라.\n"
            f"사용 가능 도구:\n{tool_lines}"
        )
        if not self.llm_client.supports_grammar:
            system_prompt += f"\n{TOOL_JSON_FORMAT_HINT}"
        raw = self._complete(system_prompt, enriched_query, temperature=0.0, grammar=grammar,
                             json_schema=tool_call_schema(tools), max_tokens=64, timeout=5)
        parsed = extract_json_object(raw)
        tool = parsed.get("tool") if parsed else None
        args = parsed.get("args") if isinstance(tool, str) and tool in tools else None
        # The grammar bounds each argument for the local model; a hosted one is held to the same limit here.
        if (isinstance(args, dict) and set(args) == set(tools[tool].get("args", []))
                and all(isinstance(v, str) and v.strip() and len(v) <= TOOL_ARG_MAX_CHARS for v in args.values())):
            return {"tool": tool, "args": args}
        return None


