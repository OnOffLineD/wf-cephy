"""ocr_image skips its second OCR pass only when that pass would see exactly the same pixels."""
import hashlib
import os
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

import scripts.screen_mod_analyzer as sma
from tools import fake_winocr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(ROOT, 'ocrTestImg', '1792128102.jpg')


@pytest.fixture
def calls(monkeypatch):
    seen = []

    async def recognize_pil(img, lang='en'):
        rgba = img.convert('RGBA')
        seen.append(hashlib.md5(rgba.tobytes()).hexdigest())
        return fake_winocr.read(rgba.tobytes(), rgba.width, rgba.height, lang)

    monkeypatch.setattr(sma, 'winocr', SimpleNamespace(recognize_pil=recognize_pil))
    return seen


def _analyzer():
    analyzer = sma.ScreenModAnalyzer.__new__(sma.ScreenModAnalyzer)
    analyzer.preferred_ocr = 'winocr'
    analyzer.yolo_detector = None
    return analyzer


def test_binarized_image_is_read_once(calls):
    arr = np.zeros((40, 120), dtype=np.uint8)
    arr[10:30, 20:100] = 255
    _analyzer().ocr_image(Image.fromarray(arr).convert('RGB'))
    assert len(calls) == 1


@pytest.mark.parametrize('make', [
    lambda: Image.new('RGB', (120, 40), (30, 90, 160)),  # colour: autocontrast sees a different image
    lambda: Image.fromarray(np.full((40, 120), 100, dtype=np.uint8) + np.eye(40, 120, dtype=np.uint8) * 50).convert('RGB'),  # narrow gray range
])
def test_images_autocontrast_changes_are_read_twice(calls, make):
    _analyzer().ocr_image(make())
    assert len(calls) == 2
    assert calls[0] != calls[1]


def test_slot_ocr_reads_the_same_images_and_text_with_fewer_calls(calls, monkeypatch):
    img = Image.open(SAMPLE)
    new = _analyzer().crop_and_ocr_mod_slots(img)
    new_calls = list(calls)

    calls.clear()
    monkeypatch.setattr(sma, '_same_pixels_as_gray', lambda *a: False)
    old = _analyzer().crop_and_ocr_mod_slots(img)

    assert new['slot_results'] == old['slot_results']
    assert set(new_calls) == set(calls)
    assert len(new_calls) <= 0.8 * len(calls)
