"""Train the locator: a small network that finds where a blurry piece of a photo belongs on the page.

  python train.py --steps 3000        train and write locator.onnx (runs on a laptop or as a SageMaker job)

It learns one 64-number description per 32 x 32 px page cell, so that the same place gets the same
description in the clean page and in a bad photo. Pages are generated, so labels are free and exact.
"""
import argparse, os, random, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import ImageFont

import leaktrace as L


def random_page(rng):
    """Nonsense words, so the network learns shapes of text rather than one exam's sentences."""
    font, words, x, y = ImageFont.load_default(38), [], L.MARGIN, L.MARGIN
    while y < L.H - 2 * L.MARGIN:
        text = "".join(rng.choices("etaoinshrdlucmfwypvbgkETAOINS0123456789().,", k=rng.randint(1, 11)))
        width = font.getlength(text)
        if x + width > L.W - L.MARGIN or rng.random() < 0.03:
            x, y = L.MARGIN, y + rng.choice([58, 58, 84, 142])
        words.append((text, round(x), y, round(width), 46))
        x += width + 14
    return words


def example(seed):
    """(page, photo, page x y of cells, photo x y of the same cells), all at the network's scale."""
    cv2.setNumThreads(1)
    rng, py = np.random.default_rng(seed), random.Random(seed)
    words = L.layout(seed) if py.random() < 0.5 else random_page(py)
    gx, gy = np.meshgrid(np.arange(16, L.W, 32), np.arange(16, L.H, 32))
    cells = np.stack([gx.ravel(), gy.ravel()], 1).astype(np.float64)
    keep = 1.0 if py.random() < 0.3 else py.uniform(0.1, 0.6)
    marked = L.render(words, py.randrange(L.CENTRES), py.choice([1, 2]))
    photo, at = L.fake_photo(marked, rng, py.uniform(0.5, 4), py.uniform(0.02, 0.15), py.uniform(0, 18),
                             py.randint(600, 1800), py.randint(28, 85), keep, points=cells)
    z = L.SCALE * L.W * 1.24 / photo.shape[1] * py.uniform(0.75, 1.3)     # the true zoom is never known
    photo = cv2.resize(photo, None, fx=z, fy=z, interpolation=cv2.INTER_AREA if z < 1 else cv2.INTER_LINEAR)
    page = cv2.resize(L.render(words), None, fx=L.SCALE, fy=L.SCALE, interpolation=cv2.INTER_AREA)
    ink = cv2.blur((page < 200).astype(np.float32), (24, 24))[(cells[:, 1] * L.SCALE).astype(int), (cells[:, 0] * L.SCALE).astype(int)] > 0.03
    at = at * z
    ok = ink & (at > 8).all(1) & (at < np.array(photo.shape[::-1]) - 8).all(1)
    return page, photo[:1100], cells[ok] * L.SCALE, at[ok]


def network():
    def block(a, b, stride=1, wide=1):
        return nn.Sequential(nn.Conv2d(a, b, 3, stride, wide, wide, bias=False), nn.BatchNorm2d(b), nn.ReLU())
    return nn.Sequential(block(1, 16, 2), block(16, 32), block(32, 48, 2), block(48, 64), block(64, 96, 2), block(96, 96, wide=2),
                         block(96, 96, wide=4), block(96, 96, wide=2), block(96, 96), nn.Conv2d(96, 64, 1))


def loss_of(net, item, device, rng, picks=384):
    page, photo, a, b = item
    if len(a) < 20:
        return None
    if rng.random() < 0.5:
        photo = 255 - (255 - photo) * rng.uniform(0.5, 1)            # weaker ink or light
    take = rng.choice(len(a), min(picks, len(a)), replace=False)
    A = F.normalize(net(torch.from_numpy(L.even(page))[None, None].to(device))[0], dim=0)
    B = F.normalize(net(torch.from_numpy(L.even(photo.astype(np.float32)))[None, None].to(device))[0], dim=0)
    size = torch.tensor([photo.shape[1], photo.shape[0]], dtype=torch.float32)
    where = (torch.from_numpy(b[take]).float() / size * 2 - 1).to(device)
    asked = F.normalize(F.grid_sample(B[None], where[None, None], align_corners=False)[0, :, 0].T, dim=1)
    col, row = (a[take] / 8).astype(int).T
    want = torch.from_numpy(np.minimum(row, A.shape[1] - 1) * A.shape[2] + np.minimum(col, A.shape[2] - 1)).to(device)
    score = asked @ A.flatten(1) / 0.05
    return F.cross_entropy(score, want), (score.argmax(1) == want).float().mean().item()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--steps", type=int, default=3000)
    ap.add_argument("--pages", type=int, default=1200)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--out", default=os.environ.get("SM_MODEL_DIR", "."))
    args = ap.parse_args()
    device = "cuda" if torch.cuda.is_available() else "cpu"
    torch.manual_seed(0)
    start = time.time()
    with ProcessPoolExecutor() as pool:                              # seeds from 10,000 up; tests use other pages
        data = list(pool.map(example, range(10_000, 10_000 + args.pages), chunksize=8))
    print(f"{len(data)} pages in {time.time() - start:.0f} s, training on {device}", flush=True)
    net, rng = network().to(device), np.random.default_rng(0)
    opt = torch.optim.AdamW(net.parameters(), 2e-3, weight_decay=1e-4)
    plan = torch.optim.lr_scheduler.OneCycleLR(opt, 3e-3, args.steps, pct_start=0.1)
    seen = []
    for step in range(1, args.steps + 1):
        opt.zero_grad()
        for i in rng.integers(len(data), size=args.batch):
            r = loss_of(net, data[i], device, rng)
            if r:
                (r[0] / args.batch).backward()
                seen.append((r[0].item(), r[1]))
        nn.utils.clip_grad_norm_(net.parameters(), 1.0)
        opt.step()
        plan.step()
        if step % 50 == 0 or step == args.steps:
            print(f"step {step} loss {np.mean([s[0] for s in seen]):.3f}; right_cell {np.mean([s[1] for s in seen]):.3f}; {time.time() - start:.0f} s", flush=True)
            seen = []
        if step % 500 == 0 or step == args.steps:
            Path(args.out).mkdir(parents=True, exist_ok=True)
            net.eval().cpu()
            torch.onnx.export(net, torch.zeros(1, 1, 880, 624), str(Path(args.out) / "locator.onnx"), input_names=["image"], output_names=["cells"],
                              dynamic_axes={"image": {2: "h", 3: "w"}, "cells": {2: "h", 3: "w"}}, dynamo=False)
            net.to(device).train()


if __name__ == "__main__":
    main()
