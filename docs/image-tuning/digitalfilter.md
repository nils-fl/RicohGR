# GR IIIx fw 1.60: DigitalFilter effects (HDR Tone, Creative Shading, Clarity, Grain)

Image `work/fwdc243b-v160.decoded.bin`, RTOS base 0x53000000 at file 0x10870, `.data` 0x5407b540 → 0x55000000 (0x3a080).
Labels: **R** = read from bytes/code, **E** = confirmed in unicorn, **I** = inferred. `cfg` = the DigitalFilter config block that
SetEffectParameter (0x53503054) fills: +0 shading step, +2 clarity step, +4 grain level, +6 HDR strength, +8 float f (shading radius).
All values here are firmware constants; no per-unit calibration is included. This note goes deeper than spatial.md §2, §3 and §6 and
corrects its grain guess (there are no 64 × 64 noise tiles).

`tools/imaging/digitalfilter/fw_digitalfilter.py` (reuses `../spatial/emu.py`; output `work/imaging/fw-digitalfilter.json`) runs the
effect chain 0x53680dc0 in unicorn for every setting and runs 18 checks (all pass, ~75 s). The JSON holds every table, setter argument and GPC program.

## Engine and harness (R+E)
- All four effects build graphs for the Retouch/IIP hardware: units Loader, Lut, Affine, Blend, Csc, Gpc, Spf, Store (RTTI vtables
  0x53d5777c, 0x53d577cc, 0x53d56d3c, 0x53d575e4, 0x53d57654, 0x53d576b4, 0x53d57d5c, 0x53d57d9c). A graph is wired with `img>>` 0x5376be78,
  `>>` 0x5376bec8 / `>>port` 0x5376be80, `>>img` 0x5376bf58, then run by Execute 0x5368a74c (HDR, Clarity) or 0x5376cd10 (Shading, Grain).
- The harness stubs both runners and records each unit's setter calls and register packet. The pixel maths runs in the hardware and
  cannot be emulated. The firmware's own GPC printer 0x536778ac turns a Gpc packet into formulas (all four configs are printed when
  1s are written at fp−0x17c, address 0x53677b84). The register names come from Dump() strings at 0x54030c34–0x54034600; the Dump code is absent.
- Fixed-point conventions (I, consistent across all four effects): Csc matrices are Q12 (mode 0x32 is Q10). Blend port weights are Q8.
  Spf taps are normalised by their sum. Affine `scale` is Q16 (0x20000 = ×2) and its offset is Q16 pixels.
- To emulate, stub the clock 0x536afbe4: it reads the RTC (0x53050c30), which faults in unicorn.

## 1. HDR Tone (cfg+6 = 0..3)
**Dispatch (R+E):** the strength (C+0x796) is mapped to cfg+6 by jump table 0x53503188 (0..3 → 0..3). It then runs
0x53680088(ctx, dst, src, mode, work, &size). Mode jump table 0x536800fc: mode 0 builds nothing, modes 1/2/3 store s = 4/8/16 at fp−0x724.
s is used only by the final op. With strengths 1, 2 and 3, all 67 hardware ops carry identical packets except the last (E).

**Structure (R: op routines; E: arguments; I: maths).** Every op ends in Store clip ±8191 (s14).

| op | routine | what it does |
|---|---|---|
| reduce | 0x5367df04 | 2×2 reduction of Y to G0 at half size (3000 × 2000 for 6000 × 4000); GPC pair, Store ±8191 |
| pyramid | 0x5367e30c | G_{L+1} = Affine ×2 (scale 0x20000, offset 0.5 px) of G_L; 11 reductions, dims `((d+3)>>1)&~1`: 3000×2000 … 4×2, 2×2 |
| smooth | 0x5367ebbc | S_L = Spf 3×3 [4 28 4; 28 128 28; 4 28 4]/256 of G_L |
| upsample | 0x5367e6dc | up2 = Affine ×0.5 with offset ∓0.25 px, then a GPC that splits into two planes (clip −32..31 in p0, rest in p3; I: v = 256·hi + lo) |
| band | 0x5367eef4 | (G_L, S_L, up2(G_{L+1}), g, n, LUT) → B_L, below |
| collapse | 0x5367f654 | R_L = A(up2(R_{L+1})) + B_L, from R_11 = G_11 (same Spf → Csc 0x22 → Blend p0 = p1 = [256,0,0,0]) |
| final | 0x5367fba4 | Blend: port0 = input image [256,256,256,0], port1 = up2(R0) (Affine clip −4096..4095) [s,0,0,0]; Store clip 0..255 |

**Band op (E: packets; I: formula):**
1. Csc mode 0 with row 0 = [0, g, n, 0] gives C = (g·G + n·S)/4096; rows 1 and 2 pass S.
2. Spf mode 0x1b20, two banks. D0 = [768 1024 768; 1024 2048 1024; …] with [256 512 512 512 256 512 512 512 768].
   D1 = [12 16 12; 16 32 16; 12 16 12] with [4 8 8 8 4 8 8 8 12]. I: a 3×3 blur [3 4 3; 4 8 4; 3 4 3]/36 plus an edge-adaptive set.
3. Csc mode 0x22, rows 1 and 2 = [1024, 256, 0, 0], gives A.
4. Blend: port0 [0, −256, 256, 0], port1 [256, 256, −256, 0].
5. Lut on channels B and C: CTL (1, 11, 3, 1), precal clip 0..2040, 256 entries (I: index |d|/8).
6. Csc mode 3 with row 0 = [4096, 4096, −4096, 0].

Reconstruction model, I:

`B_L = (g·G_L + n·S_L)/4096 + sgn(S_L − A_L)·T(|S_L − A_L|/8)`, with `A_L = blur3(up2(G_{L+1}))`

`Y' = clip(Y + s·up2(R0)/256)`

Self-check (in the script): with g + n = 0 and T = identity, R0 = G0 exactly. Chroma is not touched.

Per-level parameters (E; strength-independent):

| level | size | g (Q12) | n (Q12) | LUT |
|---|---|---|---|---|
| 0 | 3000×2000 | 809 | −4915 | T0 |
| 1 | 1500×1000 | 4915 | −4915 | T0 |
| 2–4 | 750 … 188 | 4915 | −4915 | T1 |
| 5–6 | 94×64, 48×32 | 4096 | −4096 | T1 |
| 7–10 | 24×16 … 4×2 | 4096 | −4096 | T2 |

What the parameters do (I):
- Level 0: C = 0.198·G − 1.2·S (g + n = −4106), so the finest band carries mostly −S plus the detail term.
- Levels 1–4: C = 1.2·(G − S) (unsharp gain 1.2). Levels 5–10: C = G − S.

LUTs (R), 256 × s16, copied to the stack per call (E, byte-equal):
- T0 0x538f209c: 0, 31, 207, 274, 276 … 288 at i = 36, then rising to 1166 at 255.
- T1 0x538f229c: as T0, but i = 1, 2 are 24 and 198.
- T2 0x538f249c: 0, 2, 5, 8 … 89 at 32 (≈ 2.8/step), then ≈ 1.43/step to 408.

  With identity = 8i, T0 and T1 lie above identity below i = 36 and below it after: small detail is amplified, large edges are compressed.
  T2 compresses at every amplitude (I: tone compression on the coarse levels = the "HDR" local tone mapping).
  For 8-bit Y the pyramid is ×8 (2040 = 255·8, I), so ΔY = (s/32)·(R0/8 − Y): Low 1/8, Mid 1/4, High 1/2 of the processed-minus-original difference.

**Not decoded (hardware):** the exact Spf 0x1b20 semantics, the GPC element shifts and the hi/lo plane split. The model above is therefore a structural reimplementation, not bit-exact.

## 2. Creative Shading (cfg+0 = −4..+4, cfg+8 = f)
Routine 0x5367b540. Step 0 builds nothing (E).

**Corner gain k (E, matches spatial.md):** Csc element 3, Q12 (Store.c5f0 receives the same value).

| step | −4 | −3 | −2 | −1 | +1 | +2 | +3 | +4 |
|---|---|---|---|---|---|---|---|---|
| k | 1024 | 1448 | 2048 | 2896 | 5160 | 6502 | 8192 | 10320 |

k = 4096·2^(step/2) for step < 0 and 4096·2^(step/3) for step > 0.

**Radius (R+E):**
1. A 128 × 2 u16 ramp is built in work memory: row 0 = |u − 64|·256, row 1 = |u − 64|.
2. Three Affine channels map image pixels onto it (R: offsets; E for 9 size/f cases):
   - x: offset `(0x4000 − W + 1)<<8`, step 512.
   - y: offset `(0x4000 − H + 1)<<8`.
   - a third channel at `(0x3f80 − H + 1)<<8` on row 1, clip 255.
   This makes channel x = |2x − (W−1)| and channel y = |2y − (H−1)|.
3. The GPC computes `GPC0 = (x² + y²) >> sh`, rounded (firmware printer: `MUL(Reg1,Reg1)+MUL(Reg2+4,Reg2+4) >>14R`).
4. The firmware computes r² = ((H−1)f)² + ((W−1)f)² in float32 and picks N and sh by its bit length b:

   | b | N | sh (GPC word) |
   |---|---|---|
   | > 23 | 0xff000000/(r²>>2) | 14 (0xec0) |
   | 22–23 | 0xff000000/r² | 12 (0xcc0) |
   | 18–21 | 0x0ff00000/r² | 8 (0x8c0) |
   | ≤ 17 | 0x00ff0000/r² | 4 (0x4c0) |

   N goes into Csc element 12 (row 3 = [N, 0, 0, 0], clip 0..255). In every bin this gives
   **α = min(255, 255·ρ²)** with ρ² = ((2x−W+1)² + (2y−H+1)²)/(((W−1)f)² + ((H−1)f)²) (E: α(r_max) = 254–255 for all cases).
   Example: 6000 × 4000, f = 1 → N = 329. f = 0.5 → 1316 and f = 2 → 82, so the radius is f × half-diagonal; f comes from the aspect (spatial.md §3).

**Per-pixel law (I):**
- Csc mode 1: row 0 = [0, 0, 0, k] → min(255, k·Y/4096). Rows 1 and 2 are identity on chroma (clip −256..255). Row 3 gives α.
- Blend (ctor mode 0, no port weights, I: alpha mode) and Store: `Y' = Y + (α/255)·(min(255, k·Y) − Y)`.
- That is, gain(ρ) = 1 + (k − 1)·min(ρ², 1), quadratic in ρ, saturating at the f-ellipse.
- It is not exp(c·step·ρ²): at the corner, +4 gives ×2.52, not e^1.98.
- The other GPC terms are unexplained: GPC1 = P1D1 − P1D2·R0 with R0 = −256, PRECAL offset 384 on P0D1/D2, Store.c5f0(0,1,1,0,k) and Store.c71c(128,255,255,0,0). They may handle chroma or headroom; this is not verified.

## 3. Clarity (cfg+2 = −4..+4)
Routine 0x5367c158 (E: full graph for ±1..±4).

**Pyramid:**
1. The image goes through Affine identity and Csc 0x22 (identity Q12) to s16 G0. I: G0 = 16·Y, consistent with the last step.
2. Reduce: Affine ×2, offset +0.5 px. The offset sign flips per axis when a dimension was padded, e.g. −0.5 at 376 wide.
   Dims `((d+3)>>1)&~1`; for 6000 × 4000, 9 bands down to 12 × 8. Store clip ±8191.
3. Band: Affine ×0.5 (offset −0.25 px) of G_{L+1} into Blend port0 (−256) against G_L via Affine identity into port1 (+256). Then Csc
   mode 0x32 (Q10), gain on channel 0 only (chroma 1024): `D'_L = (gain_L/1024)·(G_L − up2(G_{L+1}))`.
4. Collapse: R = up2(R_{L+1}) + D'_L (Blend 256/256), from the coarsest level up.
5. Final: Blend port0 (input) 0, port1 (R0) 16 → `out = clip(R0/16, 0, 255)`.

I: the Affine resampler at exactly ×2 with a 0.5 px offset is a 2 × 2 box. The ×0.5 upsample is bilinear. There is no Spf in Clarity.

Gains (E = table 0x538f1fd4, row (step+4)·11 s16, first 9 entries used at 6000 × 4000):

| step | L0 | L1 | L2–L5 | L6 | L7 | L8 |
|---|---|---|---|---|---|---|
| −4 | 1024 | 820 | 776 | 820 | 843 | 1024 |
| −1 | 1024 | 969 | 955 | 969 | 976 | 1024 |
| +1 | 1024 | 1082 | 1097 | 1082 | 1075 | 1024 |
| +4 | 1024 | 1278 | 1351 | 1278 | 1243 | 1024 |

(L0 = full-resolution band, untouched; the full table is in spatial.md §2.)

## 4. Grain (cfg+4 = 1..3)
Routine 0x5367ad3c.

**Noise (R+E, bit-exact for 4 seeds):** 0x5368a92c(buf, n) fills **((W+15)&~15)·H bytes**: one uniform byte per pixel, for the whole frame. There is no tile and no filter.
- Seed: the RTC is read by 0x536afbe4, and its low 32 bits go to srand (0x53140dd8), so the noise **differs on every shot**.
- rand (0x53140df4): 64-bit LCG, state = state·0x5851f42d4c957f2d + 1, out = (state >> 32) & 0x7fffffff.
- Eight calls make four words, w = (r1 & 0xffff) | r2 << 16. These overwrite the classic xorshift constants 123456789 … that were loaded first.
- NEON xorshift128: four lanes, lane j starts from the state rotated by j. Output per 16 bytes is each lane's w; then t = x ^ x<<11,
  w' = w ^ w>>19 ^ t ^ t>>8.
- Statistics: mean 127.4, sd 73.9 (≈ 255/√12).

**Graph (R: wiring; E: tables):**
- Loader type 2 (image, Y/C) → Lut 0x53679180(0xa0d0) → Blend (mode 0) port0 → Store clip 0..255.
- Loader type 3 (noise plane p3) → the Lut's second input → Blend port1.
- The six Lut tables in the run descriptor (+0x5c … +0x70) are (hi, S, hi, S, lo, lo).
  - `hi[i] = i + up[0] + (((up[i] − i − up[0])·sc) >> 8)`, and lo the same from `down`.
  - sc = 256 / 128 / 64 for cfg 1 / 2 / 3.
  - up 0x538f19d4 = i + A(i), down 0x538f1bd4 = i − A(i). A peaks at 33 near i = 160 and is 3–4 at the ends.
  - S 0x538f1dd4 is an inverse S through (128, 128) with slope ≈ 0.25 there.

**Law (I):** `Y' = lo[Y] + (hi[Y] − lo[Y])·n/255`, i.e. Y + (sc/256)·A(Y)·(2n/255 − 1), uniform white noise with amplitude ±A(Y).
S is applied on the second channel pair. I: chroma, pulled toward 128, gives the desaturated "grainy" look.
Two things are not decoded: the Blend mode-0 maths and the Lut channel routing (A–F → Y/Cb/Cr).

## Unknowns
- HDR: Spf mode 0x1b20 (adaptive bank selection), the GPC hi/lo split and the exact fixed-point scaling. Bit-exact output needs hardware captures.
- Shading: the role of GPC1, the PRECAL offset 384, Store.c5f0/c71c and how chroma is treated. The Blend alpha mode is inferred.
- Grain: the Blend mode-0 formula, which Lut channel gets S, and the cfg value → menu name mapping.
- Clarity: the scaling into the pyramid (16·Y inferred from the final 16/256 weight).
