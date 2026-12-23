"""LeakTrace, step 1: can a leaked photo be traced back to its centre?

Every centre gets the same page, but each word is nudged left or right by a
hair. The pattern of nudges is that centre's secret code. To trace a photo we
line it up with the unmarked original, measure every word's nudge, and compare
the pattern with every centre's code.

  python leaktrace.py make              print-ready test copies in out/
  python leaktrace.py simulate          accuracy on fake phone photos
  python leaktrace.py trace photo.jpg   which centre did this photo come from?
"""
import argparse, hashlib, hmac, json, os, random
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H, MARGIN = 2480, 3508, 220          # A4 at 300 dpi
OUT = Path(__file__).parent / "out"
CENTRES = 4750                          # NEET-UG 2024 had 4,750 centres
SHIFT = 2                               # nudge in pixels: 2 px = 0.17 mm on paper
MIN_SCORE = 5.5                         # below this we say "not sure" (see trace)
SCALE = 0.25                            # page size the locator network works at
LOCATOR = Path(__file__).parent / "locator.onnx"
SECRET = os.environ.get("LEAKTRACE_SECRET", "demo-secret").encode()

TOPICS = ("the boiling point of water at sea level|the speed of a train that covers 240 km in 3 hours|"
          "the area of a circle with a radius of 7 cm|the number of bones in an adult human body|"
          "the gas that plants take in during photosynthesis|the current through a 6 ohm resistor at 12 volts|"
          "the chemical formula of common table salt|the force needed to move a 5 kg box at 2 metres per second squared|"
          "the layer of the atmosphere closest to the ground|the sum of the first twenty natural numbers").split("|")


def layout(seed=None):
    """Dummy question paper as a list of (text, x, y, width, height). A seed gives a different paper."""
    topics = TOPICS if seed is None else random.Random(seed).sample(TOPICS, len(TOPICS))
    font, words = ImageFont.load_default(38), []
    space, y, q = font.getlength(" ") + 4, MARGIN, 1
    while y < H - 2 * MARGIN:
        text = (f"{q}. Choose the correct answer for {topics[(q * 7) % 10]} and give one short reason. "
                f"(a) {q * 3 + 1} (b) {q * 5 + 2} (c) {q * 2 + 9} (d) none of the above")
        x = MARGIN
        for w in text.split():
            width = font.getlength(w)
            if x + width > W - MARGIN:
                x, y = MARGIN, y + 58
            words.append((w, round(x), y, round(width), 46))
            x += width + space
        y, q = y + 84, q + 1
    return words


def code(centre, n):
    """The centre's secret +1/-1 pattern. Needs SECRET, so nobody can forge one."""
    raw = b"".join(hmac.new(SECRET, f"{centre}:{i}".encode(), hashlib.sha256).digest() for i in range(n // 256 + 1))
    return np.unpackbits(np.frombuffer(raw, np.uint8))[:n].astype(np.float32) * 2 - 1


def render(words, centre=None, shift=SHIFT, label=""):
    page = Image.new("L", (W, H), 255)
    draw, font = ImageDraw.Draw(page), ImageFont.load_default(38)
    nudge = np.zeros(len(words)) if centre is None else code(centre, len(words)) * shift
    for (text, x, y, _, _), dx in zip(words, nudge):
        draw.text((x + int(dx), y), text, fill=0, font=font)
    draw.text((MARGIN, H - 130), label, fill=120, font=font)
    return np.array(page)


def even(img):
    """Remove uneven light so that a dim photo and a clean page look alike to the network."""
    img = img.astype(np.float32)
    mean = cv2.blur(img, (49, 49))
    return (img - mean) / (np.sqrt(np.maximum(cv2.blur(img * img, (49, 49)) - mean * mean, 0)) + 8)


def line_up(photo, original):
    """Yield the photo flattened onto the original page, one try at a time."""
    sift = cv2.SIFT_create(12000)
    k2, d2 = sift.detectAndCompute(cv2.resize(original, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA), None)
    for side in (1850, 3000):                     # small text needs the larger size
        z = side / max(photo.shape)
        q = cv2.resize(photo, None, fx=z, fy=z, interpolation=cv2.INTER_AREA if z < 1 else cv2.INTER_CUBIC)
        k1, d1 = sift.detectAndCompute(cv2.createCLAHE(3, (16, 16)).apply(q), None)
        if d1 is None or len(k1) < 20:
            continue
        pairs = cv2.FlannBasedMatcher(dict(algorithm=1, trees=5), dict(checks=80)).knnMatch(d1, d2, k=2)
        for ratio in (0.75, 0.9):                 # exam lines look alike, so also try a looser match
            good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < ratio * p[1].distance]
            if len(good) < 12:
                continue
            src = np.float32([k1[m.queryIdx].pt for m in good]) / z
            dst = np.float32([k2[m.trainIdx].pt for m in good]) * 2
            M, _ = cv2.findHomography(src, dst, cv2.RANSAC, 8.0, maxIters=20000)
            if M is not None:
                yield flatten(photo, M)
    if LOCATOR.exists():                          # slower, for pieces too poor for the steps above
        yield from locate(photo, original)


def flatten(photo, M):
    return (cv2.warpPerspective(photo, M, (W, H), flags=cv2.INTER_CUBIC, borderValue=0),
            cv2.warpPerspective(np.full_like(photo, 255), M, (W, H)) > 250)


_net = None


def describe(img):
    """The locator's description of every 8 x 8 cell of an image, as (cells, 64), and each cell's x y."""
    global _net
    if _net is None:
        _net = cv2.dnn.readNetFromONNX(str(LOCATOR))
    img = img[:img.shape[0] // 8 * 8, :img.shape[1] // 8 * 8]
    _net.setInput(even(img)[None, None])
    out = _net.forward()[0]
    ink = cv2.resize(cv2.blur(np.abs(cv2.Laplacian(img.astype(np.float32), cv2.CV_32F, ksize=3)), (25, 25)), out.shape[:0:-1], interpolation=cv2.INTER_AREA)
    ys, xs = np.nonzero(ink > 0.25 * np.percentile(ink, 90))      # skip blank paper
    f = out[:, ys, xs].T
    return f / (np.linalg.norm(f, axis=1, keepdims=True) + 1e-9), np.stack([xs, ys], 1) * 8.0 + 4


def locate(photo, original):
    """Yield the photo flattened using the trained locator, best guess first."""
    page, at = describe(cv2.resize(original, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA))
    found = []
    for zoom in (1.0, 1.3, 0.77, 1.7):            # how much of the photo's width the page fills is unknown
        z = zoom * SCALE * W * 1.24 / photo.shape[1]
        small = cv2.resize(photo, None, fx=z, fy=z, interpolation=cv2.INTER_AREA if z < 1 else cv2.INTER_LINEAR)
        if min(small.shape) < 64 or max(small.shape) > 2400:
            continue
        piece, here = describe(small)
        score = piece @ page.T
        best = score.argmax(1)
        mutual = score.argmax(0)[best] == np.arange(len(best))
        if mutual.sum() < 12:
            continue
        M, ok = cv2.findHomography(here[mutual] / z, at[best[mutual]] / SCALE, cv2.USAC_MAGSAC, 40.0, maxIters=20000, confidence=0.9999)
        if M is not None and ok.sum() >= 12:
            found.append((int(ok.sum()), M))
    for _, M in sorted(found, key=lambda f: -f[0])[:2]:
        yield flatten(photo, tighten(photo, original, M))


def tighten(photo, original, M):
    """The locator is right to about 20 px. Matching blocks of text brings that down to 1 or 2 px."""
    soft = cv2.GaussianBlur(original, (0, 0), 3.0)
    for reach, half in ((48, 90), (20, 70)):
        flat, seen = flatten(photo, M)
        src, dst = [], []
        for y in range(half + reach, H - half - reach, 90):
            for x in range(half * 2 + reach, W - half * 2 - reach, 150):
                block = soft[y - half:y + half, x - half * 2:x + half * 2]
                area = np.s_[y - half - reach:y + half + reach, x - half * 2 - reach:x + half * 2 + reach]
                if block.std() < 12 or not seen[area].all():
                    continue
                r = cv2.matchTemplate(flat[area], block, cv2.TM_CCOEFF_NORMED)
                _, best, _, (px, py) = cv2.minMaxLoc(r)
                if best > 0.35:
                    src.append((x + px - reach, y + py - reach))
                    dst.append((x, y))
        if len(src) < 8:
            return M
        fix, _ = cv2.findHomography(np.float32(src), np.float32(dst), cv2.RANSAC, 5.0, maxIters=5000)
        if fix is None:
            return M
        M = fix @ M
    return M


def measure(flat, seen, original, words, reach=9):
    """How far each visible word sits from its original place, in pixels."""
    soft = cv2.GaussianBlur(original, (0, 0), 2.0)
    pos, dx, idx = [], [], []
    for i, (_, x, y, w, h) in enumerate(words):
        x0, x1, y0, y1 = x - 5, x + w + 5, y - 2, y + h + 4
        if w < 30 or not seen[y0 - reach:y1 + reach, x0 - reach:x1 + reach].all():
            continue
        r = cv2.matchTemplate(flat[y0 - reach:y1 + reach, x0 - reach:x1 + reach], soft[y0:y1, x0:x1], cv2.TM_CCOEFF_NORMED)
        _, best, _, (px, py) = cv2.minMaxLoc(r)
        if best < 0.5 or px in (0, r.shape[1] - 1):
            continue
        a, b, c = r[py, px - 1:px + 2]
        dx.append(px - reach + 0.5 * (a - c) / (a - 2 * b + c - 1e-9))
        pos.append((x + w / 2, 3 * y))              # words on the same line count as closer
        idx.append(i)
    if len(dx) < 40:
        return None, None
    # A curled page shifts whole neighbourhoods; subtracting the local average leaves only the nudges.
    pos, dx = np.array(pos), np.array(dx)
    near = np.argsort(((pos[:, None] - pos[None]) ** 2).sum(-1), axis=1)[:, 1:31]
    return np.clip(dx - dx[near].mean(1), -4, 4), np.array(idx)


def trace(photo, original, words, codes):
    """(centre or None, score, words used).

    For a wrong centre the score behaves like a standard normal value. With 4,750
    centres and up to 6 tries, a score above 5.5 by luck is about 1 in 1,800 photos.
    """
    top = (None, 0.0, 0)
    for flat, seen in line_up(photo, original):
        d, idx = measure(flat, seen, original, words)
        if d is None:
            continue
        scores = codes[:, idx] @ d / np.sqrt((d ** 2).sum())
        best = int(scores.argmax())
        if scores[best] >= MIN_SCORE:
            return best, float(scores[best]), len(idx)
        if scores[best] > top[1]:
            top = (None, float(scores[best]), len(idx))
    return top


CONDITIONS = {   # blur, tilt, curl (px), long side after sending, jpeg quality, share of page kept
    "clean scan":         (0.0, 0.00, 0, 3508, 95, 1.0),
    "good phone photo":   (1.0, 0.03, 6, 3000, 85, 1.0),
    "WhatsApp":           (1.0, 0.04, 8, 1600, 60, 1.0),
    "WhatsApp, twice":    (1.4, 0.05, 10, 1280, 45, 1.0),
    "WhatsApp, half page": (1.0, 0.04, 8, 1600, 60, 0.5),
    "tilted and blurry":  (2.5, 0.10, 14, 1600, 60, 1.0),
    "very poor":          (3.0, 0.10, 14, 900, 35, 1.0),
}


def fake_photo(page, rng, blur, tilt, curl, side, quality, keep, points=None):
    """A phone photo of the page. With points (page x, y), also return where they land in the photo."""
    img, at = page.astype(np.uint8), None if points is None else np.array(points, np.float64)
    if curl:
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        ph = rng.uniform(0, 6.28, 2)
        img = cv2.remap(img, xx + curl * np.sin(yy / H * 5 + ph[0]).astype(np.float32),
                        yy + curl * np.sin(xx / W * 4 + ph[1]).astype(np.float32), cv2.INTER_LINEAR, borderValue=255)
        if at is not None:
            at = at - curl * np.stack([np.sin(at[:, 1] / H * 5 + ph[0]), np.sin(at[:, 0] / W * 4 + ph[1])], 1)
    if keep < 1:                                     # crop first: the phone was held closer
        top = int(rng.uniform(0, 1 - keep) * (H - 2 * MARGIN))
        img = img[top:top + int(H * keep)]
        if at is not None:
            at = at - [0, top]
    h, w = img.shape
    if tilt:
        pad = int(0.12 * w)
        a = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        b = a + pad + rng.uniform(-tilt, tilt, (4, 2)).astype(np.float32) * w
        M = cv2.getPerspectiveTransform(a, b)
        img = cv2.warpPerspective(img, M, (w + 2 * pad, h + 2 * pad), borderValue=90)
        if at is not None:
            at = cv2.perspectiveTransform(at[None], M)[0]
        h, w = img.shape
        light = np.linspace(rng.uniform(.6, .9), 1, w, dtype=np.float32)[None]
        img = (img * light).astype(np.uint8)
    if blur:
        img = cv2.GaussianBlur(img, (0, 0), blur * 1.5)
        img = np.clip(img + rng.normal(0, 5, img.shape), 0, 255).astype(np.uint8)
    f = min(1, side / max(h, w))
    img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    img = cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])[1], 0)
    return img if at is None else (img, at * f)


def simulate(trials, shifts):
    words = layout()
    original, codes = render(words), np.stack([code(c, len(words)) for c in range(CENTRES)])
    print(f"{len(words)} words on the page, {CENTRES} possible centres, {trials} photos per row\n")
    rows = []
    for shift in shifts:
        print(f"nudge {shift} px = {shift * 25.4 / 300:.2f} mm\n{'photo':<22}{'right':>7}{'not sure':>10}{'WRONG':>7}{'score':>8}")
        for name, cond in CONDITIONS.items():
            rng, right, unsure, wrong, sc = np.random.default_rng(7), 0, 0, 0, []
            for _ in range(trials):
                c = int(rng.integers(CENTRES))
                got, score, _ = trace(fake_photo(render(words, c, shift), rng, *cond), original, words, codes)
                right, unsure, wrong = right + (got == c), unsure + (got is None), wrong + (got not in (None, c))
                sc.append(score)
            rows.append(dict(nudge_px=shift, photo=name, trials=trials, right=right, not_sure=unsure, wrong=wrong, median_score=round(float(np.median(sc)), 1)))
            print(f"{name:<22}{right:>7}{unsure:>10}{wrong:>7}{np.median(sc):>8.1f}", flush=True)
        print()
    rng = np.random.default_rng(8)
    blamed = sum(trace(fake_photo(original, rng, *CONDITIONS["WhatsApp"]), original, words, codes)[0] is not None for _ in range(trials))
    print(f"unmarked page wrongly blamed on a centre: {blamed} of {trials}")
    OUT.mkdir(exist_ok=True)
    (OUT / "simulation.json").write_text(json.dumps(dict(rows=rows, unmarked_blamed=blamed), indent=1))


def make(copies, shift):
    OUT.mkdir(exist_ok=True)
    words = layout()
    cv2.imwrite(str(OUT / "original.png"), render(words))
    (OUT / "words.json").write_text(json.dumps(words))
    centres = np.random.default_rng(20).choice(CENTRES, copies, replace=False)
    pages = [Image.fromarray(render(words, int(c), shift, f"Test copy {i:02d}")) for i, c in enumerate(centres, 1)]
    pages[0].save(OUT / "test_copies.pdf", save_all=True, append_images=pages[1:], resolution=300)
    (OUT / "answers.csv").write_text("copy,centre\n" + "".join(f"{i:02d},{c}\n" for i, c in enumerate(centres, 1)))
    print(f"{copies} copies in {OUT / 'test_copies.pdf'}; the right answers are in answers.csv")


def trace_files(paths):
    if not (OUT / "original.png").exists():
        raise SystemExit("Run 'python leaktrace.py make' first; tracing needs out/original.png.")
    original, words = cv2.imread(str(OUT / "original.png"), 0), json.loads((OUT / "words.json").read_text())
    codes = np.stack([code(c, len(words)) for c in range(CENTRES)])
    for p in [q for a in paths for q in (sorted(map(str, Path(a).iterdir())) if Path(a).is_dir() else [a])]:
        photo = cv2.imread(p, 0)
        if photo is None:
            print(f"{p}: could not open this image")
            continue
        got, score, used = trace(photo, original, words, codes)
        print(f"{p}: {'NOT SURE' if got is None else f'centre {got}'} (score {score:.1f}, {used} words read)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make"); m.add_argument("--copies", type=int, default=20); m.add_argument("--shift", type=int, default=SHIFT)
    s = sub.add_parser("simulate"); s.add_argument("--trials", type=int, default=20); s.add_argument("--shifts", type=int, nargs="+", default=[1, 2, 3])
    t = sub.add_parser("trace"); t.add_argument("photos", nargs="+")
    a = ap.parse_args()
    make(a.copies, a.shift) if a.cmd == "make" else simulate(a.trials, a.shifts) if a.cmd == "simulate" else trace_files(a.photos)
