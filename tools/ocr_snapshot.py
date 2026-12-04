"""Save what screenshot diagnosis produces for each sample image, and compare two saves.

Use it around a change that must not alter results (performance work, refactoring):

    python tools/ocr_snapshot.py save before.json        # on the old code
    python tools/ocr_snapshot.py save after.json         # on the new code
    python tools/ocr_snapshot.py diff before.json after.json

`save` runs diagnose_screenshot on every image in ocrTestImg/ and records the weapon, detected mods,
panel stats, metrics, messages and each slot's OCR text, plus time and OCR call count per image
(those two are reported by `diff` but never count as a difference).

On Windows it uses the real winocr. With --fake-ocr (any OS) it uses tools/fake_winocr.py, which
reads nothing but returns the same text for the same pixels, so a diff still catches any change in
what the pipeline sends to OCR or does with the text. FAKE_OCR_SALT=<anything> picks another set of
fake readings, and --no-yolo takes the grid-crop path, so several saves cover more of the code.

Runs use a temporary user data folder, so saved builds and `/데이터 갱신` downloads never affect the
result; both saves read the bundled data in data/.
"""
import argparse
import glob
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGE_DIR = os.path.join(ROOT, 'ocrTestImg')
RESULT_KEYS = (
    'success', 'weapon', 'detected_mods', 'stats', 'equipped_slot_count', 'recognized_mod_count',
    'message', 'review_message', 'calculation_breakdown', 'metrics', 'raw_ocr', 'needs_clarification',
    'needs_bonus_element', 'is_riven_compare', 'is_riven_report',
)
META_KEYS = ('seconds', 'ocr_calls')


def _plain(value):
    """JSON-safe copy; anything that is not plain data becomes its type name so runs stay comparable."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return f'<{type(value).__name__}>'


def _install_ocr(fake: bool):
    if fake:
        from tools import fake_winocr
        sys.modules['winocr'] = fake_winocr
    try:
        import onnxruntime  # noqa: F401  (must load before winocr on Windows)
    except ImportError:
        pass
    import winocr
    counter = {'calls': 0}
    original = winocr.recognize_pil

    def counted(img, lang='en'):
        counter['calls'] += 1
        return original(img, lang)

    winocr.recognize_pil = counted
    return counter


def save(out_path: str, fake: bool, image_dir: str, no_yolo: bool = False) -> None:
    os.environ['WF_USER_DATA_DIR'] = tempfile.mkdtemp(prefix='wf_snapshot_')
    sys.path.insert(0, ROOT)
    counter = _install_ocr(fake)
    from scripts.screen_mod_analyzer import ScreenModAnalyzer

    analyzer = ScreenModAnalyzer()
    if no_yolo:
        analyzer.yolo_detector = None
    recorded = {}
    original_slots = analyzer.crop_and_ocr_mod_slots

    def record_slots(img, category=None):
        res = original_slots(img, category=category)
        recorded['slots'] = res.get('slot_results', [])
        return res

    analyzer.crop_and_ocr_mod_slots = record_slots
    images = sorted(p for ext in ('*.jpg', '*.jpeg', '*.png') for p in glob.glob(os.path.join(image_dir, ext)))
    samples = {}
    for path in images:
        recorded.clear()
        analyzer.clear_pending_riven()
        analyzer.clear_pending_diagnosis()
        calls_before = counter['calls']
        started = time.perf_counter()
        try:
            res = analyzer.diagnose_screenshot(path)
        except Exception as e:  # a crash is a result too
            res = {'crash': f'{type(e).__name__}: {e}'}
        entry = {k: _plain(res.get(k)) for k in RESULT_KEYS + ('crash',) if k in res}
        entry['slot_results'] = _plain(recorded.get('slots'))
        entry['seconds'] = round(time.perf_counter() - started, 3)
        entry['ocr_calls'] = counter['calls'] - calls_before
        samples[os.path.basename(path)] = entry
        print(f"{os.path.basename(path)[:40]:40s} {entry['seconds']:6.2f}s  ocr calls {entry['ocr_calls']:4d}  weapon={res.get('weapon')}")
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump({'fake_ocr': fake, 'no_yolo': no_yolo, 'samples': samples}, f, ensure_ascii=False, indent=1, sort_keys=True)
    total = sum(s['seconds'] for s in samples.values())
    print(f'\n{len(samples)} images, {total:.1f}s total, {total / max(len(samples), 1):.2f}s per image -> {out_path}')


def _short(value) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= 300 else text[:300] + '...'


def diff(before_path: str, after_path: str) -> int:
    with open(before_path, encoding='utf-8') as f:
        before = json.load(f)
    with open(after_path, encoding='utf-8') as f:
        after = json.load(f)
    if before.get('fake_ocr') != after.get('fake_ocr'):
        print('warning: one save used --fake-ocr and the other did not; they are not comparable')
    a, b = before['samples'], after['samples']
    changed = 0
    for name in sorted(set(a) | set(b)):
        if name not in a or name not in b:
            print(f'{name}: only in {"after" if name in b else "before"}')
            changed += 1
            continue
        keys = sorted((set(a[name]) | set(b[name])) - set(META_KEYS))
        diffs = [k for k in keys if a[name].get(k) != b[name].get(k)]
        if diffs:
            changed += 1
            print(f'\n{name}: {len(diffs)} field(s) differ')
            for k in diffs:
                print(f'  {k}\n    before: {_short(a[name].get(k))}\n    after:  {_short(b[name].get(k))}')
    common = [n for n in a if n in b]
    if common:
        tb = sum(a[n]['seconds'] for n in common) / len(common)
        ta = sum(b[n]['seconds'] for n in common) / len(common)
        cb = sum(a[n]['ocr_calls'] for n in common) / len(common)
        ca = sum(b[n]['ocr_calls'] for n in common) / len(common)
        print(f'\nper image: {tb:.2f}s -> {ta:.2f}s, OCR calls {cb:.0f} -> {ca:.0f}')
    print('identical results' if not changed else f'{changed} image(s) differ')
    return 1 if changed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_save = sub.add_parser('save', help='diagnose every sample image and write the results')
    p_save.add_argument('out')
    p_save.add_argument('--fake-ocr', action='store_true', help='use tools/fake_winocr.py instead of winocr')
    p_save.add_argument('--images', default=IMAGE_DIR, help='folder of screenshots (default: ocrTestImg)')
    p_save.add_argument('--no-yolo', action='store_true', help='skip the YOLO slot detector (grid crop path)')
    p_diff = sub.add_parser('diff', help='compare two saves')
    p_diff.add_argument('before')
    p_diff.add_argument('after')
    args = parser.parse_args()
    if args.cmd == 'save':
        save(args.out, args.fake_ocr, args.images, args.no_yolo)
        return 0
    return diff(args.before, args.after)


if __name__ == '__main__':
    sys.exit(main())
