"""Turn a plain-language animation request into an H3 prompt for one view.

The whole point of this file is that **the animation is data, not code**. A new
action ("attack with an overhead swing", "cast a fireball", "take a hit and
stagger back") is a new preset or a new sentence — never a new script.

Three levels of customisation:

  1. ``--action walk`` picks a preset from PRESETS (walk / run / idle / attack /
     cast / hurt / jump / custom).
  2. ``--describe "..."`` appends your own beat text; with ``--action custom``
     it replaces the preset's performance section outright.
  3. ``board=`` (a storyboard dict, see storyboard.py) replaces both and adds
     the consistency contract: the beats, their exact times, the per-view
     evidence lines and the invariants all come from one file, so the four
     directions are one performance instead of four paraphrases. This is what
     `generate.py --storyboard` passes in.

Everything that makes H3 output usable as a sprite source lives in CONSTRAINTS
and is not optional. Read the comments before editing them.

    python make_prompt.py --view right --action walk --out prompt.txt
    python make_prompt.py --view front --action attack \
        --describe "a single overhead chop with the right arm" --out p.txt
    python make_prompt.py --view right --action walk --subject-file subject.txt
    python make_prompt.py --view right --action walk --print-context
"""

from __future__ import annotations

import argparse
import json
import os
import re

# --------------------------------------------------------------------------
# Constraints that keep the output usable as sprite frames.
# Do not trim these casually — each one exists because its absence broke a
# real pipeline run:
#   lockoff ....... any camera drift destroys frame-to-frame alignment
#   in place ...... sprites loop in place; translation is the engine's job
#   last==first ... H3 will not close the cycle without being told
#   no shadow ..... a cast shadow gets eaten by the key and leaves a dirty edge
# --------------------------------------------------------------------------
# The key colour must never appear in the costume. Green armour / a green cloak
# under a green key gets keyed out with the backdrop. Override per run:
#   SPRITE_KEY_NAME=magenta SPRITE_KEY_HEX=#FF00FF
# and pick the same colour with the studio's 吸管取色 (or ?key=ff00ff).
KEY_NAME = os.environ.get("SPRITE_KEY_NAME", "chroma green")
KEY_HEX = os.environ.get("SPRITE_KEY_HEX", "#23E914")

CONSTRAINTS = (
    "2D pixel-art animation, crisp hard-edged pixels, limited palette, no "
    "anti-aliasing, no blur. The single subject from <Picture 1> keeps "
    "identical proportions, colors, and costume details. Full body, centered, "
    "occupying about 70% of the frame height, with empty space left on every "
    "side so that the whole silhouette stays inside the frame for the entire "
    "motion, over a completely flat pure "
    f"{KEY_NAME} background ({KEY_HEX}): no ground plane, no shadow, no extra "
    "props, no text. The camera is locked off: no pan, no tilt, no zoom, no "
    "shake, no rotation of the subject. The character never travels across the "
    "frame."
)


def constraints(key_name: str | None = None, key_hex: str | None = None,
                coverage: float | None = None) -> str:
    """CONSTRAINTS, adjusted to the key colour and framing of this run.

    The percentage is not decoration: it is what the reference image shows. A
    reference padded down to 48% of the canvas next to a prompt that still says
    "70% of the frame height" is a contradiction, and H3 resolves contradictions
    by drifting.
    """
    s = CONSTRAINTS
    if key_name or key_hex:
        s = s.replace(f"pure {KEY_NAME} background ({KEY_HEX})",
                      f"pure {key_name or KEY_NAME} background ({key_hex or KEY_HEX})")
    if coverage:
        s = s.replace("about 70% of the frame height",
                      f"about {int(round(coverage * 100))}% of the frame height")
    return s

# Views. Profiles are separate cameras; mirroring swaps anatomical sides.
#
# Each view says two things, and they are not the same thing:
#   vdesc  — which side of the body this is
#   anchor — the *evidence* for it, in plain nouns: what the camera can actually
#            see. A reference whose front and back look alike (see
#            references/facing.md) needs the prompt to name the difference, and
#            naming concrete features is what makes the model look for them.
#            Override per run with --anchor when the character has its own
#            markers, e.g. "the camera sees the tall red cape and the silver
#            clasp at the neck".
#
# Framing stays positive throughout: H3 inverts negations, so "the chest never
# faces the camera" would summon exactly that.
VIEWS = {
    "front": ("pure frontal view, the character facing the camera directly",
              "its front to the camera",
              "the camera sees the chest, the stomach, the fronts of both legs, "
              "the tops of both feet and the face of the head"),
    "back": ("pure rear view, the character facing away from the camera",
             "its back to the camera",
             "the camera sees the back of the head, both shoulder blades, the "
             "back of the torso and the heels of both feet"),
    "right": ("pure profile, the character's right flank to the camera, "
              "facing the right edge of the frame",
              "its right flank to the camera",
              "the camera sees one arm and one leg, the chest edge toward the "
              "right of the frame and the back edge toward the left"),
    "left": ("pure profile, the character's left flank to the camera, "
             "facing the left edge of the frame",
             "its left flank to the camera",
             "the camera sees one arm and one leg, the chest edge toward the "
             "left of the frame and the back edge toward the right"),
}

# Where the camera stands, stated as a fact that holds for the whole clip. The
# failure this prevents: a back-view clip that starts with the back to the camera
# and quietly turns around halfway through, which is unusable as sprite frames
# because the character's facing changes mid-animation.
FACING_LOCK = {
    "front": "The camera stays in front of the figure for the entire clip and "
             "the chest faces the camera at every frame.",
    "back": "The camera stays behind the figure for the entire clip and the "
            "back faces the camera at every frame.",
    "right": "The camera stays on the figure's right side for the entire clip "
             "and the figure faces the right edge of the frame at every frame.",
    "left": "The camera stays on the figure's left side for the entire clip "
            "and the figure faces the left edge of the frame at every frame.",
}

# --------------------------------------------------------------------------
# Action presets. `beats` is a list of (fraction_of_clip, sentence).
# Keep the sentences in the same grammatical shape so the rhythm wording stays
# comparable between actions — H3 responds to beat structure, not frame counts.
# --------------------------------------------------------------------------
PRESETS: dict[str, dict] = {
    "walk": {
        "label": "走路循环",
        "strides": 2,
        "marks": ["迈步", "过渡", "换腿", "归位"],
        "limits": ["legs", "arms", "the lower garment"],
        "beats": [
            (0.00, "the right heel plants forward, left toe trailing; left arm forward"),
            (0.25, "the left knee passes the supporting right leg, hips rising"),
            (0.50, "the left heel plants forward, right toe trailing; right arm forward"),
            (0.75, "the right knee passes the supporting left leg, hips rising"),
        ],
        "close": "The final pose matches the opening pose so the last frame can "
                 "be followed directly by the first.",
    },
    "run": {
        "label": "跑步循环",
        "strides": 2,
        "marks": ["蹬地", "腾空", "换腿", "落地"],
        "limits": ["legs", "arms", "the lower garment"],
        "beats": [
            (0.00, "the right knee drives up high and the right foot reaches "
                   "forward, the left leg extended far back, the torso leaning "
                   "forward and the body low"),
            (0.25, "both feet leave the ground and the body rises into a short "
                   "airborne passing pose, legs tucked"),
            (0.50, "the left knee drives up and the left foot reaches forward "
                   "while the right leg kicks back — the legs swap places"),
            (0.75, "airborne again, then the right foot strikes and absorbs the "
                   "landing back into the opening stance"),
        ],
        "close": "The final pose matches the opening pose so the last frame can "
                 "be followed directly by the first.",
    },
    "idle": {
        "label": "待机呼吸",
        "strides": 1,
        "marks": ["静立", "吸气", "呼气", "重心微移"],
        "limits": ["torso", "arms"],
        "beats": [
            (0.00, "the character stands with the weight settled, shoulders low"),
            (0.30, "the chest rises a little as it inhales, the loose parts of "
                   "the costume lifting slightly"),
            (0.60, "the chest settles as it exhales, those parts drifting back down"),
            (0.85, "a small weight shift between the feet, then back to rest"),
        ],
        "close": "The last frame matches the first so the loop is seamless. The "
                 "feet stay planted the whole time.",
    },
    "attack": {
        "label": "攻击一次",
        "strides": 1,
        "marks": ["起手", "挥出", "命中", "收势"],
        "limits": ["arms", "torso", "legs"],
        "beats": [
            (0.00, "the character winds up, the striking arm drawing back and up "
                   "while the torso rotates away from the target"),
            (0.25, "the arm drives forward and down in a single fast strike, the "
                   "torso rotating into the blow, the front foot planting"),
            (0.50, "the strike lands and the body settles into the follow-through, "
                   "the striking arm extended"),
            (0.75, "the arm recovers and the torso unwinds back toward the "
                   "opening stance"),
        ],
        "close": "The final pose matches the opening pose so a chain of attacks "
                 "can be looped.",
    },
    "cast": {
        "label": "施法",
        "strides": 1,
        "marks": ["聚气", "推出", "定格", "收回"],
        "limits": ["arms", "torso"],
        "beats": [
            (0.00, "the character brings both hands together in front of the "
                   "chest"),
            (0.30, "the hands push forward and apart as the torso leans in, the "
                   "loose parts of the costume pulled back by the motion"),
            (0.60, "the arms hold the extended pose, hands open, a beat of "
                   "stillness at full extension"),
            (0.85, "the arms draw back in and the body returns to the opening "
                   "stance"),
        ],
        "close": "The final pose matches the opening pose so the cast can be "
                 "looped or held.",
    },
    "hurt": {
        "label": "受击后仰",
        "strides": 1,
        "marks": ["站立", "受击", "后挫", "回正"],
        "limits": ["arms", "torso", "legs"],
        "beats": [
            (0.00, "the character stands in the opening stance"),
            (0.20, "impact: the torso snaps backward, the head recoiling, the "
                   "arms flinging outward"),
            (0.50, "the body staggers back half a step, one foot lifting to "
                   "catch the weight"),
            (0.80, "the character recovers and straightens back into the opening "
                   "stance"),
        ],
        "close": "The final pose matches the opening pose.",
    },
    "jump": {
        "label": "跳跃",
        "strides": 1,
        "marks": ["下蹲", "起跳", "最高点", "落地"],
        "limits": ["legs", "arms", "torso"],
        "beats": [
            (0.00, "the character crouches, knees bending deeply, arms swinging "
                   "back"),
            (0.25, "the legs extend and the body launches upward, arms swinging "
                   "up, the loose parts of the costume snapping downward"),
            (0.55, "the apex: the body is at its highest, legs tucked, those "
                   "parts floating"),
            (0.85, "the legs reach down and the character lands back in the "
                   "opening crouch"),
        ],
        "close": "The final pose matches the opening pose.",
    },
}

# What may move. Deliberately neutral: a slime has no legs, a mech has no cape.
# Presets narrow this list; when nothing fits, use --limits.
DEFAULT_LIMITS = ["legs", "arms", "torso"]

# --------------------------------------------------------------------------
# Prompt assembly
# --------------------------------------------------------------------------

HEAD = ("For the target video, at 0.00 seconds into the target video, "
        "<Picture 1> (from [Shot 1]) is fully referenced.")

TAIL = ("overall_soundscape: Complete silence. No footsteps, no cloth rustle, "
        "no ambient room tone.\n\nnon_diegetic_music: None.")


def beat_sheet(view: str, action: str, total_seconds: float,
               describe: str | None = None) -> str:
    """Human-readable timeline. H3 wants wall-clock seconds, not frame numbers."""
    preset = PRESETS.get(action)
    if describe:
        performance = describe.strip()
        if not performance.endswith("."):
            performance += "."
        if action in PRESETS:
            performance = (f"The action is {preset['label'] if 'label' in preset else action}: "
                           f"{performance}")
        else:
            performance = f"The action described: {performance}"
        return performance

    if not preset:
        raise SystemExit(f"unknown action '{action}' — pass --describe or one of "
                         f"{', '.join(PRESETS)}")

    parts = []
    for frac, sentence in preset["beats"]:
        t = frac * total_seconds
        parts.append(f"At {t:.2f} seconds, {sentence}.")
    parts.append(preset["close"])
    return " ".join(parts)


def limit_sentence(limits: list[str]) -> str:
    """Say what is allowed to move. Positive framing only — H3 drops negations."""
    if not limits:
        return ""
    names = ", ".join(limits[:-1]) + (" and " + limits[-1] if len(limits) > 1 else limits[0])
    return (f"Throughout, only the {names} move; everything else in the "
            f"character and the background stays pixel-identical.")


# --------------------------------------------------------------------------
# Storyboard → prompt
# --------------------------------------------------------------------------
# With a storyboard, the beats, their exact times, the per-view evidence and the
# invariants all come from one file. What that buys over --describe: every view
# reads *the same sentences at the same seconds*, which is the only thing that
# makes four independent H3 calls one performance. H3 has no memory between
# calls — the board is the memory.

BODY_AXES = {
    "front": "Body right appears screen-left, body left screen-right; forward comes toward camera.",
    "back": "Body right appears screen-right, body left screen-left; forward recedes from camera.",
    "right": "The right limbs are nearest, left limbs behind; forward goes screen-right.",
    "left": "The left limbs are nearest, right limbs behind; forward goes screen-left.",
}

CONTRACT = ("This clip is one camera pass of a single performance: the beats, "
            "their timing and the supporting limb are identical in every "
            "pass, and each beat time stated here is exact.")


def beat_sheet_from_board(board: dict, view: str | None = None,
                          seconds: float | None = None) -> str:
    """Beats → one paragraph, with this view's evidence bound to each beat.

    The evidence line is optional and deliberately short: it exists because a
    beat reads differently from the front than from the side ("both hands push
    forward" vs "one arm crosses the chest edge"), and leaving that to inference
    is what makes the side view improvise a different motion.
    """
    secs = seconds if seconds is not None else (
        board.get("seconds") or (board.get("frames") or 56) / 24.0)
    parts: list[str] = []
    for b in board.get("beats") or []:
        t = float(b.get("frac", 0.0)) * float(secs)
        motion = str(b.get("motion", "")).strip().rstrip(".")
        if motion:
            parts.append(f"At {t:.2f} seconds, {motion}.")
        see = str((b.get("see") or {}).get(view or "") or "").strip().rstrip(".")
        if see:
            parts.append(f"In this view, at {t:.2f} seconds, {see}.")
    close = str(board.get("close") or "").strip()
    if close:
        parts.append(close)
    return " ".join(parts)


def contract_sentence(board: dict) -> str:
    """The invariants, as one sentence the model has to satisfy in this view."""
    inv = [str(i).strip().rstrip(". ") for i in (board.get("invariants") or [])
           if str(i).strip()]
    s = CONTRACT
    if inv:
        joined = "; ".join(inv)
        s += " " + joined[0].upper() + joined[1:] + "."
    return s


def build_prompt(view: str, action: str, subject: str, seconds: float,
                 describe: str | None = None,
                 limits: list[str] | None = None,
                 extra: str | None = None,
                 key_name: str | None = None,
                 key_hex: str | None = None,
                 coverage: float | None = None,
                 anchor: str | None = None,
                 board: dict | None = None) -> str:
    if view not in VIEWS:
        raise SystemExit(f"view must be one of {', '.join(VIEWS)}")
    vdesc, _phrase, default_anchor = VIEWS[view]
    preset = PRESETS.get(action, {})
    if board is not None and limits is None:
        lim = list(board.get("limits") or DEFAULT_LIMITS)
    else:
        lim = limits if limits is not None else preset.get("limits", DEFAULT_LIMITS)

    setup = constraints(key_name, key_hex, coverage).replace(
        "The single subject from <Picture 1>",
        f"The single subject from <Picture 1> — {subject.strip()} —"
    )
    setup += f" The view is {vdesc}: {(anchor or default_anchor).strip().rstrip('.')}."
    setup += f" {FACING_LOCK[view]} {BODY_AXES[view]}"
    if board and board.get("effects"):
        setup += " Render the solid character alone; the space around it stays flat key color."

    if board is not None:
        # The board owns the performance. `describe` is ignored on purpose: a
        # paraphrased overlay is exactly the drift the board exists to remove.
        body = (f"{beat_sheet_from_board(board, view, seconds)} "
                f"{limit_sentence(lim)} {contract_sentence(board)}")
    else:
        body = f"{beat_sheet(view, action, seconds, describe)} {limit_sentence(lim)}"
    if extra:
        body += " " + extra.strip()

    return (f"{HEAD}\n\nintegrated_multimodal_description: [Shot 1] "
            f"{setup} {body}\n\n{TAIL}")


# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--view", required=True, help="front / back / right / left")
    ap.add_argument("--action", default="walk", help=" / ".join(PRESETS) + " / custom")
    ap.add_argument("--subject", default="", help="one-line character description")
    ap.add_argument("--subject-file", help="read --subject from a file instead")
    ap.add_argument("--describe", help="your own beat text (overrides the preset)")
    ap.add_argument("--seconds", type=float, default=None,
                    help="clip length in seconds; default derives from --frames")
    ap.add_argument("--frames", type=int, default=56)
    ap.add_argument("--limits", help="comma list of what may move")
    ap.add_argument("--extra", help="one extra sentence appended to the body")
    ap.add_argument("--anchor", help="what the camera can see in THIS view, in "
                                     "plain nouns — replaces the generic "
                                     "description (see references/facing.md)")
    ap.add_argument("--key", help="key colour as #RRGGBB (must match the backdrop)")
    ap.add_argument("--key-name", help="how to call the key colour in words")
    ap.add_argument("--coverage", type=float,
                    help="fraction of the frame the subject fills (0.48 / 0.58 …)")
    ap.add_argument("--out", help="write the prompt here")
    ap.add_argument("--print-context", action="store_true",
                    help="print a short JSON summary instead of the prompt")
    args = ap.parse_args()

    subject = args.subject
    if args.subject_file:
        with open(args.subject_file, encoding="utf-8") as f:
            subject = f.read().strip()
    if not subject:
        subject = "the character shown in the reference"
        print("note: no --subject given; using a generic description. Pass "
              "--subject with the character's look for better identity retention.",
              file=__import__("sys").stderr)

    seconds = args.seconds
    if seconds is None:
        seconds = max(0.3, args.frames / 24.0)

    limits = None
    if args.limits:
        limits = [s.strip() for s in args.limits.split(",") if s.strip()]

    prompt = build_prompt(args.view, args.action, subject, seconds,
                          args.describe, limits, args.extra,
                          key_name=args.key_name or KEY_NAME,
                          key_hex=args.key or KEY_HEX,
                          coverage=args.coverage,
                          anchor=args.anchor)

    if args.print_context:
        print(json.dumps({
            "view": args.view, "action": args.action, "seconds": round(seconds, 3),
            "frames": args.frames, "chars": len(prompt),
        }, indent=1, ensure_ascii=False))
    elif args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(prompt + "\n")
        print(f"wrote {args.out}  ({len(prompt)} chars)")
    else:
        print(prompt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())