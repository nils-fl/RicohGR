# GR IIIx 1.60 — tone curve from Key / Contrast / Highlight / Shadow (offline, read-only)

Labels: **Read** = seen in code/data; **Emu** = confirmed by running the real code in unicorn;
**Inferred** = interpretation. Image: `work/fwdc243b-v160.decoded.bin`, RTOS base 0x53000000 @ 0x10870.
RTOS RAM 0x55000000 is initialised from image VA 0x5407b540 (len 0x3a080, docs/gr3x-vs-gr4.html §3.1);
all "0x550xxxxx" tables below are read through that mapping. Nothing comes from a flash file.

Script: `tools/imaging/tone/fw_tone.py` (+ `tone/emu.py`), output `work/imaging/fw-tone.json`.

## 1. Data path (Read)

| step | where | what |
|---|---|---|
| UI bytes | CommonProperty +0x77f Key, +0x780 Contrast, +0x781 Highlight, +0x782 Shadow (getters 0x53551580/8c/98/a4, reached from GetImageControlParameter{ImageKey,Contrast,ContrastHighLight,ContrastShadow}Ascii callers 0x532ac1e4/300/41c/538). Setters 0x53558554/650/74c/848 = property ids 0xb1/0xb2/0xb3/0xb4. Byte 0..8, step = byte−4 (formatters 0x532ac218/450 map 0→−4 … 8→+4). |
| per look copy | 0x536db7d8 switch on +0x77c | ImageTuning +0x1e4 Key, +0x1e6 Contrast, +0x1e8 HL, +0x1ea SH copied from the look's bytes for 0x0b–0x13, 0x15, 0x16. **HDR Tone 0x14 and any other id force all four to 4 (neutral).** |
| param build | 0x536dc0f4 (MakeParameter) | param+0x68 Key, +0x6c Contrast, +0x74 HL, +0x70 SH (0x536dc50c–520); +0x64 = X = u16 capture value [[+0x2d0]+0x38ad0] (still) / +0x71a88 (RAW dev) (0x536dc660–674); +0x14 = gamma descriptor 0x53dd9d84 for every look; +0x55 = (look==9); +0x52 = (settings +0x7be ==1) |
| pack | 0x536e84c8 | struct {+4 Key−4, +8 Con−4, +0xc **4−SH**, +0x10 HL−4, +0x14 flag=0, +0x18 X} → builder; result cached at this+0x320c |
| build | **0x536e7b64** | 256 × u16 base curve (this+0) |
| per channel | 0x536e8660 | copies base to R/G/B/Y (this+0x2a08/2c08/2e08/3008); Cross Process: composes with keeper curves |
| DF gamma | 0x536e8be0 + coordinator 0x536f00c4 | composes with DigitalFilterGammaCoordinator curves (identity except Hi-Contrast B&W) |
| HW | 0x536e89ec, 0x536e7a24 | 10-bit table: min(0x3ff, v>>4) (optionally via LUT 0x53dd1b80 when param+0x52), 4×256 slope words from 0x53dd13f0; memcpy to register image |

Entry point per capture: 0x536e9000(this, param, regs), called from 0x536dd51c/0x536dd8f4/0x536ddd14/0x536dded0.

## 2. Builder 0x536e7b64 (Read; Emu bit-exact for 9^4 step combos × X ∈ {0x1000,0x2000,0x3000,0x5000})

Curve domain: entry i = 12-bit input 16·i; output 0..0x4000 (14-bit).

- Anchor input **W = 0x200 · 2^(−Key/4) · X/0x2000** (key table 0x538f34e0 = 0x200·2^(−i/4), i=Key+4).
  Key and X enter **only** through W. Default X = 0x2000 (set by 0x536e8ab8) → W = 0x200 at Key 0.
- Bank (0x550204d4): 3 contrast families × 5 range levels (W = 0x80,0x100,0x200,0x400,0x800);
  15 curves, 256 u16 each, in 0x53dcf5f0–0x53ddd85c (addresses in JSON). Family 0 = high contrast
  (v=+12), 1 = neutral, 2 = low (v=−12).
- Three regions, A = [HL, 0, −SH] (highlight / neutral / shadow): v = 2·Contrast + A, clamp ±12;
  v>0 → blend fam0/fam1 with weight ⌊v·512/12⌋; v≤0 → fam1/fam2 with ⌊(v+12)·512/12⌋ (/12 via 0x2aaaaaab).
- Level blend: pick the two levels around W; weight chosen so the region curve at W equals
  TARGET = 118·[0x53ddd658] = 7552, i.e. output 7552·16384/16130 ≈ **7670 at input W** (pivot; Emu 7663–7670 for all Key/Contrast).
- Output i: neutral-region value, except: input > W and HL≠0 → smooth blend to highlight-region value,
  full from 4W (ramp 0x53ddd594, 97 entries, index 32·in/W − 32); input < W and SH≠0 → blend to
  shadow-region value, full below W/4 (index 32·W/in − 32). out = min(0x4000, v·16384 / 0x3f02).
- Effects (Emu, X=0x2000, Δ in 14-bit at entries 8/32/64/128): Key ±4 = ±1 EV scale of the anchor
  (+4: +2115/+2861/+2623/+1712). Contrast +4: −706/0/+928/+856 (S around entry 32). HL ±4 changes only
  above the pivot (+4: 0/+347/+426). **SH +4 lifts shadows** (+378 at entry 8), SH −4 darkens — the sign
  flip is in 0x536e8520 (`rsb ip, ip, #4`). So Shadow + reduces shadow contrast, Highlight + increases
  highlight contrast (Inferred from the curves; worth checking on a JPEG).

## 3. Per look (Read + Emu full chain 0x536e9000 with stubs for new/assert)

- **The base curve does not depend on the image control.** Every look, neutral steps, gives the same
  R=G=B curve (JSON `looks_full_chain_neutral_steps`). The tone stage's only look switches:
  - Cross Process 0x15: param+0x9b set (0x536db130, settings +0x38a98 = 2/3/4 for toning B/M/Y),
    keeper slot k=1/2/3 → curves (3,4,5)/(6,7,8)/(9,10,11) of 0x55037604 as R,G,B (slot table built by
    ctor 0x536eea90, Emu; R/G/B order from luma weights 77/150/29 at 0x536e8820). Channel = C(base) with
    6-bit interpolation (0x536e884c). Slot pointer set by hand in the harness (Inferred from 0x536ef290).
  - Hi-Contrast B&W 0x10: 0x536f028c → 0x536f0124(2): linear stretch, black at index 60
    (table 0x53efd288 = 48,60,84,96,112), white at 196, composed after the base curve (Emu).
  - HDR Tone 0x14: tone steps forced neutral (Read 0x536dbea4).
  - Image control 9 (not a user look; Inferred): alternative builder 0x536e82d0, 7 curves 0x550204e0,
    steps ignored.
- Look character (Vivid, Hard Monotone, Positive Film, …) therefore comes from other stages (colour
  matrices / style record, YCbCr, ToneControl, LTM), not from GammaTuning (Inferred). ToneControlTuning
  (0x536e9118–0x536e9d74) reads param +0x44/+0x50/+0x53/+0x54/+0x8a/+0x8b/+0x8d, never +0x77c or the
  tone steps (Read) — it is the highlight/shadow-correction side.

## 4. Unknown

- X source: capture value at +0x38ad0 (still); no writer found by pattern search. Default 0x2000. X acts
  exactly like Key (W ∝ X), so Highlight Correction / DR compensation is the likely writer (Inferred).
- Settings +0x7be (property 0xd8, written by movie/playback/RAW-dev code) enables LUT 0x53dd1b80.
- Exact pixel meaning of the 12-bit input (pre-gamma linear scale) and what the 10-bit slope words do.

## 5. Follow-up: where per-look tone comes from (script `tone/fw_tone_followup.py`)

### ImageTuning tables (Read unless marked)
Member names by Initialize order (strings 0x53dbd3bc…440): +0x190 m_GammaSuppressWorkSpace (0x400),
+0x194 m_ToneSuppressWorkSpace (0x1000), +0x200 m_ShadowAdjustmentTone (0x1000), +0x204 Natural (0x400),
+0x208 Reversal (0x400), +0x198 m_arwSpfCoefficient. Only users: Initialize, destructor 0x536da964,
reset 0x536dac28 and **0x536db2f0** (+ builder 0x536dc688 passes +0x194 to param+0x90).
- 0x536db2f0 (called from 0x536dd868/0x536ddc4c per capture): 0x536ee890 turns the 4096×u8 curve at
  **0x53ddaf94 (Natural)** / **0x53dd03f0 (Reversal)** into 256 (index,count) pairs; ToneTableSecureKeeper
  0x536ee9dc XORs them (word ^= key ^ s_k, s_0=0xffffffff, s_k+1 = s_k − 0x15e6b7; key from capture bytes
  +0x947/949/94a/94b) and they are copied to capture info +0x34a14/+0x34e24 → **maker-note tag 0x0404**.
  ShadowAdjustmentTone (from ToneSuppressWorkSpace via 0x536ee968) → +0x36a18 → **tag 0x0406**.
- No look selects Natural vs Reversal: both constants are stored for every shot. Emu/Read from real
  JPEGs: decrypted 0x0404 equals the two firmware tables in all 12 looks (daylight-auto R0006859…895).
  They are **metadata, not a pipeline stage** (no other reader). Natural ≈ the 0x536e7b64 neutral curve
  at 8 bit (e.g. 73/118/211 vs 74/119/213 at inputs 256/512/2048); Reversal is a harder S through the same
  mid (2/53/118/224) — Inferred: a slide-film reference curve for software, not used in-camera.
  Tag 0x0406 = 4096×u8 gain-like table (192…128, 128 = 1.0; Inferred shadow/tone-suppress gain).
- ToneTableSecureKeeper otherwise = the Cross Process R/G/B slots (§3). DigitalFilterGammaCoordinator =
  identity except Hi-Contrast B&W (§3). Neither has another per-look input (Read 0x536ef140 reads only
  +0x77c…+0x784 for slot bookkeeping; 0x536f028c tests only 0x10).
- LtmService.cpp (0x53792e90–0x5379323c) reads no settings bytes; the +0x77c readers in the whole image
  are StoreImageQueue/Recipe, ImageTuning, keeper, coordinator, WB, ImageFactory, UI — no LTM (Read).
- Per-look data that does reach the pipeline: style record 0x55018d94[look] word 1 = 3×3 Q13 RGB matrix
  (rows sum to 8192, so grey is unchanged — Read), words 13–16 = toning offsets (Bleach Bypass, Retro,
  Negative), 9-step saturation matrices (word 2). None of these is a tone curve.

### Against GRLab fitted.json (Inferred, numbers Emu/measured)
- Fitted Standard tone vs firmware base curve: rms 2.8/255 (sRGB-encoded) with a +0.48 EV input shift
  (input taken as 12-bit linear, output as sRGB-encoded 14-bit).
- Fitted look − fitted Standard, mean / max over log2 −9.4…−0.4 (8-bit): Vivid +0.1/2.8, Positive Film
  +0.5/4.1, Negative Film +0.6/6.5, Retro +2.0/7.0, Bleach Bypass +3.3/8.0, monotones ≤0.5/6.5.
  That is the size of the fit-vs-firmware residual, so the fits do **not** show per-look tone curves;
  small offsets (Bleach/Retro lift) are consistent with their colour matrices acting on coloured chart
  pixels in a luminance fit (Inferred).
- Large differences are exactly the two firmware stages: Cross Process (+13.9 mean, 45.8 max; firmware
  luma of B-set R/G/B curves rms 0.014 vs fit) and Hi-Contrast B&W (53.5 max; firmware DF(base) rms 4.5/255).

### Shadow ±4 (measured, Standard, session.json labels; dark decile of mean luma, 8-bit)
daylight-params 10.7 → 14.9, indoor-main 11.5 → 15.8, monitor-main 3.5 → 4.4, outside-params (±2) 27.2 → 31.4.
**Shadow + brightens shadows**, as the emulation predicted. Highlight +4 brightens the top decile
(+7…+14), Contrast +4 darkens shadows/brightens highlights — all as in §2.

## Correction (second pass, `exposure.md`)
- X is not Highlight Correction. Its writer is 0x536fe778 (still WB path):
  X = 2^46 / (E·min(WB gains, 256)·min(shading gains, 4096)). It is a digital pre-gain that puts the
  weakest channel's clip point at full scale. The tone anchor moves with it, so tone below clip
  doesn't change.
- +0x71a88 is the live-view/movie copy (0x536fea8c), not RAW development.
- Highlight Correction lowers the sensor gain by one stop (drEv +1) and adds a ToneControl gain over
  luma (WHC @0x53dc1488).
