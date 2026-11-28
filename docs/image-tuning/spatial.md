# GR IIIx fw 1.60: spatial settings (Sharpness, Clarity, Shading, PIC, High-ISO NR, Grain)

> Later passes supersede parts of this note:
> - `digitalfilter.md`: Clarity's pyramid, creative Shading's per-pixel law, the grain noise
>   generator (full-frame per-pixel noise, not the 64 × 64 tiles guessed in §6) and HDR Tone;
> - `iso.md`: High-ISO NR per menu setting, ColorLpf, and the levels;
> - `looks-3.md`: Peripheral Illumination Correction's gain grid.

Image `work/fwdc243b-v160.decoded.bin`, RTOS base 0x53000000 at file 0x10870, `.data` 0x5407b540 → 0x55000000 (0x3a080).
Labels: **R** = read from bytes/code, **E** = confirmed in unicorn, **I** = inferred. `C` = the capture-settings block
(pointer at input+0x82d0), `cond` = the 0x164-byte condition struct built per capture by 0x536dd51c.
All tables below are firmware constants; no per-unit calibration is included.

`tools/imaging/spatial/fw_spatial.py` (with `emu.py`, `cap.py`; output `work/imaging/fw-spatial.json`) rebuilds every table here and runs 7 checks against unicorn (all pass, ~6 s):
EE LUTs (135 cases), XoY shading (720), NR resolver (8970), LumaNr register byte, ColorLpf constancy,
NR/PIC inertness in ImageTuning, grain LUTs. Output: `fw-spatial.json`.

## Harness (E)
- Still ImageTuning built for real: ctor 0x536ddc7c → Create 0x536da1fc → Initialize 0x536da62c, then the per-capture
  path 0x536dd51c(it, inp, 0, 0). Needs ProjectType byte 0x55018ae0 = 0 (KB609 = GR IIIx; the `.data` init value 2 trips the
  "ProjectType is not set yet!!" assert in 0x536b44ec). malloc/new become a bump allocator; free/delete/assert/stack-check are stubbed.
- Keep the register image (inp+0x120) between runs: EE copies only tables whose source changed.

## ISO index (R+E)
`idx = clamp(round(8·Sv) − 8, 0x15, 0x8f)` from the float at C+0xb68 (0x536dd270). Table 0x53efaeac gives nominal ISO per index:
idx 32 = ISO 100, +8 per stop (idx 72 = 3200, 104 = 51200, 136 = 819200). (I: Sv is APEX speed value.)
Tuners add look offsets: cond+0x48 = 2·Key + ((Shadow + 2·(4−Contrast) − 4) >> 2), cond+0x4a = 8, cond+0x4e = 0x53dbd1b0[tone] + sat + 4.

## 1. Sharpness (R+E)
- C+0x784 (0..8 = step −4..+4) → ImageTuning+0x1ee → cond+0x5e (E). HDR Tone (0x14) forces 4. Consumer: EdgeEnhancement
  calc 0x536e5864 (Tune 0x536e7348). Also read, not analysed: 0x536de778 (Interpolation), 0x536ea1e0/0x536ea9cc (ResizeEdge), 0x536ec26c.
- Still EE data 0x53dc7b60 (= 0x55018e38[0]). Sharpness gain table 0x53dc7eac = **[0, 32, 64, 96, 128, 160, 192, 224, 256]** (step −4..+4).
  Gain = 0 at −4 removes the tone-curve contribution entirely.
- Only the **tone** LUTs scale: regs+0x5168 (group 0) and +0x5968 (group 2), u16, 2 halves × 128.
  `lut[i] = clamp(((curve[i]·gain + 0x80) >> 8) + ((off·0x40 + 0x20) >> 6), 0, max)`. The **scale** LUTs (regs+0x4f68, +0x5768; u8, 2 × 256)
  are fixed at gain 128. Curves come from segment descriptors {id, off, nseg, segs*, max}, seg = {type, step, len}; interpreter in
  `ee_curve()` (bit-exact, E, 135 cases: sharpness 0..8 × 15 ISO indices).
- Group-0 tone curves change with ISO: 13 descriptors (IDs 1000…4096000 = ISO×10), switching at idx 36, 44, …, 124. ISO 100 segments
  {0,0,1}{0,16,1}{0,32,1}{0,48,1}{0,64,6}{0,32,1}{0,16,1}{0,−8,116}, max 511. Higher ISO widens the leading zero run to 6 and
  shortens the steep run (I: more coring at high ISO). Neutral ISO 100 g0 tone: 0,0,1,3,6,10,14,18,22,26,30,32,33,33,33,32,… (peak 33).
  Group-2 tone curves are ISO-independent. Brightness table 0x53dc57f4 is all 64 (no effect). Scalar EE registers do not change with sharpness or ISO (E).
- I: tone LUT = edge-amplitude → added-edge transfer (coring + gain); scale LUT = luminance-dependent edge weight.

## 2. Clarity (R)
- C+0x794 → ImageTuning+0x1f6, used by **no** ImageTuning tuner (E). Soft Monotone forces 1. DigitalFilterProcess::SetEffectParameter
  0x53503054 sets cfg+2 = −4..+4 (jump table 0x535030f4); effect 0x53680dbc → 0x5367c158(ctx, dst, src, level, work, &size).
- Pyramid up to 11 levels, dims `((d+3)>>1) & ~1` until ≤ 4. Gain per level, Q10, table 0x538f1fd4 (row = (step+4)·0x16):

| step | L0 | L1 | L2–L5 | L6 | L7 | L8–L10 |
|---|---|---|---|---|---|---|
| −4 | 1024 | 820 | 776 | 820 | 843 | 1024 |
| −3 | 1024 | 867 | 832 | 867 | 885 | 1024 |
| −2 | 1024 | 917 | 891 | 917 | 929 | 1024 |
| −1 | 1024 | 969 | 955 | 969 | 976 | 1024 |
| 0 | 1024 | 1024 | 1024 | 1024 | 1024 | 1024 |
| +1 | 1024 | 1082 | 1097 | 1082 | 1075 | 1024 |
| +2 | 1024 | 1144 | 1176 | 1144 | 1128 | 1024 |
| +3 | 1024 | 1209 | 1261 | 1209 | 1184 | 1024 |
| +4 | 1024 | 1278 | 1351 | 1278 | 1243 | 1024 |

  ≈ ×1.072/step on L2–L5, ×1.057 on L1/L6, ×1.05 on L7. I: Laplacian-band detail gains for bands ~2–128 px; finest band and
  coarsest three untouched. So Clarity = mid-frequency local contrast in the DigitalFilter engine; Sharpness = EE coring/gain in the ISP.

## 3. Creative Shading (−4..+4)
**Still (R):** SetEffectParameter: cfg+0 = 0x53c62914[C+0x793]; cfg+8 = A / C+0x7b8 with A by C+0x7b6 = 0:1.0, 1:0.9245, 2:0.95465, 3:0.78447
(I: aspect 3:2, 4:3, 16:9, 1:1 — the half-diagonal relative to 3:2). Routine 0x5367b540, corner strength Q12:

| step | −4 | −3 | −2 | −1 | 0 | +1 | +2 | +3 | +4 |
|---|---|---|---|---|---|---|---|---|---|
| Q12 | 0x400 | 0x5a8 | 0x800 | 0xb50 | skip | 0x1428 | 0x1966 | 0x2000 | 0x2850 |
| gain | 0.25 | 0.354 | 0.5 | 0.707 | 1 | 1.26 | 1.587 | 2.0 | 2.52 |

  = 2^(step/2) for negative, 2^(step/3) for positive steps (−2 EV … +1⅓ EV at the corner). r²max = ((w−1)f)² + ((h−1)f)²; the value goes into
  element 3 of a 4×4 Q12 mixing matrix (0x53675594), the normaliser (0xff000000/r²) into element 12. The per-pixel law runs in the engine
  (I: gain(ρ) = 1 + (k−1)·ρ², ρ = r/rmax; not verified).

**Live view XoY (R+E, bit-exact):** SetupShadingTable 0x536efbb4(xtab, ytab, W, H, level, 0, setting), from LiveViewProcess 0x5343bde8;
level = C+0x793, setting+0x8a = C+0x74e flag, +0xf2 = aspect, +0xf4 = f. Per axis, t = i/half (float32):
`v = base + trunc(s16·t·f·t·f·k)`, clamped 0..0x3ff, mirrored.
s16 (0x53efae88) = −511, −414, −299, −162, 0, 63, 133, 212, 301; base (0x53efd250) = 1023 (levels 0–3), 512 (4–8); level > 8 → flat 512.
k (y, x) literals 0x536efea4–ed8: aspect 0: neg 0.5766/1.2974, pos 0.6397/1.4394; aspect 1: 0.6942/1.5620, 0.7346/1.6529;
aspect 2: 0.6056/1.3626, 0.7270/1.6358; aspect 3: 1.0/2.25 (after an assert); flag=1: 0.4311/1.3626, 0.5176/1.6358 for any aspect.
Relative gain v(t)/v(0), 3:2, edge (t = 1) x · y = corner (I: separable product gain):

| step | x-edge | y-edge | corner |
|---|---|---|---|
| −4 | 0.353 | 0.713 | 0.252 |
| −2 | 0.622 | 0.832 | 0.517 |
| −1 | 0.795 | 0.909 | 0.723 |
| +1 | 1.176 | 1.078 | 1.268 |
| +2 | 1.373 | 1.166 | 1.601 |
| +4 | 1.846 | 1.375 | 2.538 |

Profile along each axis is quadratic in t (full profiles at 11 points in the JSON). The corners match the still k (0.25 / 2.52).

## 4. Peripheral Illumination Correction (partial)
- C+0x798 (ShadingCorrect; RAW-dev converter 0x53289570) → cond+0x56 (0x536dc554). It changes **no** ImageTuning register (E).
  Readers: 0x536ea198 (ResizeEdge area), LensVignettingCorrection 0x5370ac20 (via 0x5370b71c) and 0x5370c8a0.
- Lens tables, selector 0x5370cf08; ProjectType 0 uses set B (R): radii 0x53fd632c (u32 0,100,…,14400; 145; I: µm, half-diagonal ≈ 14.1 mm);
  curve 0x53fd6688 (Q12, 4096 → 4237, rising); curve 0x53fd5c70 (Q12, 4096 → 3744, falling); 0x53f41d7c (Q12, interleaved pairs, 4096 → 4843
  over 1024 pairs); 0x53f57c2c (Q12 pairs, U-shaped rows, 6398 at the ends, ~4900 in the middle; I: 2-D gain grid); 0x53fc05d4 (pairs 4439/4358 …); count 0x55038c78 = 143.
- LV gain map 0x5370d0f8 interpolates 8c88 and 8c80 over the 8c8c radii with a weight from an Av-like float (C+0x38ce8 × 8), times 8c7c,
  radius from 0x53709f70 (octagonal approximation, 0xb50 ≈ √2). I: 8c88/8c80 are the two aperture end-points (or two colour channels) of a
  radial gain; the magnitudes (+3 %, −9 %) look like colour shading rather than the main falloff. **Not decoded to gain(r) per aperture.**

## 5. High-ISO NR
**Mode (R+E, bit-exact over all indices):** C+0x7c3; RAW-dev 0x53289744 maps menu options 1..5 → 0,1,2,3,5. Resolver 0x536ee4f8:
mode 0 → Auto 0x536ee228, mode 4 → Custom 0x536ede50, others pass through. I: 0 Auto, 1 Low, 2 Medium, 3 High, 4 Custom, 5 Off.
- Auto: ISO ≤ 2500 → 5 (Off), ISO 3200–40000 → 1 (Low), ISO 51200–819200 → 2 (Medium).
- Custom: byte C+0x7c4+band, band 0 = below ISO 100, band k = ISO 100·2^(k−1) … (band 14 = 819200); value 0/1/2 → 1/2/3 (0x53efae7c), ≥ 3 → 5.
- The NR level feeds the PPU NR / CNR demand path (0x536ee588 spec builder; 0x536ee51c reads cond+0x34 tables by [level−1] and ISO, tests ISO ≥ 12800 / ≥ 819200).
  Neither C+0x7c3 nor the ImageTuning Suppress tables depend on the level: the four level copies of 0x53ddddd0/0x53ddde0c are identical (R).

**ImageTuning NR (does not depend on the NR setting):**
- LumaNr (calc 0x536e44d0, writer 0x536e4518): record index = ISO idx + cond+0x48 + cond+0x4a − 16 (= ISO idx for a neutral look);
  24-byte records 0x53dc47d8 (R). Only field 1 varies: 4 (idx < 84, below nominal ISO 10000), 3 (84–91), 2 (92–99, from 20000), 1 (100–107, from 40000), 0 (idx ≥ 108, ISO ≥ 80000).
  Register byte regs+0x11c0 = f0 | f1 << 4 (E). Other fields constant: 2, ·, 8, 4, 0, 0, −16, −16, 0, 0, 256, 512, 768.
  I: f1 is an edge/detail-preservation level that falls as ISO rises; the 256/512/768 triple is a 3-knot threshold curve.
- ColorLpf (calc 0x536e4e44, writer 0x536e4e94): index = ISO + 0x48 + 0x4a + 0x4e − 0x18, but all 144 records are identical (R):
  enable 1, 9-tap u16 coefficients [12, 11, 10, 11, 10, 10, 10, 10, 10] (9-bit fields). I: fixed chroma low-pass, ISO-independent for stills.
- Suppress (0x536eb2b0, cond+0x34 = 0x53ddddd0 still): per-ISO 24-byte records; arrays 1 and 2 hold five groups of 4 bytes that grow with ISO,
  e.g. array 1 (neutral look, index = ISO idx): ISO 100–200 [4,4,3,2], 800 [8,8,6,4], 3200 [16,16,12,8], 12800 [24,24,19,14],
  51200 [44,44,39,35], 204800 [60,60,57,54]; array 2 is the same up to 12800, then [32,32,28,25] at 51200 and [36,36,34,32] at 204800.
  Steps at idx 36, 44, …, 108. I: chroma-noise suppression strengths. (The ISO-dependent 32 bytes at regs+0x5e68/0x5f08 are written here.)
- Reduce (0x536eb000, cond+0x40 = 0x53dddc50): record switches once at idx 96 (ISO 25600). I: low-light coarse chroma reduction.

**PPU NR records (R, meaning I):** PPUNRTuning 0x536ed880…, from CaptureControlService 0x53642b40 (0x536edbbc, 0x536ed928).
Per-level pointer tables 0x550375ac…fc; level j, sub 0/1: 20-byte records by ISO idx. Level 0: enable from idx 36, strength bytes 8–11 rise
2 per index from 1 to 32 (idx 36–52), u16 fields 12–17 double each stop from idx 52 (4, 8, …, 512, 1023 at idx 116).
Level 1: strength rises 1 per index to 19. Levels 2 and 3: enable 0, strength 19 and 32 fixed. Which menu level selects which table is not established.

## 6. Grain (R+E)
- 0x5367ad3c(…, level = cfg+4): scale = **0x100 for level 1, 0x80 for 2, 0x40 for 3** (0x5367ae28–ae3c). The earlier doc's names
  (High = 0x100, Mid = 0x80, Low = 0x40) put menu option 1 = High; this byte-to-name mapping is not verified here.
- Curves (256 × s16): up 0x538f19d4 (3, 37, 72, 111, 154, 193, 205, 229 at i = 0, 32, …, 224; 258 at 255), down 0x538f1bd4 (−3, 27, 56, 81, 102,
  127, 179, 219; 252), S 0x538f1dd4 (0, 81, 109, 120, 128, 136, 147, 175; 255). Two LUTs (up and down; E, bit-exact):
  `lut[i] = i + t[0] + (((t[i] − i − t[0]) · scale) >> 8)` (stored u16; down[0] = −3). The S curve is copied but used later (not traced).
- Noise: 0x536789f0(obj, 2) and (obj, 3), each sized by 0x53678b7c(64, 64); 0x53679180(0xa0d0) object configured by six vcalls (+0x34…+0x48, arg 8);
  0x5368c3d8(8) sized 64 × 64 with range 0…255 (0x5368c6b8). I: two 64 × 64 noise tiles (types 2/3), an 8-tap filter stage, then blend.

## Unknowns
- PIC gain(r) per aperture (0x5370d0f8 weight formula, role of 8c84/8c74 grids); still-path PIC (0x5370ac20) not run.
- Still shading per-pixel law (engine side); live view XoY is exact.
- Which PPU NR / CNR table each NR level selects; the CNR service 0x5364f8b0 was not opened.
- Grain menu-name mapping; noise tile generator, filter taps and the S-curve use.
- Sharpness readers outside EE (Interpolation, ResizeEdge, 0x536ec26c).
