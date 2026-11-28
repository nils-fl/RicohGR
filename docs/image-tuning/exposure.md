# GR IIIx 1.60: X, Highlight / Shadow Correction, RAW-development EV (offline, read-only)

> Later passes supersede parts of this note:
> - §4 HDR Tone strength: found. It is the last op's blend weight in the DigitalFilter engine
>   (`digitalfilter.md` §1).
> - §7, the per-ISO table at param+0x30 and the "JPEG darker at high ISO" question: `iso.md` §1
>   (one record for every ISO; the darkening was the DNG levels, not the camera).
> - Retro's ToneControl words: `looks-3.md` §1.

Labels: **Read** = code or data at the address given; **Emulated** = the real function was run in unicorn
and matched the Python model bit for bit; **Inferred** = interpretation. RTOS VAs, base 0x53000000 @ file
0x10870 in `work/fwdc243b-v160.decoded.bin`. `C` = capture-info block `[input+0x82d0]` (the same struct the
WB doc calls `S`). `param` = ImageTuning condition struct built by 0x536dc0f4.

Script: `tools/imaging/exposure/fw_exposure.py` (output `work/imaging/fw-exposure.json`; needs GRLab next to RicohGR for the photo checks). It checks the instruction signatures, emulates 0x536fe778 (400 random
cases), 0x536e93ac (16) and 0x536e9558 (168, incl. Auto with synthetic block statistics), and checks tag 0x0406
in 22 JPEGs and the HC levels in 6 DNG pairs. Output `fw-exposure.json`. All checks pass.

## 1. X (C+0x38ad0) is not Highlight Correction: it is a clip normalisation

- Writer (Read, Emulated): **0x536fe778**, called from the still WB path 0x5370074c (0x53700afc, 0x53700d8c)
  after the WB shift. Not RAW-dev specific.
  - Live capture (C+0xad9 == 0): clip level **E** = 8192·clip/(2^bits−1), where clip = ((2^bits−2 − max black
    (s16 C+0xb00..b06) − round(max(C+0xa84..a90)/1000)) · max gain(C+0xaa4..ab0) >> 13) − C+0xadc, limited by
    max offset (s16 C+0xab4..ac0); bits = C+0xa62. Stored at C+0x38ab0 (+0x38ab4 = clip). With arg r2 ≠ 0,
    E never rises above the previous value. Field meanings are Inferred (black/offset/gain); the arithmetic
    is Emulated.
  - RAW development (C+0xad9 ≠ 0): E is taken as stored in C+0x38ab0 (restored with the capture info; source
    Inferred), not recomputed.
  - Both: **X = 2^46 / (E · ming · mint)** with three truncating divides (0x4000000/E, <<8 /ming, <<12 /mint);
    ming = min(R, Gr, Gb, B, 256) of the WB gains C+0x2ebb0 (1/256); mint = min(4096, entries of the two
    143-entry shading-gain tables `[0x55038c88]`, `[0x55038c80]`, count `[0x55038c78]`; filled by
    LensVignettingCorrection 0x5370cf08). E = 8192, ming = 256, mint = 4096 → X = 0x2000.
  - The WB gains go to the hardware as g·X >> 13, clipped to 0x7ff (C+0x2ebb8..be).
- So X/0x2000 is a digital pre-gain that puts the clip point of the least-amplified channel at full scale.
  The tone builder scales its anchor W by the same X (tone.md §2), so **tone below clip does not change with X**
  (Inferred from the two Read formulas). X varies with WB, shading/vignetting correction and black/white level.
  For a renderer: ignore X (use X = 0x2000) unless you model highlight clipping.
- **C+0x71a88 is the LV/movie copy, not RAW development** (Read): written by 0x536fea8c (from the LV WB path
  0x5370284c; E at C+0x71a68, gains C+0x672a0 → C+0x672a8) and selected in 0x536dc660 when input+0x82ac ≠ 0,
  the same flag that selects the second parameter block C+0x71248. This corrects tone.md §1/§4.

## 2. Highlight Correction (Read unless marked)

| step | where |
|---|---|
| UI | user byte +0x4d0 (0x532528b0); "Auto"=0, "On"=1, "Off"=2 (0x533076e0). CommonProperty **+0x7c0**, prop **0xda** (0x5354ca1c, setter 0x5355a8e4) |
| decision | 0x5346f198 (Read; meanings Inferred): Off → 0. On → 1 if two AE values compare within limits (0x53491100()+8 ≤ 0x534917e8(), or 0x534919b4() ≥ that value; Inferred ISO range). Auto → 1 if any float ≥ 2.5 in a 52×52 block map ([AE+0x14b0]+0x618, rows 0x100 apart; Inferred: blocks over a highlight threshold), then the same range test, an ISO-step test, and never for scene codes +0x50d ∈ {0xc, 0x17} or mode 3…5 of 0x53491e3c(). Result → AE obj +0xc9 (0x53491540) → **C+0xb7e** (0x53483b98) |
| RAW dev | C+0xb7e from the file's maker note (ExtractHighlightCorrect 0x535ee714); no HC item in the RAW-dev menu |
| param | param+0x53 = C+0xb7e (still) / (C'+0x7c0 == 1) (LV) (0x536dc594); param+0x4c = 16 vs 8 (0x536dd3f8; consumer unknown); param+0x30 → per-ISO 26-byte record table 0x53dce748 instead of 0x53dcd8a4 (read 0x536e73d0, EdgeEnhancement region; meaning unknown) |

What it does:
- **Sensor gain one stop lower** (DNG data, Read): with HC on at ISO N the DNG has the black level of ISO N/2
  (and white level within a few LSB), BaselineExposure +1.00 EV vs HC off; shutter and aperture are unchanged
  (late-corr / outside-corr pairs at ISO 200, monitor-hc200…6400 vs iso100…3200). So **the renderer's drEv is
  +1 EV**: the raw data is one stop darker.
- **ToneControl** (R2Y, 0x536e9558) gets shift = 1 (Emulated):
  - HW gain table = shadow table × WHC/4096; **WHC @0x53dc1488** (1024 × Q12, index = 10-bit luma):
    2.0 for index < 128, linear down to 1.0 at index 959, 1.0 above. So +1 EV below 1/8 of full scale,
    rolling off to 0 EV near white.
  - the scene histogram for Auto Shadow uses luma << 1, and the shadow table is squeezed into 128 entries
    (pairs averaged) because the data is one stop lower.
- **Not** in X or the base tone curve: 0x536dc0f4 passes X unchanged, the curve builder never sees HC (Read).
- JPEG check (Read data): HC on vs off at the same exposure keeps the 5…75 % luma percentiles (±0.6/255) and
  lowers the top ones (outside-corr p99 214.7 → 208.0): consistent with ×2 then roll-off.

## 3. Shadow Correction (Read; Emulated where noted)

- UI: user byte +0x4d2 (0x5325295c): "Auto"=0, "Low"=1, "Mid"=2, "High"=3, "Off"=4 (0x53307794). CommonProperty
  **+0x7c1**, prop 0xdb (0x5354ca50) → param+0x54 (0x536dc570).
- Path: **ToneControlTuning** (ImageTuning member +0x180, Set 0x536e9d1c → 0x536e9bd8 → core 0x536e9558,
  table 0x536e93ac, registers 0x536e91a8). **Not LTM**: no LTM code reads any setting (§5).
- Strength (Emulated): `s = (min(A, T_ISO[min(p44,96)]) · T_LVL[T_SC[sc]]) >> 11`, A = 0x800 for manual.
  T_SC @0x53dc2164 = [4,1,2,3] (Auto, Low, Mid, High; Off → 0), T_LVL @0x53dc22d8 = [0,256,512,1024,256].

  | setting | s (low ISO) | level added to param+0x48 |
  |---|---|---|
  | Off | 0 | 0 |
  | Low | 256 | 1 |
  | Mid | 512 | 2 |
  | High | 1024 | 4 |
  | Auto | ≤ 256 (scene) | 0–1 |

- param+0x48 starts as 2·Key + (SH − 4 + 2·(4 − Contrast))/4 (step bytes, 0x536dd3a8–0x536dd3e8) and ToneControl
  adds the level above (0x536e9cec); its consumer is not traced.
- ISO fade: p44 = round(8·Sv) − 8, clamped 21…143 (0x536dd2ec–0x536dd338); Sv = float CommonProperty +0x4c4
  → C+0xb68 (Inferred APEX Sv; then ISO 100 → 32, ISO 6400 → 80). T_ISO @0x53dc22f4 = 2048 up to p44 80, then
  1712, 1400, 1112, 848, 608, 384, 184 at 81…87, 0 from 88. With the Inferred Sv scale: full strength to
  ISO 6400, none from ISO 12800.
- Gain table (Emulated): `g[i] = 1 + (BASEG[i] − 1)·s/1024` for i < 256, 1.0 for 256…1023 (Q12, trunc toward 0).
  **BASEG @0x53dc1f5c** (256 × Q12): 8160 at 0 (×1.99), 6432 at 32, 5116 at 64, 4384 at 96, 4108 at 128,
  4096 from 131. So High ≈ +1 EV at black, fading out by luma index 131/1024 (≈ 1/8 of full scale); Mid half,
  Low a quarter of the gain−1.
- Hardware (registers image +0x1080..+0x10da plus the 1024-entry table copied to +0x1568, Read): RGB→Y weights
  77/150/29 (struct 0x53ddda60), four 15-bit 0x1000 gains, 12-bit clip 0..0xfff, four 10-bit offsets from the
  style record (non-zero only for Retro). **Inferred**: a global luma-indexed RGB gain (ratio-preserving
  shadow lift), applied on linear data before the gamma table. No radius or blur parameter is set here.
- Auto (Emulated with the statistics fill 0x536c2a30 stubbed): 512-bin histogram of block luma (C+0x24b98,
  N = C+0xb80·C+0xb82, values << HC shift); p1 = first bin whose cumulative count exceeds N/100 (none in
  0…127 → off); A = max(0, 2048 − 24·p1); dark = blocks ≤ 31; dark < 0.7N → A & ~7; 0.7N…0.9N →
  A·5·(0.9N − dark)/N; > 0.9N → 0; C+0x6c0 ∈ {1,2} disables. Then s = min(A, T_ISO)·256 >> 11, so Auto is at
  most Low. LV averages the last five values (0x5536da9c).
- **Tag 0x0406** (ShadowAdjustmentToneForTag, Read + JPEG): for Auto it is the applied pre-HC table >> 5, each
  entry ×4 (4096 × u8, 128 = 1.0). For **Off/Low/Mid/High it is a constant**: 0x53dc1c88 (0x2d4 bytes, rest
  0x80), or 0x53dc216c (0x16a bytes) when HC is active; both equal the Mid (s = 512) table within 1 LSB. All 22
  late-/outside-corr JPEGs match (Off/Low/Mid/High identical; HC-on shots carry the HC constant; the two Auto
  shots carry the identity = Auto chose s = 0). So the tag does not tell Low/Mid/High apart; the maker-note
  ShadowCorrection value does (1 1 / 1 2 / 1 3, Auto 2 4).
- JPEG check (late-corr, outside-corr): 5th-percentile luma 40.3 → 44.4 / 49.0 / 57.5 (Low/Mid/High) and
  23.9 → 27.6 / 31.3 / 38.5, medians unchanged: shadows only, as the tables say.

## 4. HDR Tone strength (partial)

- C+0x796 (HDR strength) → ImageTuning +0x1fa, C+0x788 (HDR colour tone) → +0x1f0 (0x536dbea4, Read); the
  look's tone steps are forced neutral (tone.md). **No ImageTuning tuner reads +0x1fa** (Read: only the copy and
  reset code touch it), and SC/HC tag tables are unchanged for strength 1 vs 3 (R0007214/215).
- Candidate: the software routine 0x53680088 ("[HdrTone]Illegal param." 0x53d573d8) switches on a mode 0…3 →
  block parameter 0/4/8/16 and builds image pyramids; its caller 0x53680dc0 has no static reference. Link to the
  strength byte not established (Inferred at most).

## 5. LTM

- src/LtmService.cpp, LtmServiceFactory, LtmDriverFactory (0x53792e90–0x53793e14, Read): constructors (from
  ImageFactory 0x537336a8…), clock/pipe bookkeeping (m_LtmService_Pipe1/2/All, m_LtmDriver_Pipe1/2/3), interrupt
  driver (REG_LTM_P{1,2,3}_{R,M,L}INT), units LtmRbkUnit / LtmMapUnit / LtmLtmUnit. No tuning values and no
  reads of CommonProperty or capture-info settings.
- **Inferred** hardware: RBK = reduced (block) image, MAP = gain-map build, LTM = apply map — a local tone
  mapper whose parameters are written elsewhere (vendor register macros), plausibly used by HDR Tone / Clarity.
  Highlight and Shadow Correction do not use it.

## 6. RAW development (Read)

- Same tuning path: no RAW-dev test in the per-capture driver 0x536dd520, the condition builder 0x536dc0f4, the
  pre-pass 0x536dd270 or the tuners except ToneControl (C+0xad9 only passed to the Auto statistics function).
  RawImageTuning (member +0x188) runs for every capture.
- Differences:
  - **EV ("Sensitivity" row, 0x532a9c20)**: 7 values +1, +⅔, +⅓, 0, −⅓, −⅔, −1 (0x53b5af44) → model +0x390
    (0x53283698) → CommonProperty float **+0x6d4** (prop 0x87, 0x5355637c) → C+0x6d4. When input+0x82b1 ≠ 0:
    idx = trunc(EV·10) + 10 → byte table 0x53dbd20c → **param+0x58 → ColorMatrix gain** T @0x53dc140c (128 = 1.0;
    colour.md §2: M3 = M2·g/4096). So it is a **linear gain in the colour matrix, before the tone curve**, not X
    and not Key:

    | UI EV | +1 | +⅔ | +⅓ | 0 | −⅓ | −⅔ | −1 |
    |---|---|---|---|---|---|---|---|
    | gain (Q7) | 256 | 198 | 166 | 128 | 99 | 83 | 64 |
    | EV applied | +1.00 | +0.63 | +0.38 | 0 | −0.37 | −0.63 | −1.00 |

    The same table byte (default 8) also goes to param+0x4a and into ImageTuning +0x19c = p44 + 2·(Key−4) +
    (byte − 8) (0x536dd374–0x536dd3a0; Inferred: an effective gain index for NR; consumers not traced).
    Gating flag input+0x82b1 = RAW development with EV (Inferred).
  - X: E from C+0x38ab0 instead of recomputed (§1); WB adjust gains from file metadata (white-balance.md).
  - HC state from the file (C+0xb7e, §2); Shadow Correction, shading, NR, colour space, image control, WB,
    aspect ratio come from the RAW-dev model (ConvertToRawDevelopmentModel*, 0x53288994…0x53289efc).

## 7. Unknown

- Units of E's inputs (C+0xa84.. /1000, C+0xab4.., C+0xb00..), and where C+0x38ab0 comes from in RAW dev.
- Consumers of param+0x48 (+ SC level), +0x4a, +0x4c and the per-ISO table at param+0x30.
- Order of ToneControl vs the gamma table in hardware, and whether its luma is local (no radius seen).
- Exact Sv scale for p44 (APEX assumed); HC Auto threshold units; HDR Tone strength path; LTM parameters.
