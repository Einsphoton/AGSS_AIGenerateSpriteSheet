# AIGenerateSpriteSheet

**四向一致性更新 · [中文使用说明与可运行示例](references/consistency.md)**

New storyboards use four actual views by default (one extra H3 pass vs. three).
`review.py` builds local reference/beat comparisons; optional `--openai` adds GPT-6.3 Astra
appearance drafting and visual review. Studio separates gait, one-shot and full-cycle timing.
`spatial_fx.py` projects one body-local effect path into all views after picking, with optional
hand pins and independent foreground/background layers. H3 remains the renderer.

Turn **one character reference sheet** into an **engine-ready pixel animation sprite sheet**,
driven by a plain-language description of the animation.

```
                    ┌── storyboard.json ──┐   一拍四机位的唯一真源：节拍/秒数/各方向证据/共用 seed
                    ↓                     ↓
4-view image → 分镜脚本 → split_views → check_facing → prep_ref → generate (H3) → qc+跨方向 → studio → PNG + atlas
   切图                  朝向审计        四方向参考帧   补白·幕布   帧序列/videos   边缘/比例质检   抠图·挑帧·导出
                                                              ↓
                                                    videos/<action>_vNN_<view>.mp4   ← 每次渲染留档，带版本号
```

You give it a 4-view character sheet (front / back / side) and one sentence —
"走路" / "跑步" / "攻击一次" / anything — and it runs the whole chain:
**storyboard** → split → facing audit → reference prep → MiniMax H3
image-to-video → chroma key → frame QC → frame picking → PNG + atlas JSON.

Two things it deliberately does not do: render before the script exists, and stop
to ask whether the motion looks right.

## One script, four directions

H3 is image-to-video and calls are independent — it has no memory of the front
view when it renders the back. Everything that makes four clips one animation is
therefore whatever you write into each prompt, and the fastest way to lose it is
to paraphrase. Measured here: mixed seeds give up to **33% stride spread** across
views (9% shared), and paraphrased beats add beat-order drift on top.

So the animation is written down once, as `beats/<action>.storyboard.json`:

```json
{"action": "walk", "kind": "loop", "frames": 56, "seed": 808080,
 "subject": "a chibi armored warrior with a red plume and a long red cape",
 "limits": ["legs", "arms", "torso", "cape", "plume"],
 "beats": [
   {"frac": 0.00, "mark": "迈步", "motion": "the right heel plants forward, left toe trailing"},
   {"frac": 0.25, "mark": "过渡", "motion": "both feet gather under the hips ...",
    "see": {"right": "the front leg straightens under the hip while the back leg lifts behind it"}}],
 "close": "The final pose matches the opening pose so the last frame can be followed by the first.",
 "views": {"front": {"anchor": "the red chest emblem and the face under the plume"},
           "back":  {"anchor": "the long red cape over the whole back"}, "right": {}, "left": {}},
 "renders": []}
```

`generate.py --storyboard` reads it and nothing else: `seed`, `frames`, `key`,
`coverage`, `limits`, `subject` and the beats are the same for every direction by
construction, and the only per-view fields are `anchor` (what that camera can
see) and `see` (how one beat reads from that camera). The run prints where each
value came from (`board` / `flag` / `default`), so a stale flag cannot quietly
split the batch; the result is then *checked* — `qc.py` per view plus a
cross-view gate that fails the batch when the directions disagree on the
character's size, and `renders` records every version with its verdict.

```bash
python scripts/storyboard.py init  --action walk --subject "..." --out beats/walk.storyboard.json
python scripts/storyboard.py check beats/walk.storyboard.json     # refuses the mistakes that cost a batch
python scripts/storyboard.py table beats/walk.storyboard.json --out beats/walk.md   # 分镜表 + 一致性契约
python scripts/storyboard.py plan  beats/walk.storyboard.json     # the commands, with every shared flag
```

Schema, beat-writing rules and the `check` message catalogue:
[`references/storyboard.md`](references/storyboard.md). Worked examples ship in
`templates/beats/`.

## The back view only works if the reference makes it work

A back-view animation that turns the character around halfway, or a back
direction that plays chest-first, is a reference problem, not a prompt problem.
H3 reads the picture far more than the wording, so **if the front and back of the
reference are the same drawing, "pure rear view" is a contradiction** and the
model resolves it by rotating the figure. Measured on the mannequin this repo
used to ship: identical dominant torso colour on both sides, colour separation
`0.0`.

The fix is material, never outline — the character pass inherits the proxy's
silhouette, so a bump on the proxy becomes a backpack on the character:

```bash
python scripts/check_facing.py views/          # PASS / WEAK / FAIL, prints the numbers
```

| verdict | `material_tv` | meaning |
| --- | --- | --- |
| PASS | ≥ 0.22 | a fifth of the figure is a different material |
| WEAK | 0.10–0.22 | expect the model to lose the facing on some frames |
| FAIL | < 0.10 | to the model these are the same picture |

The bundled mannequin scores `0.44` (leather back panel, X lacing, spine seam,
stained nape) against `0.05` for the old one, with its silhouette unchanged at
`IoU 0.99`. `generate.py` runs the audit before submitting; prompts now enumerate
what the camera sees in each view and lock the camera for the whole clip, and
`--anchor back="the tall red cape and the silver clasp"` supplies the character's
own markers. Full diagnosis: [`references/facing.md`](references/facing.md).

## Two routes — one question, asked once

|  | **A — direct** | **B — proxy pass** |
| --- | --- | --- |
| what gets rendered | the target character, once | a plain, empty-handed mannequin, then the character, **same seed + same beats** |
| cost | 1× (≈2–4 min per view) | 2× |
| motion when the character is busy | H3 spends attention on cape / plume / layered armour and the beats go mushy | the mannequin has nothing to get wrong, so the beats land cleanly and the second pass inherits the timing |
| wins when | simple silhouette, one weapon, tight budget | capes, long hair, plumes, dual weapons, layered armour |

Route B is the same storyboard rendered twice: only `--views` and `--subject`
change between passes, and everything else comes from the file in both runs, so
the second pass cannot drift from the first. Full contract in
[`references/proxy-pass.md`](references/proxy-pass.md).

**Route B still ends in the studio.** The mannequin pass is a motion sketch, not
a deliverable: the character pass produces the frames, and the user keys and
picks those in Sprite Sheet Studio like any other run. Never hand over mannequin
frames, and never script the export to skip the studio.

A neutral, **empty-handed** mannequin ships in `templates/mannequin/` — four
transparent views drawn from one skeleton by `scripts/mannequin.py`, with
`sheet_2x2.png` / `turnaround.png` as magenta previews, `overview.png` as the
variant contact sheet, `facing_contract.json` as the build's own audit, and
`PROMPT.txt` for the image-model fallback.

### Empty hands, not two swords

The first version of that mannequin held a short sword in each hand, on the
theory that extra props are harmless. They are not. **The character pass inherits
props from the reference the same way it inherits silhouette** — that is the whole
mechanism behind `first-frame-dominates` — so an unarmed character rendered
against a two-sword proxy comes back holding two swords, and a staff or bow user
gets a proxy whose prop contradicts their own.

So the proxy answers *"does the body motion read?"* and nothing else; the prop
belongs to the character pass, which owns it via `--subject` and the character's
own reference. A weapon goes into the proxy only when the weapon **is** the
motion. Variants ship alongside the default, same skeleton, same body pose:

| variant | when |
| --- | --- |
| *(default, none)* | unarmed, kick, grab, cast — anything where a prop would be inherited |
| `sword` | the off hand has to stay visibly free |
| `dual-sword` | two weapons, or both arms doing the same thing |
| `staff` | long shaft (staff, spear, polearm) — its arc crosses the floor |
| `bow` | big open arc beside the body; locomotion and idle (a draw needs its own pose) |

```bash
cp $SKILL/templates/mannequin/weapons/staff/*.png $PROJ/proxy_views/   # shipped
python $SKILL/scripts/mannequin.py --out $PROJ/proxy_views --weapon staff   # or draw your own
python $SKILL/scripts/mannequin.py --all        # rebuild every variant + overview.png
```

Beat text and storyboards worth reusing ship in `templates/beats/`:
`walk.storyboard.json` (4 beats, loop, the neutral one to start from),
`attack-dual-sword.storyboard.json` (5 beats with per-view `see` lines, pair it
with the dual-sword proxy) and the plain text they were built from
(`walk.txt`, `attack-dual-sword.txt`).

---

## What's in the box

| Path | What it is |
| --- | --- |
| `SKILL.md` | The agent skill definition — the pipeline, in order, with the rules that matter |
| `scripts/` | The pipeline as plain CLI tools (`storyboard`, `check_facing`, `mannequin`, `split_views`, `prep_ref`, `generate`, `qc`, `mirror`, `manifest`, `serve`, `bake_gifs`) |
| `studio/index.html` | **Sprite Sheet Studio** — single file, no build step: key, sample, pick frames, preview 4 directions, save/restore the whole project as a `.zip`, export |
| `studio/test/` | `archive.e2e.js` — drives real Chrome over CDP to assert the project archive round-trips (all three source kinds) |
| `references/` | `storyboard.md` (the script, the contract, the `check` messages), `studio.md` (interaction model), `pitfalls.md` (what breaks H3 generation), `facing.md` (front vs back), `prompt-recipes.md`, `proxy-pass.md` (route B) |
| `templates/` | A runnable example (`run-example.sh`), a subject sample, a **mannequin proxy** (`mannequin/`, empty-handed, plus `weapons/` variants), and storyboard + beat-text examples (`beats/`) |

## Requirements

- **ComfyUI** running locally with the **MiniMax H3** nodes and models (unet / clip / vae / turbo lora).
  Point the skill at it with `H3_COMFY_INPUT=/path/to/ComfyUI/input`.
- Python 3.9+ with `pillow numpy scipy` (`pip install -r requirements.txt`).
- A GPU that can do 56 frames @ 768px — roughly 2–4 min per view on a 5090.

Health check before anything else:

```bash
python scripts/generate.py --health          # {"ok": true, "running": 0, "pending": 0}
python scripts/h3client.py input-dir         # ComfyUI/input
```

## Install as a WorkBuddy / skill

```bash
git clone https://github.com/Einsphoton/AGSS_AIGenerateSpriteSheet.git \
  ~/.workbuddy/skills/AIGenerateSpriteSheet
```

## Use it

```bash
SKILL=~/.workbuddy/skills/AIGenerateSpriteSheet
PROJ=./sprite-project
mkdir -p $PROJ/{views,frames,out,videos,beats}

# 1. split the reference into per-view PNGs, then audit the facing
python $SKILL/scripts/split_views.py character_sheet.png --out $PROJ/views
python $SKILL/scripts/check_facing.py $PROJ/views      # must not print FAIL

# 2. write the storyboard（分镜）— beats, times, per-view evidence, shared params
python $SKILL/scripts/storyboard.py init --action walk \
  --subject "a chibi armored warrior with a red plume and a long red cape" \
  --limits "legs,arms,torso,cape,plume" --out $PROJ/beats/walk.storyboard.json
python $SKILL/scripts/storyboard.py check $PROJ/beats/walk.storyboard.json
python $SKILL/scripts/storyboard.py table $PROJ/beats/walk.storyboard.json --out $PROJ/beats/walk.md

# 3. render all views in one batch from that one file
#    (generate.py also widens the canvas onto the key colour, picks the key from
#     the character's own pixels, and validates the board before submitting)
python $SKILL/scripts/generate.py --views $PROJ/views --out $PROJ/frames/walk \
  --storyboard $PROJ/beats/walk.storyboard.json

# 4. quality gate — edge cropping, empty/black frames, backdrop purity, cross-view scale
python $SKILL/scripts/qc.py frames $PROJ/frames/walk --key auto --action walk

# 5. review matching beats locally, preserving both real profiles
python $SKILL/scripts/review.py $PROJ/frames/walk

# 6. renumber frames + write manifests
python $SKILL/scripts/manifest.py $PROJ/frames/walk --dirs front,back,left,right

# 7. open the studio to key, pick and export
python $SKILL/scripts/serve.py --root $PROJ --frames frames/walk --cmp 2x2 --open

# 8. bake preview GIFs from the exported sheet
python $SKILL/scripts/bake_gifs.py $PROJ/out/walk.png --fps 10 --out $PROJ/out
```

Route B replays step 3 twice against two `--views` folders, with the **same
board** — only `--subject` changes:

```bash
# pass 1 — block the motion with the mannequin (default: empty hands)
python $SKILL/scripts/generate.py --views $PROJ/proxy_views --out $PROJ/frames/walk_proxy \
  --storyboard $PROJ/beats/walk.storyboard.json \
  --subject "a plain wooden mannequin, empty hands, no weapon"

# pass 2 — same board, same seed, same beats, the real character
python $SKILL/scripts/generate.py --views $PROJ/views --out $PROJ/frames/walk \
  --storyboard $PROJ/beats/walk.storyboard.json
```

If the character wields something, do not describe it into the proxy — copy the
matching variant (`templates/mannequin/weapons/<name>/*.png` → `$PROJ/proxy_views/`)
and change `--subject` in **both** passes to name the same prop. `attack-dual-sword.txt`
is the worked example of that pairing.

Then in the studio: chroma-key, choose candidate density, build a timeline per direction,
switch the backdrop (checker / black / white / grey / magenta for fringe), and export
PNG + atlas with per-frame rects. The scripts produce *candidate* frames — the picking is the point.

Two things the studio does that are worth knowing before the first run:

- **Two picking modes** (`点击模式`, shared by every column): `顺序选帧` ticks candidates off
  like a checklist — each frame at most once, row order always follows the candidate pool,
  click again to deselect. `插入选帧` places frames by hand at the cursor and allows the same
  frame several times (holds, repeated accents). Duplicates are collapsed and re-sorted when
  you switch into `顺序选帧`, and the toast says how many slots went away.
- **多方向墙** (`⤢` beside the 候选帧 count) expands the pool into four groups of two columns,
  one group per direction, rows aligned across groups (row *i* = candidates 2*i* / 2*i*+1).
  A click edits its own group, so key frames get picked while all four views stay in sight.
- **工程存档** (`保存工程` / `导入工程`, bottom bar) packs params + four timelines +
  the material itself + the exported sheet into one zip, and restores it exactly — re-running
  the pipeline on import, so tolerance, palette and cell grid stay editable afterwards.
  Drop the zip on the left panel to import. Layout and size notes in
  [`references/studio.md`](references/studio.md#project-archive--保存工程--导入工程).
  Collapsed, the pool is single-direction again.

## Every delivery plays the render — and asks nothing

The mp4 is part of the answer, not a byproduct. After each render the clip is put on screen
(`videos/<action>_vNN_<view>.mp4`), and the final delivery leads with it — clip → 分镜表 →
all-views GIF → sheet + atlas numbers → studio URL. A path printed in prose is not a delivery, and the
GIF is not a stand-in: 10 fps quantisation eats exactly the drift the clip exists to show.
`SKILL.md` states this as a hard rule; see *Non-negotiable: the video goes on screen*.

The clip is shown, not submitted for approval. There is no "动作对不对？" between
the render and the picking: `qc.py` gates the batch, one automatic re-render is
allowed for the mechanical failure class (clipping → smaller coverage, fresh
folder), and the run continues to the studio. A user who disagrees re-runs the
skill — one command, and the board still holds what was tried.

## Rules that save renders

- **Write the script before the render.** A beat out of order, two actions in one beat, a
  `TODO` subject, a loop with no close sentence — `storyboard.py check` finds them for free, and
  `generate.py` refuses to submit a board that fails it.
- **The frame is a crop, and H3 copies it.** A reference tight to its own canvas teaches the model
  that the canvas edge is where the character ends — the first outward sword swing comes back as a
  stump. In one real run 29 of 39 front frames had the blade and plume cut flat. `prep_ref.py`
  pads to a square canvas with the figure at 48% (arc actions) / 58%, and `qc.py` measures the
  longest run of foreground pixels on each border so the failure is caught before picking.
- **The key colour comes from the reference.** Green armour shot against green loses the armour.
  `generate.py` scores green / magenta / cyan against the character's own pixels and picks the one
  that is not already in the costume, then prints the clash percentage.
- **A transparent PNG gives a black first frame.** H3 echoes the reference as frame 1; compositing
  onto the key colour (which `prep_ref` does) is what removes it.
- **One shared seed per batch.** Mixed seeds give up to 33% stride spread across views; a shared seed brings it to ~9%.
- **Everything shared lives in one file.** Seed, frames, key, coverage, limits and the beats come from
  the storyboard, not from four sets of flags — and the cross-view gate fails the batch when the
  directions end up at different scales, instead of leaving it for the turn animation to reveal.
- **Preserve both profiles.** Only mirror a symmetric character with symmetric motion and effects.
- **`length % 17 == 5`** — 5, 22, 39, 56, 73, 90, 107, 124. 56 = two full strides at 24 fps.
- **H3 drops negations.** "no third sword" produces more swords — phrase positively.
- **The reference beats the prompt.** If they disagree, fix the reference, not the wording.
- **Props are inherited, not described away.** A weapon in the proxy reference becomes the character's weapon; the default proxy is empty-handed for that reason, and `no swords` in a prompt produces more swords.
- **A back view is only renderable if the reference distinguishes it.** Same front and back
  picture = the figure turns around mid-clip, and no prompt helps. `check_facing.py` measures
  it (`material_tv`); the fix is a different *material* on one side, never a different outline.

Full list in [`references/pitfalls.md`](references/pitfalls.md).
