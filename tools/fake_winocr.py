"""A deterministic stand-in for winocr, so the OCR pipeline can be checked on any OS.

It does not read the image. The text is drawn from game vocabulary with the exact pixels as the seed:
the same image always reads the same, and any change in what the pipeline hands to OCR changes the
text. That makes it a regression check for refactors, not a measure of recognition accuracy.
"""
import hashlib
import os
import random
from types import SimpleNamespace

MOD_NAMES = [
    '서레이션', '스플릿 체임버', '포인트 스트라이크', '바이탈 센스', '호넷 스트라이크', '배럴 디퓨젼', '리썰 토렌트',
    '프레셔 포인트', '오르건 섀터', '블러드 러쉬', '위핑 운즈', '헌터 뮤니션즈', '프라임드 포인트 블랭크',
    '갈바나이즈드 체임버', '갈바나이즈드 앱티튜드', '헤비 칼리버', '비질란티 아마먼츠', '인펙티드 클립',
    '크라이오 라운즈', '헬파이어', '스톰브링어', '프라임드 크라이오 라운즈', '컨디션 오버로드', '버서커 퓨리',
    '프라임드 리치', '스틸 차지', '갈바나이즈드 헬', '포인트 블랭크', '프라임드 슈레드', '클렌즈 인페스티드',
    '갈바나이즈드 새비', '프라임드 타겟 크래커', '아말감 배럴 디퓨젼', '새크리피셜 스틸', '트루 스틸', '애시드 쉘즈',
    '칠링 그래스프', '프라임드 피스톨 갬빗',
]
WEAPON_NAMES = ['소마 프라임', '브래튼', '쿠바 자르', '니카나 프라임', '라토 프라임', '토리드', '쿠바 브람마']
STAT_LINES = [
    '치명타 확률 24.5%', '치명타 피해 2.4x', '멀티샷 1.8', '연사력 10.5', '상태 이상 확률 18%', '피해 102.4',
    '수용량 60', '구성A', '+165% 피해', '+90% 치명타 확률', '+120% 치명타 피해', '10', '모두 표시', '기본 공격',
]
EXTRA = ['리벤', 'Crita-armatox', '코린트 Critatak', '드라0브', '나0 즈드', '갈B나이즈드', '人코프']

LATIN_NOISE = 'abcdefghijklmnopqrstuvwxyz'
HANGUL_NOISE = [chr(c) for c in range(0xAC00, 0xD7A4, 97)]


def _line_text(rng: random.Random) -> str:
    kind = rng.random()
    if kind < 0.40:
        text = rng.choice(MOD_NAMES)
    elif kind < 0.50:
        text = f'업그레이드 / {rng.choice(WEAPON_NAMES)}'
    elif kind < 0.85:
        text = rng.choice(STAT_LINES)
    else:
        text = rng.choice(EXTRA)
    # Misread a few characters the way OCR does.
    out = []
    for ch in text:
        if ch != ' ' and rng.random() < 0.08:
            out.append(rng.choice(HANGUL_NOISE) if '가' <= ch <= '힣' else rng.choice(LATIN_NOISE))
        else:
            out.append(ch)
    return ''.join(out)


def read(data: bytes, width: int, height: int, lang: str):
    # FAKE_OCR_SALT gives another, equally deterministic set of readings, to cover more code paths.
    salt = os.environ.get('FAKE_OCR_SALT', '')
    seed = hashlib.md5(data + f'|{width}x{height}|{lang}|{salt}'.encode()).digest()
    rng = random.Random(seed)
    lines = []
    for row in range(rng.randint(0, 6)):
        words = []
        x = 10
        for word in _line_text(rng).split():
            w = 14 * len(word)
            words.append(SimpleNamespace(text=word, bounding_rect=SimpleNamespace(x=x, y=12 + 30 * row, width=w, height=22)))
            x += w + 8
        if words:
            lines.append(SimpleNamespace(text=' '.join(wd.text for wd in words), words=words))
    return SimpleNamespace(lines=lines, text='\n'.join(l.text for l in lines), text_angle=None)


async def recognize_pil(img, lang='en'):
    img = img.convert('RGBA')
    return read(img.tobytes(), img.width, img.height, lang)
