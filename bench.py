"""Does the trained locator help? The same very poor photos, traced without it and with it.

  python bench.py --photos 24
"""
import argparse, json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

import leaktrace as L

HARD = {   # blur, tilt, curl, long side, jpeg quality, share of page: worse than leaktrace.CONDITIONS
    "a third of the page": (3.2, 0.10, 14, 900, 35, 0.33),
    "a fifth, blurry": (2.8, 0.08, 12, 1000, 45, 0.20),
    "a fifth, blurrier": (3.2, 0.10, 12, 800, 40, 0.20),
    "a tenth": (2.5, 0.08, 12, 800, 45, 0.12),
    "whole page, terrible photo": (4.0, 0.14, 18, 600, 30, 1.0),
}


def run(job):
    cv2.setNumThreads(1)
    name, seed, marked = job
    rng = np.random.default_rng(seed)
    words = L.layout(seed)                                   # training used seeds from 10,000 up
    original, centre = L.render(words), int(rng.integers(L.CENTRES)) if marked else None
    codes = np.stack([L.code(c, len(words)) for c in range(L.CENTRES)])
    photo = L.fake_photo(L.render(words, centre), rng, *HARD[name])
    out = []
    model = L.LOCATOR
    for L.LOCATOR in (Path("missing"), model):
        got = L.trace(photo, original, words, codes)[0]
        out.append("not sure" if got is None else "right" if got == centre else "wrong")
    return name, marked, *out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--photos", type=int, default=24)
    ap.add_argument("--workers", type=int)
    a = ap.parse_args()
    if not L.LOCATOR.exists():
        raise SystemExit("locator.onnx is missing. Run train.py first.")
    jobs = [(n, 100 + i, True) for n in HARD for i in range(a.photos)] + [(n, 500 + i, False) for n in HARD for i in range(a.photos)]
    with ProcessPoolExecutor(a.workers) as pool:
        rows = list(pool.map(run, jobs))
    table = {}
    print(f"{'photo':<30}{'before':>8}{'after':>8}{'wrong':>8}   of {a.photos}")
    for n in HARD:
        r = [x for x in rows if x[0] == n and x[1]]
        table[n] = dict(before=sum(x[2] == "right" for x in r), after=sum(x[3] == "right" for x in r), wrong_after=sum(x[3] == "wrong" for x in r), of=len(r))
        print(f"{n:<30}{table[n]['before']:>8}{table[n]['after']:>8}{table[n]['wrong_after']:>8}")
    blamed = sum(x[3] == "wrong" for x in rows if not x[1])
    print(f"unmarked pages wrongly blamed on a centre: {blamed} of {a.photos * len(HARD)}")
    Path("bench.json").write_text(json.dumps(dict(photos=table, unmarked_blamed=blamed), indent=1))
