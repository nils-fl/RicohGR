# GR IIIx fw 1.60: how white balance becomes channel gains

Read = seen in code or data at the address given. Inferred = my interpretation. All addresses are RTOS
VAs (base 0x53000000, file offset 0x10870) in `work/fwdc243b-v160.decoded.bin`. Script: `tools/imaging/wb/fw_wb.py`
(reads the tables, runs the real functions in unicorn, and optionally checks DNGs). Output: `work/imaging/fw-wb.json`; `--dng-list` takes paths relative to the folder it runs in.
The helpers `wb/dz.py` and `wb/emu.py` are scratch versions of the same.

## 1. Units, channel order, where the gains go

- Gains are u16 with 8192 = 1.0. Order R, Gr, Gb, B, relative to G. (Read: unity init 0x2000 in
  0x53709070, 0x536fdda4, 0x537051a4. The R and B order is Inferred from the Kelvin tables: the R
  gain rises with K and the B gain falls.)
- The still path (`0x5370074c`, WhiteBalanceService type 2) stores the final gains `>>5` (1/256) at
  input `S+0x2ebb0..0x2ebb6`. The LV/video path (`0x5370263c`, type 1, which has 20-frame temporal
  smoothing in `0x536fed20`) stores them at `S+0x672a0..`. (Read)
- DNG: the makernote `WhitePoint` (Pentax tag) is exactly those 1/256 gains ×32, and
  `AsShotNeutral = 8192/WhitePoint` for R, Gr and B. This held in all 847 DNGs in the repos. (Read
  from DNG data; checked by `fw_wb.py`.)
- The gains act on the raw Bayer channels. The DNG raw is stored without them (AnalogBalance 1), so
  they map straight onto the DNG's camera RGB. (Inferred, supported by the exact match.)

## 2. Mode dispatch (Read)

`0x5370074c` (still) and `0x5370263c` (LV) both switch on `info+0x34` (internal mode). The
algorithm object is built in `0x536fdda4`:

| internal mode | object (alg+off) | class | Calc |
|---|---|---|---|
| 0 (default) | +0x28 | CWhiteBalanceAuto | 0x53704e68 |
| 1 | +0x28 Auto, then +0x3c Multi (still path only) | CWhiteBalanceMulti | 0x53706eb8 |
| 2..10 | +0x2c | CWhiteBalanceSemiAuto (presets) | 0x537073bc |
| 11..13 | +0x30 | CWhiteBalanceOnePush (manual 1..3; Calc is `bx lr`, gains come from input +0x774..0x77a ×32) | 0x53707b40 |
| 14..16 | +0x34 | CWhiteBalanceColorTemperature (Kelvin 1..3) | 0x53707a90 |
| 17 | +0x38 | CWhiteBalanceCte | 0x537051c8 |

The preset mapping below was Read in the jump table at 0x537074cc and matched against DNGs (makernote
WhiteBalance code in brackets): 2 Daylight (1), 3 Shade (2), 4 Cloudy (10), 5 Fl-D (6), 6 Fl-N (7),
7 Fl-W (8), 8 Fl-L (11), 9 Tungsten (4), 10 unidentified (Inferred: probably Flash; no DNG uses it).
Mode 1 being Multi Auto is Inferred: the still path calls alg+0x3c only for mode 1, and Pentax code 14
uses Auto-style gains.

## 3. Tuning parameter singleton (Read)

Getter `0x53709284` returns `0x5536e65c`, which `0x53709144` fills with **constants from the image**:
| off | addr | content |
|---|---|---|
| +0x00 | (inline) | 8 u16: 8315 8056 8073 8332 8372 8314 8067 8077. Copied to S+0x6d0ac by 0x536fe71c. Meaning unknown (not WB). |
| +0x14/18/1c/20 | 0x5401936c / 9240 / 92b0 / 93a4 | 17-point locus: K = 5205, 2500…10000 (20-mired steps); R; B; extra (all 0). This is the makernote `KelvinWB_Daylight`, `KelvinWB_01..16`. |
| +0x28/2c | 0x54019390 / 93d0 | 9 preset temps 4900 8000 6000 2850 5502 4505 3913 5400 3340 and 9 aux values 62 40 40 57 102 61 78 0 82. Inferred: in Pentax order (Daylight, Shade, Cloudy, Tungsten, Fl-D, Fl-N, Fl-W, Flash, Fl-L). Copied to output by 0x536fe10c; consumer not traced. |
| +0x30 | 0x5401861c | divisor for the unit adjust: 8192 ×4 |
| +0x34 | 0x54018c40 | reference (= Daylight) 13024 8192 8192 4714 |
| +0x38..+0x58 | see json | preset gains for modes 2..10 |

The 751-entry Kelvin tables `R @0x54018c60` and `B @0x54018660` (G = 8192) are indexed by
`K/10 − 250` (Read: `0x53700514..0x5370057c` divides input u16 `S+0x770` by 10 and subtracts 250).
The 17-point locus is a subset of them (Read, asserted in the script).

## 4. Formulas (Read, emulated, DNG-exact)

`unit` = per-camera adjust gains at `info+0x68..0x6e` (R, Gr, Gb, B). `info+0x64` and `info+0x66` are 8192.

- Kelvin (0x53707a90): `g = tbl[K]·unit/8192` (integer floor).
- Preset (0x537073bc, auto-adjust off): `r = ref·unit/8192` (ref = +0x34), then
  `g_R = r_R·preset_R/ref_R` and `g_B` likewise; Gr and Gb = r. These are two floor steps, and the
  order matters: one Fl-W file is 1 LSB off without it.
- Then `q = g>>5`. Shift (still path 0x53700a7c, LV path 0x537027e4):
  `sR = gmR[14−GM]·abR[14−AB] >>13`, `sB = gmB[14−GM]·abB[14−AB] >>13`, `R = q_R·sR>>13`, `B = q_B·sB>>13`.
  Gr and Gb do not change. AB and GM are the EXIF `WBShiftAB` and `WBShiftGM` (−14..14). The index
  bytes are input `+0x76e` (AB) and `+0x76d` (GM) on the still path, and `+0x719b6` / `+0x719b5` on LV.
  - A/B: `abR @0x54019330` (7394→9093) and `abB @0x54018624` (9224→7286), in opposite directions.
    AB −7 (Amber 7) = R×1.0536, B×0.9431.
  - G/M: `gmR @0x54019264` (7356→9538) and `gmB @0x540192ec` (7420→9085), in the same direction. So
    green or magenta is made by moving R and B together, never G. GM −7 (Magenta 7) = R×1.0790,
    B×1.0531. The steps are about 0.7–1.2 % and not linear. Use the tables.
- Check: all 374 DNGs on presets, Kelvin 3000/7500 and Daylight with A7/B7/G7/M7 match `WhitePoint`
  exactly with the camera's own unit (its values are
  in GRLab's private `tools/grcal/firmware/fw-wb.json`). Gb lies between 8160 and 8191; Gr ≥ 8192.

## 5. Per-camera calibration (Read): the values differ per camera

- `info+0x68..0x6e` comes from alg+0..6, which is set by `0x53702910`. Its caller is `0x537097e4`,
  which calls `GetWhiteBalanceAdjustGain 0x53709628`. That reads adjust-manager (`0x53525d5c`) slot
  +0x14 = the `AwbGain` object `0x553469f8` (ctor 0x53536064, stored at 0x53529e1c). Its file is
  **`E:\Awb_Gain.bin`** (name table 0x54092444). It holds two sets of 4 u16: +4..+0xa (mode 2) and
  +0xc..+0x12 (mode 1). Mode 0 = unity.
- If ManufacturingProcess (slot +0x2d4) version > 0x200 and `0x536b454c()==1` and a flag is set, the
  gains are also multiplied by 4 floats from **`NdFilter`** adjust (slot +0xb4). Inferred: this is the
  colour correction for the ND filter. Every DNG here has ND off.
- During in-camera RAW development (`S+0xad9` ≠ 0) the adjust gains come from the file's own
  metadata (`S+0x2ec08..`) instead (Read 0x5370068c).
- The Tungsten preset is unity (Read). So **Tungsten = this camera's AwbGain itself**. Inferred: the
  factory calibrates under an illuminant-A-like lamp. The Tungsten preset is not on the Kelvin locus:
  its R/B ratio is near 2560 K but it sits off the locus.
- How to get the factor from any DNG, as a multiplier: `unit_R = KelvinWB_Daylight.R × 8192/12917` and
  `unit_B = KelvinWB_Daylight.B × 8192/4318`. Every DNG carries it, because the makernote locus
  equals the firmware locus × unit. Simplest of all: a Tungsten DNG's WhitePoint is the unit.

## 6. CTE, Auto, Multi Auto, auto adjustment (scene-dependent)

- CTE (0x537051c8): the base is ref×unit, as for Daylight. It runs block statistics (0x537039ec) and
  sector weights (0x53703f40), then sums 33 hue-sector histograms (obj+0x6a70, 0x218 each; the
  sectors come from atan in 0x537055cc, 12° wide). The sums go through a Q8 3×3 at 0x53f0076c and
  give R and B multipliers. These are clamped (R to [obj+0x6a6c, +0x6a68], B to [+0x6a6e, +0x6a6a];
  the defaults from the Auto ctor are [128, 1024]/256 = 0.5..4) and multiplied onto the base. Read.
  The CTE result depends on the scene and is not a factor on the Auto gains. Use AsShotNeutral for
  CTE shots. To re-develop another shot as CTE you would need its AWB statistics. Inferred: it moves
  WB away from neutral, towards the scene's dominant hue.
- Auto (0x53704e68): scene-dependent; it uses the light-source detector classes. `info+0x53`
  (= input +0x773 == 0) sets obj+0xaf88 to 100 or 79. Inferred: that byte is the "TungstenAWB"
  strength.
- Multi Auto: for mode 1 the global gains are the Auto gains × shift (Read 0x53700cbc). The Multi
  object's output is not traced. Inferred: a spatial WB map applied in-camera, so the DNG holds only
  the global gains.
- Preset auto adjustment: when `info+0x52` (input +0x772) is set, presets are pulled towards the scene
  inside per-preset Q8 boxes (obj+0xaf98..0xafd8, values in the json). The blend runs from 0 at ≤ 20
  to full at > 50 on a valid-block counter. Read. Inferred: this is the makernote
  `WhiteBalanceAutoAdjustment`, which is Off in every DNG here.

## 7. Consequences for the renderer

- If the renderer uses the DNG's own AsShotNeutral, its gains are already the firmware's, exactly.
  Residual colour error then comes from later stages (matrix/tone), not WB.
- To develop a DNG with a *different* WB setting: `gains = fw table × unit`, with the formulas above
  and unit taken from the DNG's KelvinWB tags. Tungsten = unit. Do not take Tungsten from the 2850 K
  locus point. CTE cannot be predicted from tables.
- Not established: how the in-camera colour matrix depends on WB. ColorMatrixTuning `0x536deecc`
  picks a matrix by a discrete index (+0x57 through 0x53dc1400, identity 0..8) or builds one from
  three u16 (+0x7c..0x80) when +0x79 is set. I saw no CCT interpolation there, but I did not trace
  who sets +0x57. This is the next place to look for the Tungsten and CTE residuals.

## Answered in the second colour pass (`colour-2.md`)
ColorMatrixTuning's index cond+0x57 is the Saturation step, not a WB index. No WB, Kelvin, gain or
ISO input reaches the colour tuners. The camera matrix is one fixed matrix.
