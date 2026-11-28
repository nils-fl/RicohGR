# GR IIIx 1.60: Image Control colour tables (offline, read-only)

Labels: **Read** = seen in code or data at the address given. **Emulated** = the real function was run in
unicorn and gave these numbers. **Inferred** = my interpretation.
Reproduce: `python3 tools/imaging/colour/fw_colour.py` (needs `fw_emu.py` next to it). It writes `work/imaging/fw-colour.json` and checks
741 cases against the emulated firmware functions. All 741 pass.

## 0. Where the data lives: all in the image, nothing loaded from flash
- Startup section table at `0x53000450` (Read): `.data` is copied from LMA `0x5407b540` to VMA `0x55000000`
  (0x3a080 bytes), and `.bss` runs from `0x5503a100` to `0x55804374`. Every colour table hangs off
  `.data` pointer arrays (VMA `0x5501xxxx`). To read one from the file, use file offset
  `fo(vma - 0x55000000 + 0x5407b540)`.
- No movw/movt writer exists for any of the pointer arrays or structs used here (`0x55018d94`, `0x55018e4c`,
  `0x55018cf0`, `0x55018fe8`, `0x5501988c`, ...) (Read via the xref cache). Inferred: they hold the
  values they had at link time. No tuning file is involved.

## 1. From the setting to the tuners (Read and Emulated)
- Capture parameter block `C` (the `[input+0x82d0]` pointer, or `C+0x71248` for the second block when
  `input+0x82ac != 0`):
  `+0x77c` image tone, `+0x77d` Saturation, `+0x77e` Hue, `+0x77f` Key, `+0x780` Contrast,
  `+0x781` Contrast highlight, `+0x782` Contrast shadow, `+0x784` Sharpness,
  `+0x785` mono toning, `+0x786` Bleach Bypass toning, `+0x787` Retro toning, `+0x788` HDR colour tone,
  `+0x78a` filter effect, `+0x78c/+0x78e/+0x790` custom filter R/G/B (s16, %),
  `+0x793` shading, `+0x794` clarity, `+0x795` grain, `+0x796` HDR strength, `+0x797` Cross Process type,
  `+0x7be` = 1 selects the AdobeRGB matrix (Inferred from the matrix values, see §2).
  The offsets come from running `0x536db7d8` with marker bytes (Emulated). The names come from the
  order of the `StillImageControlNo0Param<Look><Name>` strings (Inferred).
- `0x536db7d8` copies these bytes into ImageTuning `+0x1e0..+0x1fe` with a switch on the tone
  (Read and Emulated). Monotone looks get Saturation = Hue = 4. HDR Tone has Key, Contrast and the
  rest fixed at 4. The toning byte lands in `+0x1f0`.
- Steps are stored as 0..8, with 4 as neutral (the defaults for mono are 4) (Read). Inferred: UI −4..+4.
- Image tone → look (Inferred from the UI order, checked against the parameter names and against
  docs/image-effects.html): 0x0b Standard, 0x0c Vivid, 0x0d Monotone, 0x0e Soft Monotone,
  0x0f Hard Monotone, 0x10 Hi-Contrast B&W, 0x11 Positive Film, 0x12 Bleach Bypass, 0x13 Retro,
  0x14 HDR Tone, 0x15 Cross Processing, 0x16 Negative Film.
- `0x536dc0f4` (condition builder, called from `0x536dd520` and two other paths) turns the tone into a
  **data index** (Read, `0x536dc26c`/`0x536dc7dc`/`0x536dc818`): Bleach Bypass with toning 2 → 0x16
  and with toning 3 → 0x17; HDR Tone with colour tone 1 or 2 → 0x18; Negative Film → 0x19; any
  other tone keeps its own value.
  It then fills the per-tuner data pointers:
  `cond+0x08 = 0x55018d94[idx]` (ColorMatrix and YCbCrOperation struct D),
  `cond+0x0c = 0x55018cf0[idx]` (MultiAxial), `cond+0x18 = 0x55018e4c[idx]` (YCbCrMatrix hue).
  It also sets `cond+0x57` = sat, `cond+0x5c` = hue, `cond+0x60` = toning, `cond+0x79` = "mono rows"
  (tone 0x0d, 0x0e or 0x10), `cond+0x7c..0x80` = mono weights (0x0aaa each, or custom %·8192/100
  when the filter byte is 1), and `cond+0x52` = AdobeRGB.

## 2. ColorMatrixTuning calc `0x536deecc` (Read and Emulated)
D = `cond+8` struct: `D+0` camera matrix ptr, `D+4` look matrix ptr, `D+8` → 9 saturation-matrix ptrs.
The source matrices are int16 Q13 (8192 = 1.0).
```
A  = mono ? rows(w,w,w) : SAT[ map0x53dc1400[sat] ]          (map is the identity 0..8)
M1 = A x LOOK                    0x536deddc: floor((Σ+0x1000)/8192), int16
M1 = ADOBE x M1  if cond+0x52    ADOBE @0x53dc1430 = [[.715,.285,0],[0,1,0],[0,.041,.959]]
M2 = M1 x CAM                    0x536dee50: trunc((Σ+0x1000)/8192)
g  = T[cond+0x58]*cond+0x5a>>8   T @0x53dc140c; default T[8]=128, 0x5a=0x100 → g=128 (=1.0)
M3 = trunc(M2*g/4096)            → Q8 (256 = 1.0)
if not mono: M3[i][i] = 2g − Σ_{j≠i} M3[i][j]   (every row sums to 1.0: white kept)
clamp to −2048..2047 (12-bit register), out = M·in (column vectors)
```
- CAM (`D+0` = `0x53dc2b58`) is the same for every data index (Read). Its rows sum to 8192.
  Inferred: camera RGB → linear sRGB, which the AdobeRGB matrix supports. There is no
  white-balance or colour-temperature interpolation in this tuner (Read).
- SAT (colour looks: `0x55018fe8` → `0x53dc2a04..`) is one table shared by all colour looks.
  Each matrix fits `c·I + (1−c)·1·w`, with w ≈ (0.299, 0.587, 0.114), to within 0.004. Fitted c for
  steps −4..+4 is 0.684, 0.752, 0.827, 0.910, 1, 1.101, 1.211, 1.332, 1.465 (≈1.1^step) (Inferred fit;
  exact Q13 values are in the JSON).
- LOOK (`D+4`) holds the per-look colour. Standard `0x53dc2754`, Vivid `0x53dc26dc`, Positive Film
  `0x53dc272c`, Bleach Bypass `0x53dc2474` (toning 2: `0x53dc26f0`, toning 3: `0x53dc24c4`),
  Retro `0x53dc2818`, Negative Film `0x53dc2ad0`, HDR Tone and Cross Processing = Standard's
  `0x53dc2754`, mono = identity, Hard Monotone = rows (0.777, 0.930, −0.707).
- The gain `T[cond+0x58]` is not an Image Control setting. Its index comes from the float
  `C+0x6d4` (×10+10, through the byte map `0x53dbd20c`) only when `input+0x82b1` is set; otherwise it
  is 8 (×1.0). Its origin is unknown.

## 3. YCbCrMatrixTuning calc `0x536e4720` (Read and Emulated)
`YCC = HUE[hue] x BASE`. BASE `0x53dc1444` is BT.601 in Q8 (77,150,29 / −43,−85,128 / 128,−107,−21).
HUE comes from `[[cond+0x18]][hue]`, int32 Q13, rounded with floor((Σ+0x1000)/8192). The result is
packed as signed 9-bit fields.
Colour looks share `0x5501988c` → `0x53dc5588..` (step +3 points at `0x53dc5560`). It rotates Cb/Cr
only, by sin = ∓352·step/8192 (≈2.46° per step, ±9.9° at ±4). The cos terms are not exact
(8064/8128/8160), so use the table. Mono looks and HDR B&W (idx 0x18) use `0x55019868`, which is
the identity for every step.

## 4. YCbCrOperationTuning calc `0x536e73d0` (toning; Read and Emulated)
This tuner also uses `D = cond+8`. With `t = cond+0x60` (the toning byte) it outputs four int16 values:
`obj+0xa = D34[t]`, `+0xc = D38[t]`, `+0xe = D2c[t]`, `+0x10 = D30[t]` (each table has 10 entries).
`D+0x1c` gives 3 mode bytes: (0,0,0) for colour, (0,0,1) for mono.
- Mono (`D2c=0x53dc27dc`, `D30=0x53dc282c`): t = 1..5 gives (Cb,Cr) = (−24,16) (−8,28) (0,−24)
  (20,−8) (16,4). Inferred: Sepia, Red, Green, Blue, Purple.
- Retro (`D34=0x53dc249c`, `D38=0x53dc27c8`): t = 0..8 gives (72,−24) … (0,0) at 4 … (−80,64).
  Inferred: cool to warm.
- Bleach Bypass: t = 1 (12,−36), t = 2 (40,−60), t = 3 (−40,0). t = 2 and 3 also switch the look matrix.
- HDR Tone: t = 1 B&W, t = 2 B&W with (−36,24).
- Inferred: each pair is (Cb, Cr). Pair A (`+0xe/+0x10`) is used with the mono flag; pair B
  (`+0xa/+0xc`) adds to colour. The unit is probably 8-bit code values. When AdobeRGB is on, both pairs
  are remixed by `[[249,22],[−11,180]]/256` (`0x536e7468`).

## 5. MultiAxial and ColorReference: the same for every look (Read)
- `0x55018cf0[idx]` is `0x53dc2ba0` for all 26 data indices. The per-capture override (`cond+0x94`,
  which copies from `cond+0x9c/0xdc/0x100`) is zeroed in all three ImageTuning callers and in the
  constructor. The hue-axis data words (`0x53dc3198`, 16×u16, and `0x53dc2bb8`, 20 nibbles) are all
  zero. Inferred: neutral.
- ColorReference `cond+0x28` is `0x53dc5764` for every user look (only tone 9 uses `0x53dc5750`).

## 6. Not colour-matrix, but per look (outside this scope)
- Cross Processing uses Standard's colour data. Its type (`C+0x797` → `C+0x38a98` = 2/3/4,
  `0x536dd4b8`) must act in the tone or gamma path.
- ToneControl reads 4 words from `D+0x3c` (or `D+0x40` when `cond+0x53`), `0x536e9c3c`. They are
  non-zero only for Retro: (−32,0,120,0) and (−16,0,60,0).
- Gamma, ToneControl and the per-channel curves (likely where Positive Film, Retro, Cross Processing
  and Bleach Bypass get much of their character) were not examined.
