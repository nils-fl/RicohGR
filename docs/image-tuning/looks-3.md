# Looks 3: Retro, Cross Process extras and lens vignetting (PIC)

GR IIIx firmware 1.60. Script: `tools/imaging/looks3/fw_looks3.py` (run from the RicohApps folder;
writes `work/imaging/fw-looks3.json`, git-ignored). Builds on `colour-2.md`, `tone.md`, `spatial.md`.

Labels: **Read** = from the disassembly or data; **Emulated** = from running firmware code in
unicorn (full still ImageTuning via `tools/imaging/spatial/cap.py`); **Inferred** = reasoning or
image measurement, not proven from code.

## R2Y register image

Block order (strings at 0x5404a508..0x5404aa4c, not referenced by code, only their order is used):
CNTL, OFG, CCA0, BTC, TC, GAM, CCA1, YNR, EG*, YBCRV, CLPF, CSP. The register image written by the
tuners (Emulated, write hook) follows the same order:

| offset | tuner | content |
|---|---|---|
| 0x20..0x30 | ColorMatrix | 3x3 matrix (Saturation) |
| 0x54..0x56 | ColorMatrix | luma weights 77/150/29 |
| 0x1080..0x1086 | ToneControl | four 10-bit signed offsets (BTC) |
| 0x10c4..0x10da | ToneControl | luma weights 77/150/29, four Q12 gains 0x1000, clamps 4095/0 |
| 0x1568 | ToneControl | 1024 x u16 gain LUT, indexed by 10-bit luma |
| 0x2568..0x4f68 | Gamma | slope words and 10-bit R, G, B and **Y** tables (0x4768/0x4968/0x4b68/0x4d68) |
| 0x1180 | YCbCrMatrix | Hue matrix |
| 0x1528..0x1556 | YCbCrOperation | chroma gain by luma, toning offsets |

## 1. Retro ToneControl offsets

- Writer 0x536e91a8 stores obj+8..0xe as 10-bit fields at +0x1080/2/4/6 (Read).
- Retro: (R, G, B, x) = (-32, 0, +120, 0) for every toning byte 0..8 (step -4..+4). With Highlight
  Correction (C+0xb7e, cond+0x53) they are halved to (-16, 0, +60, 0) (Emulated). The toning step
  changes only the YCbCrOperation colour-toning pair at 0x1554..0x1556 (Emulated).
- Units: 12-bit linear code values on the 0..4095 scale that the TC clamp uses (Inferred from the
  10-bit signed field and the 4095 clamp).
- With HC the gain LUT is x2 (8192) up to luma index ~128, then falls linearly to x1 at 1023;
  without HC it is flat 0x1000 (Emulated).
- Order: offsets, then the luma gain and clamp, then gamma (Inferred from block order BTC -> TC ->
  GAM). Halving the offsets under the x2 shadow gain keeps their shadow effect equal to the non-HC
  case, which fits offsets applied before the gain (Inferred).
- The 0.75 factor that scores better is not HC: all Retro and Cross Process test JPEGs have
  Highlight and Shadow Correction off (exiftool, Read). See the chroma gain in section 2.

## 2. What else the stills path does for 0x13 and 0x15

Register-image diff against Standard, whole 0x8000 bytes (Emulated, checked by the script):

- Retro: only the matrix (0x20..0x32), ToneControl offsets and the toning pair. No DigitalFilter
  register, no per-look gamma, no other ToneControl use.
- Cross Process (types 0 and 1): only the Gamma region. Its **Y table equals
  (77R + 150G + 29B) >> 8 of its own R, G, B tables** (Emulated, 0x536e8820, error <= 1). For
  Standard and other looks the Y table equals the R table.
- Style records (26 data indices): only D+4, D+8, mono D+0x1c/0x20, toning D+0x2c..0x38 and
  ToneControl D+0x3c/0x40 vary (Read).
- YCbCrOperation, same for every look, ISO and HC (Emulated; per-ISO records at 0x53dcd8a4, stride
  0x1a, all identical, Read): enable 0x81, values (0, 512, 512, 432), slopes (73, 0, -7, -14),
  knots (56, 768, 856). These fit a piecewise-linear gain in Q9 on 10-bit luma:
  f(Y) = 0 at Y = 0 rising to 1.0 at 56, 1.0 up to 768, 0.84 at 856, about 0.27 at 1023
  (Emulated fields; meaning Inferred: chroma gain by post-gamma luma, shadow and highlight
  desaturation).
- Cross Process type C+0x797 selects the keeper slot 6 + type + 1 (fw_tone `cp_toning`), and only
  the gamma tables change (Emulated).
- WB 0x53700194 stores (tone == 0x15) at [wbobj+0x40]+0x54 (Read); no consumer found.
  0x535fc378/0x535fc398 (Cross Process) are used only by the DNG/EXIF maker-note writers (Read).

## 3. Lens vignetting correction (PIC)

- Selector 0x5370cf08, ProjectType 0 (GR IIIx), fills 0x55038c74..0x55038c8c (Read, Emulated):

| global | address | content |
|---|---|---|
| 0x55038c8c | 0x53fd632c | 143 radii 0..14200 step 100 (um; the APS-C half-diagonal is 14.1 mm, Inferred) |
| 0x55038c88 | 0x53fd6688 | 143 x Q12, 4096 -> 4237 |
| 0x55038c80 | 0x53fd5c70 | 143 x Q12, 4096 -> 3744 |
| 0x55038c84 | 0x53f57c2c | 2-D gain grid, 85 rows x 126 cols x [R, Gr, Gb, B], Q12 |
| 0x55038c74 | 0x53fc05d4 | second 2-D grid |

- Grid 0x53f57c2c (identical to 0x53f42d7c) is 1.0 at the centre (row 41, col 61) and rises to
  about 1.54 (R), 1.52 (G), 1.44 (B) at the corner. The radial profile is in the JSON (Read).
- Still call 0x535256a4 -> 0x5370ac20 passes 68 + 8*Av and 8*Sv - 8 and builds a 756 x 506 map,
  prefilled with 0x1000. It reads C+0x798 (the PIC menu flag) and lens data from the C+0x820 block,
  and indexes by 16*Av (Read). Emulating it with a zeroed lens block returns a flat 0x1000 map, so
  the Av dependence was not recovered (Emulated).
- JPEGs: the PIC on/off pairs (f/5.6, ISO 200, two scenes) differ by G x1.00 at the centre up to
  x1.21..1.28 at the corners. The grid applied in linear light and passed through the Standard
  tone curve predicts x1.20..1.26 (Inferred, measured).
- DNGs: there is no OpcodeList, FixVignetteRadial, WarpRectilinear or GainMap, and the raw data of
  the on/off pairs agrees within 2 % at every radius. **The DNG is not corrected; the renderer has
  to apply PIC itself** (Read with exiftool, measured).

## Renderer changes

1. PIC, new step 0 (when the maker note says PeripheralIlluminationCorr On): multiply linear
   camera RGB per CFA colour by the grid gain/4096, sampled bilinearly at
   col = x_sensor/6112*125, row = y_sensor/4064*84 (x_sensor = x + DefaultCropOrigin). The f/5.6
   strength fits; scaling at other apertures is unknown.
2. Step 4: apply the offsets before the gain (as now). With HC use (-16, 0, +60) and the HC gain
   LUT.
3. New step after 8 (YCbCr): Cb, Cr *= f(Y10)/512 with the knots above, for every look. Test
   whether the toning offsets are added before or after it.
4. Cross Process: test Y' = Ycurve(Y_lin), with Ycurve = the luma of the R, G, B curves and Cb/Cr
   from the RGB curves, instead of taking Y from the curved RGB.

## Unknown

- PIC Av dependence (the 143-entry radial tables and the 7-weight lens interpolation in
  0x5370ac20 need the lens block), and focus dependence.
- Whether YCbCrOperation is applied before or after the toning offsets, and its exact input (Y
  before or after the Y gamma).
- Whether the hardware's Y path uses the Y table for all looks (Standard's Y = R table would then
  change only saturated colours).
