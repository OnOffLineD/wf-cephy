"""One screenshot runs YOLO once, even though the header lookup and the slot OCR both use the layout."""
from PIL import Image

from scripts.screen_mod_analyzer import ScreenModAnalyzer


class CountingDetector:
    def __init__(self):
        self.calls = 0

    def is_available(self):
        return True

    def detect_layout(self, img, conf_threshold=0.4):
        self.calls += 1
        return {'total_detected': 0, 'main_slots': {}, 'special_slots': {}}


def test_layout_is_detected_once_per_image():
    analyzer = ScreenModAnalyzer.__new__(ScreenModAnalyzer)
    analyzer.yolo_detector = CountingDetector()
    first = Image.new('RGB', (64, 36))
    assert analyzer._yolo_layout(first) is analyzer._yolo_layout(first)
    assert analyzer.yolo_detector.calls == 1
    analyzer._yolo_layout(Image.new('RGB', (64, 36)))
    assert analyzer.yolo_detector.calls == 2


def test_diagnosis_runs_yolo_once(monkeypatch):
    analyzer = ScreenModAnalyzer()
    detector = CountingDetector()
    analyzer.yolo_detector = detector
    monkeypatch.setattr(analyzer, 'ocr_image', lambda image: '')
    analyzer.diagnose_screenshot(Image.new('RGB', (1280, 720)))
    assert detector.calls == 1
