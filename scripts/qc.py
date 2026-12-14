"""Quality gate: look at the pixels before spending an hour picking frames.

Two modes, used at two different moments:

    # before a render — is the reference framed loosely enough, and does the
    # key colour already exist in the costume?
    python qc.py views views/

    # after a render — did the sword leave the frame, did the body zoom, did a
    # black frame sneak in, is the backdrop actually one flat colour?
    python qc.py frames frames/slash --key '#FF00FF' --action attack

Exit code 1 means "do not pick frames yet": at least one hard failure. The
hints printed next to each failure are the actual fix, not a shrug — a render
with 9/39 frames clipping the blade is re-rendered with a tighter coverage, not
salvaged by hand.

Why bother: every one of these checks corresponds to a wasted render in the
past. The expensive mistake is not a bad clip, it is picking 12 frames out of a
clip whose last third has no sword in it.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import prep_ref as pr

VIEWS = ("front", "back", "left", "right")

# a frame "touches the edge" when this many foreground pixels sit within
# EDGE_BAND px of the border — a single stray pixel is noise, a sword is not
EDGE_BAND = 2
EDGE_MIN_PX = 24


def _np():
    return pr._np()


def key_rgb(key: str) -> tuple[int, int, int]:
    k = (key or "auto").strip().lower()
    for name, rgb, hexv in (pr.KEY_GREEN, pr.KEY_MAGENTA, pr.KEY_CYAN):
        if k in (name, hexv.lower()):
            return rgb
    if k.startswith("#") and len(k) == 7:
        return tuple(int(k[i:i + 2], 16) for i in (1, 3, 5))
    return pr.KEY_GREEN[1]


def _fg(im, key: tuple[int, int, int], tol: int = 54):
    """Foreground = pixels meaningfully away from the key colour."""
    np = _np()
    a = np.asarray(im.convert("RGB")).astype(np.int16)
    return np.abs(a - np.array(key, dtype=np.int16)).sum(2) > tol * 3


# --------------------------------------------------------------------------
# frames
# --------------------------------------------------------------------------

def _longest_run(line) -> int:
    """Longest unbroken stretch of foreground along one border line.

    A count of stray pixels cries wolf — video compression leaves specks on the
    edge of a clean frame. A sword that leaves the frame leaves a *run*, tens of
    pixels long, and that is what this measures.
    """
    best = cur = 0
    for v in line:
        cur = cur + 1 if v else 0
        best = max(best, cur)
    return best


def _median(xs: list[float]) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return float(xs[len(xs) // 2])


def palette(im, mask):
    """Smoothed foreground colour distribution. Compare each view to its own reference."""
    from scipy.ndimage import gaussian_filter
    np = _np()
    pixels = np.asarray(im.convert("RGB"))[mask]
    if not len(pixels):
        return None
    bins = (pixels[::max(1, len(pixels) // 12000)] // 16).astype(np.int32)
    hist = np.bincount(bins @ np.array([256, 16, 1]), minlength=4096)
    return gaussian_filter((hist / hist.sum()).reshape(16, 16, 16), 1.0)


def rhythm_notes(rows: dict) -> list[str]:
    """Suggest likely offsets only. Never warp poses based on motion energy alone."""
    np = _np()
    notes = []
    base = None
    for view, row in rows.items():
        curve = np.asarray(row.get("motion", []))
        if len(curve) < 15 or curve.std() < 0.003:
            continue
        curve = np.convolve(curve, [0.25, 0.5, 0.25], mode="valid")
        if base is None:
            base, reference = curve, view
            continue
        if len(base) != len(curve):
            continue
        limit = len(base) // 4
        scores = {}
        for lag in range(-limit, limit + 1):
            a = base[max(0, -lag):len(base) - max(0, lag)]
            b = curve[max(0, lag):len(curve) - max(0, -lag)]
            if a.std() and b.std():
                scores[lag] = float(np.corrcoef(a, b)[0, 1])
        if 0 in scores:
            lag = max(scores, key=scores.get)
            if abs(lag) >= 3 and scores[lag] > 0.75 and scores[lag] > scores[0] + 0.25:
                notes.append(f"{view}: motion energy offset {lag:+d} frames vs {reference}; "
                             "check corresponding poses before picking")
    return notes


def check_view(frame_dir: str, key: tuple[int, int, int], ref=None, loop=False) -> dict:
    from PIL import Image

    np = _np()
    files = sorted(glob.glob(os.path.join(frame_dir, "*.png")))
    if not files:
        return {"dir": frame_dir, "frames": 0, "error": "no frames",
                "hard": ["no frames"], "warn": []}

    edge_hits: list[tuple[str, int]] = []
    heights: list[int] = []
    widths: list[int] = []
    corner_purity: list[float] = []
    empty: list[str] = []
    dark: list[str] = []

    target = None
    if ref:
        with Image.open(ref) as original:
            target = palette(original, pr.fg_mask(original))
    drift, motion = {}, []
    first = prev = None
    sizes = set()
    for p in files:
        with Image.open(p) as source:
            im = source.convert("RGB")
        sizes.add(im.size)
        m = _fg(im, key)
        ys, xs = np.nonzero(m)
        name = os.path.basename(p)
        # Low resolution keeps the motion signal less sensitive to compression noise.
        tiny = np.asarray(im.resize((96, 96), Image.BOX), dtype=np.float32)
        if first is None:
            first = tiny
        else:
            motion.append(round(float(np.abs(tiny - prev).mean() / 255), 5))
        prev = tiny
        if len(ys) < 40:
            empty.append(name)
            continue
        if target is not None:
            drift[name] = round(float(np.abs(palette(im, m) - target).sum() / 2), 3)
        heights.append(int(ys.max() - ys.min() + 1))
        widths.append(int(xs.max() - xs.min() + 1))

        H, W = m.shape
        run = max(_longest_run(m[0]), _longest_run(m[-1]),
                  _longest_run(m[:, 0]), _longest_run(m[:, -1]))
        if run >= max(8, int(0.015 * min(H, W))):
            edge_hits.append((name, int(run)))

        if float(np.asarray(im.convert("RGB")).mean()) < 24:
            dark.append(name)

        # backdrop as seen from the corners — a ground plane or a re-keyed
        # mismatch shows up there first, and the figure rarely reaches all four
        b = max(8, int(0.12 * min(H, W)))
        boxes = [(slice(0, b), slice(0, b)), (slice(0, b), slice(W - b, W)),
                 (slice(H - b, H), slice(0, b)), (slice(H - b, H), slice(W - b, W))]
        corner_purity.append(_median([1.0 - float(m[s].mean()) for s in boxes]))

    med_h = int(_median(heights))
    spread = (max(heights) - min(heights)) / med_h if med_h else 0.0
    purity = _median(corner_purity)
    ratio = len(edge_hits) / max(1, len(files))

    hard: list[str] = []
    warn: list[str] = []
    if len(sizes) > 1:
        hard.append("frame dimensions change within the clip")
    if drift:
        suspect = [n for n, value in drift.items() if value > 0.40]
        if suspect:
            warn.append(f"palette differs from this view's reference in {len(suspect)} frames "
                        f"(worst: {max(drift, key=drift.get)}); check costume and FX")
    seam = round(float(np.abs(first - prev).mean() / 255), 5) if loop else None
    if loop and seam > max(0.012, 3 * _median(motion)):
        warn.append(f"loop seam change {seam:.3f} exceeds normal frame-to-frame change")
    if len(edge_hits) >= max(2, int(0.10 * len(files))):
        hard.append(f"{len(edge_hits)}/{len(files)} frames clipped at the border "
                    f"(longest run {max(r for _, r in edge_hits)} px)")
    elif edge_hits:
        warn.append(f"{len(edge_hits)}/{len(files)} frames touch the border "
                    f"(a blade tip is cut — usually fine, but check)")
    if empty:
        hard.append(f"{len(empty)} empty frames ({', '.join(empty[:4])})")
    if dark:
        hard.append(f"{len(dark)} black frames ({', '.join(dark[:4])}) — the "
                    f"reference had alpha and was echoed on black")
    # bbox height is *not* a zoom measurement: a sword raised overhead or a
    # blade swept low changes it by 30% with a perfectly locked camera. Report
    # it as a number and let the clip answer the question.
    if spread > 0.30:
        warn.append(f"body height swings {spread * 100:.0f}% — weapons overhead "
                    f"can do that on their own; if the torso visibly zooms in the "
                    f"clip, shorten the clip and re-render")
    if purity < 0.50:
        hard.append(f"backdrop is not one flat colour (corner purity "
                    f"{purity * 100:.0f}%) — wrong key colour, or a ground plane")
    elif purity < 0.75:
        warn.append(f"backdrop mostly flat (corner purity {purity * 100:.0f}%) — "
                    f"expect some fringe when keying")

    return {
        "dir": frame_dir, "frames": len(files),
        "palette_tv": drift, "motion": motion, "loop_change": seam,
        "edge": [n for n, _ in edge_hits], "edge_ratio": ratio,
        "height_min": min(heights) if heights else 0,
        "height_max": max(heights) if heights else 0,
        "height_median": med_h, "height_spread": spread,
        "width_median": int(_median(widths)),
        "empty": empty, "dark": dark, "key_purity": purity,
        "hard": hard, "warn": warn,
    }


def report_frames(frames_dir: str, key: tuple[int, int, int],
                  views: list[str], expected=None, refs=None, loop=False) -> tuple[dict, list[str], list[str]]:
    dirs = []
    for v in views:
        d = os.path.join(frames_dir, v)
        if os.path.isdir(d) and glob.glob(os.path.join(d, "*.png")):
            dirs.append((v, d))
    if not dirs and glob.glob(os.path.join(frames_dir, "*.png")):
        dirs = [(os.path.basename(os.path.abspath(frames_dir)), frames_dir)]
    if not dirs:
        raise SystemExit(f"no frames under {frames_dir}")

    results, hard, warn = {}, [], []
    if expected is not None:
        for v in sorted(set(views) - {v for v, _ in dirs}):
            hard.append(f"{v}: missing render")
    for v, d in dirs:
        r = check_view(d, key, (refs or {}).get(v), loop)
        if expected is not None and r["frames"] != expected:
            hard.append(f"{v}: expected {expected} frames, found {r['frames']}")
        results[v] = r
        print(f"\n{v}")
        if r.get("error"):
            print(f"  {r['error']}")
            hard.append(f"{v}: {r['error']}")
            continue
        print(f"  frames        {r['frames']}")
        print(f"  body height   {r['height_min']}–{r['height_max']} px "
              f"(median {r['height_median']}, swing {r['height_spread'] * 100:.0f}%)")
        print(f"  backdrop      {r['key_purity'] * 100:.0f}% flat at the corners")
        print(f"  border        {'clean' if not r['edge'] else str(len(r['edge'])) + ' frames touch it'}")
        for msg in r["hard"]:
            print(f"  FAIL          {msg}")
            hard.append(f"{v}: {msg}")
        for msg in r["warn"]:
            print(f"  note          {msg}")
            warn.append(f"{v}: {msg}")
    warn.extend(rhythm_notes(results))
    return results, hard, warn


# --------------------------------------------------------------------------
# views
# --------------------------------------------------------------------------

def report_views(views_dir: str, key: tuple[int, int, int]) -> tuple[dict, list[str]]:
    paths = {v: os.path.join(views_dir, f"{v}.png") for v in VIEWS}
    paths = {v: p for v, p in paths.items() if os.path.exists(p)}
    if not paths:
        raise SystemExit(f"no front/back/left/right png in {views_dir}")
    out, hard = {}, []
    for v, p in paths.items():
        a = pr.analyse(p)
        out[v] = a
        if a["empty"]:
            print(f"{v:6s} EMPTY")
            hard.append(f"{v}: empty reference")
            continue
        clash = pr.clash_fraction(p, key)
        print(f"{v:6s} {a['w']}x{a['h']} in {a['size'][0]}x{a['size'][1]}  "
              f"coverage {a['coverage']}%  margins {a['margin_pct']}  "
              f"key clash {clash * 100:.2f}%")
        if a.get("tight"):
            hard.append(f"{v}: reference fills its own canvas "
                        f"(coverage {a['coverage']}%, margins {a['margin_pct']})")
        if clash > 0.005:
            hard.append(f"{v}: {clash * 100:.1f}% of the character matches the key")
    return out, hard


# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="pixel quality gate")
    ap.add_argument("mode", choices=["views", "frames"])
    ap.add_argument("dir")
    ap.add_argument("--key", default="auto", help="auto | green | magenta | #RRGGBB")
    ap.add_argument("--views", help="comma list (frames mode)")
    ap.add_argument("--action", default="", help="only used in the printed hints")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    manifest = {}
    path = os.path.join(a.dir, "manifest.json")
    if a.mode == "frames" and os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            manifest = json.load(f)
    if a.key == "auto" and manifest.get("key"):
        a.key = manifest["key"]
    key = key_rgb(a.key)
    if a.key == "auto":
        found = [os.path.join(a.dir, f"{v}.png") for v in VIEWS]
        found = [p for p in found if os.path.exists(p)]
        if found:
            key = pr.choose_key(found)["chosen"]["rgb"]

    stage_word = "rendering" if a.mode == "views" else "picking frames"
    if a.mode == "views":
        res, hard = report_views(a.dir, key)
        hints = {
            "fills its own canvas":
                "the render inherits that crop, so a sword that sweeps outward "
                "leaves the frame — run scripts/prep_ref.py (or just generate.py, "
                "which now preps automatically) to pad onto a wider canvas",
            "matches the key":
                "pick another key colour (--key magenta / #00FFFF); a green "
                "costume under a green key gets eaten",
        }
    else:
        views = ([v.strip() for v in a.views.split(",") if v.strip()] if a.views else
                 manifest.get("requested") or list(manifest.get("views") or VIEWS))
        refs = {v: os.path.join(a.dir, "_ref", v + ".png") for v in VIEWS}
        expected = manifest.get("frames")
        res, hard, warn = report_frames(a.dir, key, views,
            expected=expected if isinstance(expected, int) else None,
            refs={v: p for v, p in refs.items() if os.path.isfile(p)}, loop=manifest.get("loop"))
        from generate import cross_view_notes
        errors, notes = cross_view_notes(res)
        hard.extend(errors)
        warn.extend(notes)
        for msg in warn:
            print(f"  note  {msg}")
        hints = {
            "clipped at the border":
                "re-render with a smaller --coverage (0.42) — H3 inherits the "
                "reference padding, it does not invent margin",
            "black frames":
                "the reference PNG had alpha; prep_ref.py composites it onto the "
                "key colour so frame 1 is not black",
            "camera is not locked":
                "camera was not locked — add 'the camera is locked off' beats or "
                "lower the frame count",
            "backdrop is not one flat colour":
                "check the key colour against the clip; the studio can re-key, "
                "but a ground plane cannot be removed",
        }

    if a.json:
        print(json.dumps({"key": list(key), "results": res,
                          "failures": hard, "notes": warn if a.mode == "frames" else []},
                         indent=1, ensure_ascii=False))

    if hard:
        print(f"\nFAIL — fix these before {stage_word}:")
        seen = set()
        for h in hard:
            print(f"  - {h}")
            for k, hint in hints.items():
                if k in h and k not in seen:
                    print(f"    -> {hint}")
                    seen.add(k)
        return 1
    print("\nPASS" + (f" (with {len(warn)} note(s))" if a.mode == "frames" and warn else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
