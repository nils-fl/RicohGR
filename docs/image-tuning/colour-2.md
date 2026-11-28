# GR IIIx 1.60 — colour path, second pass (offline, read-only)

Labels: **Read** = seen in code/data at the address. **Emulated** = the real function was run in unicorn and a
Python re-implementation gave identical numbers. **Inferred** = interpretation.
Script: `tools/imaging/colour/fw_colour2.py` (`python3 tools/imaging/colour/fw_colour2.py [--out DIR]`), writes `work/imaging/fw-colour2.json`,
968 assertions, all pass. It reuses `tools/imaging/colour/{fw_emu,fw_colour}.py` from the repo.
`C` = capture parameter block `[input+0x82d0]`; `cond` = the ImageTuning condition struct built by `0x536dc0f4`.

## 1. WB dependence of the colour stages: none

- **cond+0x57 is the Saturation step, not a WB index.** `0x536dc4ac` loads ImageTuning `+0x1e0`, `0x536dc514`
  stores it to `cond+0x57`; `0x536db7d8` fills `+0x1e0` from `C+0x77d` (Saturation) for every colour look and
  with 4 for the four mono looks (HDR Tone keeps its Saturation). Map `0x53dc1400` is the identity (Read,
  Emulated for all 12 looks × 9 steps). The note in white-balance.md that called it a "discrete index" of
  unknown origin is resolved: it is Saturation.
- **Randomised-input test (Emulated):** with all 0x80000 bytes of `C` random (WB mode, Kelvin `+0x770`, WB gains,
  AE/ISO floats at `+0xb60..`, …) and `input[0..0x82a0]` random, only the image-control bytes `C+0x77c..0x7c3`
  held fixed, the builder gives the same `cond+0x08/0c/18/28/52/57/58/5a/5c/60/79/7c..80`, and ColorMatrixTuning
  gives the same matrix. With every `cond` byte random except those it reads (`+8,+0x52,+0x57,+0x58,+0x5a,
  +0x79,+0x7c..0x81`), ColorMatrixTuning's output does not change. So the camera matrix (`0x53dc2b58`) is one
  fixed matrix for every WB mode, Kelvin value, light source and ISO.
- No load in the ImageTuning code range (`0x536da000–0x536f0000`) touches WB data; the only `+0x770` load is
  a register packer of a different object (`0x536e1fa0`, r0+8 data table) (Read).
- **MultiAxial override** `cond+0x94` (from `+0x9c/+0xdc/+0x100`): the three callers clear `cond+0x94..0x130`
  before the builder (e.g. `0x536dd690..0x536dd71c`), the builder never writes it (Read). MultiAxial data is
  `0x53dc2ba0` for all 26 data indices, hue-axis words zero (earlier pass). Neutral, not WB-dependent.
- **ColorReference** `cond+0x28`: `0x53dc5764` for every user look, `0x53dc5750` for image tone 9,
  `0x53dc5770` in the `input+0x82b2` mode (Read `0x536dc31c..0x536dc340`, `0x536dc40c`). No WB input.
- **CoordinateScale** (`0x536e4c80`) indexes a 0x90-entry table, but all entries point to one block
  `0x53dc5a08` (Read). ColorLpf (`0x536e4e44`) picks a 28-byte chroma-LPF block per index (spatial; Inferred:
  no effect on flat-patch colour).
- Inferred consequence: the daylight-WB outdoor gap of Vivid / Positive / Negative Film is not a WB-switched
  matrix. Candidates outside the colour tuners: the scene-dependent ToneControl gain LUT (shadow correction,
  §3), LTM/Clarity, or a fitted renderer that absorbed the scene mix.

### Extra matrix gain T[cond+0x58] (RAW-development exposure)
- `cond+0x58 = map[(int)(C+0x6d4·10) + 10]` when `input+0x82b1 != 0`, else 8 (`0x536dc5a0..0x536dc5e4`,
  truncation toward zero, unsigned range check, out of range → 8). Read, Emulated for 27 values × 3 looks.
- map `0x53dbd20c` (k = −10..10 → index): −1.0→0, −0.7/−0.6→3, −0.5→4, −0.4/−0.3→5, −0.2..+0.2→8,
  +0.3/+0.4→11, +0.5→12, +0.6/+0.7→13, +1.0→16, and ±0.8/±0.9 → 8.
- T `0x53dc140c` at those indices: 64, 83, 91, 99, 128, 166, 181, 198, 256 = 128·2^((k−8)/8) within 1, i.e.
  ×0.5 … ×2.0 in 1/8-EV steps. So 1/3 EV → 3/8 EV, 1/2 → 1/2, 2/3 → 5/8, 1 → 1 EV. It scales the whole
  matrix (white too, since the diagonal fix uses 2g).
- `C+0x6d4` is CommonProperty float property **0x87** (setter `0x5355637c`, store at `+0x6d0+4`). The same
  index also goes to `cond+0x4a` and ImageTuning `+0x19c` in the pre-step `0x536dd270` (`0x536dd334..0x536dd494`,
  Emulated).
- `input+0x82b1` is written only by `0x53505ae4` (= `C+0xad9`) and cleared by the B2R/R2Y config converters
  (Read). `C+0xad9` is set by the BEStillRecipe setup `0x5351046c` for recipe kinds 9..12 (Read); white-balance.md
  already ties `C+0xad9` to in-camera RAW development. Inferred: the RAW-development exposure/brightness
  adjustment (±1 EV). **Normal shots: flag 0, gain ×1.0.** It cannot cause the outdoor gap.
- `cond+0x5a` (gain scale) is 0x100 except in input mode `0x82ac == 1`, where it is `C+0x38cfe` clamped to
  0x100..0x200 (Read `0x536dc754..0x536dc7d8`).

## 2. Filter Effect (B&W)
- Pipeline (Read `0x536dc510..0x536dc74c`, Emulated): `C+0x78a == 1` → B&W rows (w,w,w) with
  `w = trunc(pct·8192/100)` from `C+0x78c/0x78e/0x790` (s16, percent); otherwise w = 0x0aaa each (1/3).
  Only Monotone, Soft Monotone and Hi-Contrast B&W use the rows (`cond+0x79`); Hard Monotone has no filter.
- `C+0x78a` is on/off, not a preset number: every reader that tests it compares it with 1
  (`0x53283b44/5c/7c`, `0x53284180`, `0x53284b80`, `0x53284f5c`, `0x53289a90`, `0x535c6724`, builder
  `0x536dc510`; the other readers only copy it) (Read), and the maker-note unpack `0x535c10a0` sets it from
  `(b0 & 0xf) == 1` (Emulated). Packing: b0 bit 4/5/6 = R/G/B negative, b1..b3 = |R|,|G|,|B| %.
- There are no fixed named presets on the shooting side. The UI offers **Off / Custom 1..4**
  (`0x532acaa0`: "--", "%d") and copies the chosen slot's R/G/B % into `C+0x78c..0x790`.
  Factory defaults of the four slots (Emulated settings-defaults builder `0x5323f424`; offsets from
  `GetDefaultValueFilterEffectR/G/B` `0x532c78a8/0x532c7f0c/0x532c8570`, G = R+4, B = R+8; all six mode
  branches hold the same values):

  | slot | R % | G % | B % | weights Q13 | Inferred look |
  |---|---|---|---|---|---|
  | Off | – | – | – | 2730, 2730, 2730 | none |
  | Custom 1 | 10 | 70 | 20 | 819, 5734, 1638 | green |
  | Custom 2 | 40 | 50 | 10 | 3276, 4096, 819 | yellow |
  | Custom 3 | 90 | 20 | −10 | 7372, 1638, −819 | orange |
  | Custom 4 | 120 | −10 | −10 | 9830, −819, −819 | red |

  Register matrices (rows × camera matrix, Q8) for each mono look × slot are in the JSON.
- The playback edit (BaseMakeAdjust) has its own Filter list "--", R, G, B, IR (`0x532ad500`); its weights
  were not traced.

## 3. Retro's ToneControl words
- `0x536e9bd8` copies 4 × s16 from `[cond+8]+0x3c` (or `+0x40` when `cond+0x53`) to obj+8..0xe; `0x536e91a8`
  writes them unchanged as 10-bit fields into the R2Y register image `+0x1080/2/4/6`. Nothing else reads
  them (Read; Emulated for all 12 looks × toning 0..8 × cond+0x53 0/1, register values bit-exact).
- Only Retro (data index 0x13) has non-zero words: **(−32, 0, 120, 0)**, or **(−16, 0, 60, 0)** when
  `cond+0x53`. They **do not depend on the toning byte** — Retro has a single data index. Per toning byte:

  | byte | UI | ToneControl words | (with cond+0x53) | Cb/Cr offset B (D34, D38) |
  |---|---|---|---|---|
  | 0 | −4 | −32, 0, 120, 0 | −16, 0, 60, 0 | 72, −24 |
  | 1 | −3 | same | same | 54, −18 |
  | 2 | −2 | same | same | 36, −12 |
  | 3 | −1 | same | same | 18, −6 |
  | 4 | 0 | same | same | 0, 0 |
  | 5 | +1 | same | same | −20, 16 |
  | 6 | +2 | same | same | −40, 32 |
  | 7 | +3 | same | same | −60, 48 |
  | 8 | +4 | same | same | −80, 64 |

- `cond+0x53` = `C+0xb7e` for stills (`0x536dc254`), `C+0x7c0 == 1` in the 0x82ac modes (Read). `C+0xb7e`
  comes from the FE shooting-info byte +0xc9 (`0x53483b98`), written next to the AE floats `C+0xb60..0xb6c`;
  the same flag doubles `cond+0x4c` (8 → 16) and switches the gamma descriptor `cond+0x30` and the tone X
  (`0x536db720`). Inferred: highlight correction / DR expansion is active for this shot.
- The block they land in (Read, flag struct `[0x53ddda5c]` = `0x53ddda60`): luma weights 77/150/29 index a
  1024 × u16 gain LUT (Q12, `obj+0x14` → regs `+0x1568`; the shadow-correction curve, scene-dependent),
  four Q12 gains = 4096, and three per-channel clamp pairs (4095, 0). So it is a 12-bit RGB stage before
  GammaTuning (Inferred).
- **What the words do is not in the firmware** (hardware register semantics). Inferred, untested:
  per-channel additive offsets in 12-bit linear units, order R, G, B, (unused) — the order of the luma
  weights and clamp pairs in the same block. Halving under `cond+0x53` fits an offset defined in linear
  signal units (that mode under-exposes and lifts in the curve). If so, Retro adds B +120 and R −32 on a
  scale where mid-grey ≈ 0x200: a cool cast that is strong in shadows and weak in highlights. That makes
  the effective toning brightness-dependent and has the same sign as the bytes the fits want (1–2, i.e.
  extra Cb+ / Cr−), consistent with "no single toning byte fits both scenes". Test in GRLab: add
  (R −32, G 0, B +120)/4096 in linear before the tone curve, keep the shot's own toning byte; if worse, try
  the B, G, R order.

## 4. Toning names (Read)
- **Bleach Bypass** (`0x532ac7cc`): byte 1 "--", **2 "C" (Cool)**, **3 "W" (Warm)**. Matches the data: byte 2
  (Cb +40, Cr −60, look `0x53dc26f0`) is cool, byte 3 (Cb −40, Cr 0, look `0x53dc24c4`) is warm; byte 1
  "--" is the default (still has Cb +12, Cr −36).
- Monotone (`0x532ac688`): 0 "--", 1 "S", 2 "R", 3 "G", 4 "B", 5 "P" — Sepia, Red, Green, Blue, Purple
  (confirms the earlier inference). Retro (`0x532ac8a4`): bytes 0..8 shown as −4..+4.

## 5. Per-look offsets in the parameter index (Read; Emulated `0x536dd270`)
`cond+0x4e = Saturation + 4 + off[tone]`, off from `0x53dbd1b0`: Vivid +1, Positive Film +1,
Bleach Bypass −2, Retro −1, all others 0. With `+0x46` (from the float `C+0xb68` × 8), `+0x48` (Key/Contrast/
Shadow) and `+0x4a` (RAW-dev EV) it picks parameter sets in CoordinateScale (all identical), ColorLpf and
ToneControl. Inferred: noise/LPF strength, not patch colour.

## 6. Still unknown
- Hardware meaning and channel order of the four ToneControl words (§3).
- Input modes `0x82ac = 1..3` and `0x82b2/0x82b3` (other CM structs `0x550192f4`, `0x550192a0`): writers are
  struct copies not traced; normal stills use mode 0 (`0x53505b1c`).
- The ToneControl gain LUT (shadow correction) per shot and the ColorLpf blocks were not extracted.
- Playback-edit filter weights (R/G/B/IR).
