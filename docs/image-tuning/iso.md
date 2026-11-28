# GR IIIx 1.60: ISO, DNG levels and High-ISO NR (offline, read-only)

Labels: **Read** = code or data at the address given; **Emulated** = the real function was run in unicorn
and matched the Python model; **Measured** = DNG/JPEG pairs from the GRLab sessions; **Inferred** =
interpretation. RTOS VAs, base 0x53000000 @ file 0x10870 in `work/fwdc243b-v160.decoded.bin`. `C` =
capture-info block `[input+0x82d0]`, `param` = ImageTuning condition struct (0x536dc0f4), `input` =
ImageTuning input (its +0x8000 page is filled by 0x535059f0).

Script: `tools/imaging/iso/fw_iso.py`, run from the RicohApps folder (output `work/imaging/fw-iso.json`,
git-ignored because it holds this unit's DNG levels). 12 checks, all pass (~80 s): 33 instruction
signatures, the BaselineExposure writer (258 emulated cases), the full still ImageTuning against Bv, ISO
and NR level, the NR tables, the NR demand predicates, and, with GRLab next to this repo, 122 DNGs and
the two ISO sweeps (raw read through a LibRaw helper compiled from GRLab's build into a temp folder).

## 1. ISO darkening: it is the DNG WhiteLevel, not the camera

### What the camera does
- **The JPEG level follows raw − BlackLevel at every ISO** (Measured). In `monitor-isosweep` and
  `indoor-isosweep` (same scene, ISO 100…25600, shutter scaled), the change in linear JPEG luma
  against ISO 200 equals the change in (raw − BL) to within 0.018 EV for all 36 shots. So nothing
  in development scales the image by ISO. This agrees with the code:
  - X and the tone anchor W cancel (exposure.md §1, Read). Tone input / anchor = (raw − BL)·WB·const.
  - No ImageTuning register depends on Bv (C+0xb60) (Emulated: 15 cases, whole register image).
    ISO changes only NR and edge registers (Emulated, ISO idx 21…143): the LumaNr byte, the EE group-0
    tone LUT and the Suppress arrays. Tone, gamma, ToneControl and colour do not change.
  - The YCbCrOperation table at param+0x30, indexed by param+0x46 (= ISO idx, 0x536dd3a4), holds one
    and the same 26-byte record for all 144 indices. The HC-on table (**0x53dcf5ec → 0x53dce748**) and
    the HC-off table (**0x53dce744 → 0x53dcd8a4**) hold the same record (Read). Exposure.md quoted the
    dereferenced addresses. So it is not an ISO term.
  - The Bv index param+0x50 = max(round(8·Bv), −68) + 68 (0x536dd44c) reaches only the Auto Shadow
    Correction statistics fill 0x536c2a30 (0x536e9678, 0x536e9a78, 0x536e9afc; Read).
  - The front-end gain split 0x53433328 (Read): total = 2^(Sv−5)·0x2000 × the per-unit StandardIsoGain
    adjust word. The analog gain is capped at 0x40000 (×32). Above that the rest becomes a Q13 digital
    gain (total >> 5). The sweeps show this gain is already in the raw: r ∝ ISO at constant exposure
    (Measured). The HC-on Sv is C+0xb68 − 1 (0x53433138, Read).

### What the DNG says
- **WhiteLevel** (tag 0xc61d, 0x535fb2c4) = C+0x38bbc. 0x536fe5e8 copies it from **C+0x38ab4**: that is
  the clip level 0x536fe778 computes as a *range above black*, ≤ 2^bits − 1 − offset (Read). The DNG
  stores this range as if it were an absolute level.
  - Measured: in the indoor sweep the raw piles up at 16383 (10⁵–10⁶ pixels) at every ISO. 1.5–5.6 %
    of the pixels lie above WhiteLevel, and BL + WL ≤ 16383. At ISO 25600, BL is about a third of WL.
- **BaselineExposure** (0xc62a, 0x535fa244) = C+0x38b64 / C+0x38b68 (= 65536). It is written by
  **0x536db5a8** (Emulated, matches 122 DNGs to the last bit):
  `BE = trunc(65536·log2(1448·g·clip / (K·8192·(2^bits − 1)))) / 65536`, K = 2048 (HC off) or 1024
  (HC on), g = input+0x82c8 = 0x2000 (0x53505b48), bits = C+0xada = 14 (0x53505b38),
  clip = C+0x38ab4 = WhiteLevel.
  - So **BE = log2(WL/16383) − 0.5 (+1 with HC)** (1448/2048 = 2^−0.5002). This is GRLab's `plain`
    formula exactly.
- BlackLevel (0xc61a) = C+0x38bac… (0x535f9d74; Read).

### Why a DNG renderer gets darker
- Ricoh's BE makes `(raw − BL)/WL · 2^BE` = (raw − BL)/16383/√2: ISO-independent, like the JPEG.
- A DNG-spec renderer (LibRaw: scale 1/(maximum − black)) computes `(raw − BL)/(WL − BL) · 2^BE`. That
  is brighter than the camera by **WL/(WL − BL)**. It also clips at raw = WL, which is BL too early.
- Correction relative to such a render: **ΔEV = log2((WL − BL)/WL)**, all from the DNG. On this unit it
  is about −0.01 EV at ISO 100–200, −0.1 at 1600/3200, −0.2 at 6400/12800 and −0.6 at 25600. The
  values follow the 1600 ≈ 3200 and 6400 ≈ 12800 pairing of the fitted table. Per-ISO numbers are in
  `fw-iso.json` `iso_correction_this_unit`.
- The fix in a LibRaw-based decoder is two lines before `dcraw_process`:
  `imgdata.params.user_sat = dng_whitelevel` and `imgdata.params.adjust_maximum_thr = 0`.
  - `user_sat` counts from black: LibRaw has already subtracted black and set `maximum -= black`
    (`raw2image_ex`) when `dcraw_process` assigns `maximum = user_sat`. `BL + dng_whitelevel` there
    gives scale 1/(WL + BL), 0.41 EV too dark at ISO 25600 (tried first, Measured).
  - `adjust_maximum` (default threshold 0.75) lowers the white point to the photo's brightest raw
    value when that lies between 75 % and 100 % of it. That brightens a photo by up to 0.4 EV,
    differently for every photo. Setting `user_sat` overrides it; the threshold makes that explicit.
  - Then scale = 1/WL, the clip lands at the camera's clip point (r = WL), and BaselineExposure (and
    the HC drEv) stay as they are.
  - Run in GRLab (`tools/grcal/tests/test_levels.py`, Measured): the decoder's mean equals the mosaic's
    `(raw − BL)/WL` mean within 0.2 % at ISO 100, 3200 and 25600.
- Check (Measured): in the sweeps, the LibRaw-style prediction misses the JPEG by 0.56–0.68 EV at
  ISO 25600. The camera rule misses by ≤ 0.02 EV.

### The rest of the fitted correction
- GRLab's fitted table minus ΔEV leaves about −0.08…−0.12 EV for every ISO ≥ 400 and 0 at 200, with no
  ISO trend. The scene-to-scene spread (−0.10 vs −0.45, monitor −0.37 vs indoor −0.09) sits on top.
- The camera is ISO-neutral to ±0.02 EV within a session, and Bv reaches no register. So this rest is
  not an in-camera ISO or scene term (Measured + Emulated).
- Inferred causes, all in the fit:
  - ISO 200 is the reference, and it comes from other folders at other times. For example,
    `monitor-main` was shot at 12:38 and `monitor-iso1600` at 16:26, under different ambient light on
    the screen.
  - The dE00 fit absorbs non-exposure differences such as chroma suppression and highlight clipping.
    These grow with ISO and with the share of dark or clipped patches.
  - Indoor ISO 1600/3200 wanting −0.09 is exactly ΔEV.
- Suggested refit: apply ΔEV (or `user_sat`), then fit any rest per ISO on the two sweeps only.
- **Result after the decoder fix (GRLab, Measured):** the refit over all 13 ISO folders is within
  ±0.01 EV from ISO 100 to 3200 and −0.03 / −0.04 / −0.07 EV at 6400 / 12800 / 25600, the same in
  every folder (monitor and indoor agree to 0.02). So the scene-to-scene spread and the −0.1 EV
  rest were LibRaw's `adjust_maximum`, not the camera and not the fit's reference.
- Scene-dependent terms that do exist: Auto Shadow Correction, which reads block statistics and the
  Bv index (exposure.md §3), and the HC Auto decision. Both are off in the fitted folders.

## 2. High-ISO NR per setting

| setting (C+0x7c3) | resolved level (0x536ee4f8, Emulated in fw_spatial) | param+0x84 | C+0x349fd |
|---|---|---|---|
| Auto (0) | ISO ≤ 2500 → 5, 3200–40000 → 1, ≥ 51200 → 2 | 0 / 1 / 2 | 0 / 2 / 4 |
| Low (1) / Medium (2) / High (3) | 1 / 2 / 3 | 1 / 2 / 3 | 2 / 4 / 3 |
| Off (5) | 5 | 0 | 0 |
| Custom (4) | per ISO band byte C+0x7c4+band: 0/1/2 → 1/2/3, ≥ 3 → 5 | as resolved | as resolved |

- **Still path** (Read): 0x535059f0 writes the resolved level to input+0x82cc (0x53505b40). The
  condition builder 0x536dc614 turns it into param+0x84 (levels 1–3, else 0) and into C+0x349fd. That
  byte is read only by StoreImageQueue 0x535c7cb0 and PeripheralCommand 0x5324a848 (Inferred: maker
  note).
- param+0x84 indexes the Suppress (0x536eb2f0) and Reduce (0x536eb044) tables. Their four level copies
  are identical (Read), and the whole still register image is unchanged for level 0/1/2/3/5 at
  5 ISOs (Emulated). **So in the traced still ISP the menu value changes no register.**
  - Not checked on photos: all 792 session JPEGs have NR Off.
- What does switch for stills is the ISO (Read, Emulated):
  - input+0x82b5 = ISO ≥ 12800 (0x536ee70c) selects Reduce 0x53dddc50 (enabled, record changes at
    idx 96 = ISO 25600) instead of 0x53dddc70 (all zero). No register change was seen in the still
    image, so the consumer is not traced.
  - input+0x82b6 = ISO ≥ 819200 (0x536ee698) selects Suppress 0x53ddde0c (smaller array 2).
  - 0x536ee780 (→ +0x82b7) returns 1 for every mode and ISO.
- LumaNr, ColorLpf and Suppress records are picked by ISO idx + look offsets (spatial.md §5).
- **PPU NR** (Read): calc 0x536edbbc is called from CaptureControlService 0x53642b34 with
  spec[1] = 3 when the capture struct's +0x19 is 0, else 0. The menu value is not an input.
  - Mode 0 = 20-byte 0x550375ec + 12-byte 0x550375d4. 0x550375b4 / 0x550375cc / 0x550375ac replace the
    12-byte table when spec[9] / spec[8] / spec[7] (capture +0x2f / +0x30 / +0x38) are set.
  - Mode 3 = 0x550375fc + 0x550375dc. Modes 1 and 2 are not reached from this caller.
  - Mode 0 records ("level 0" in spatial.md §5) enable from idx 36 (ISO 160). Strength bytes 8–11
    rise 1→32 over idx 36–52 (ISO 160–640). The u16 fields 12–17 double every stop from idx 52,
    4 → 1023 at idx 116.
  - Mode 3 records are disabled (strength 32).
  - Inferred: a Bayer-domain NR with thresholds in raw LSB ∝ gain, on when capture +0x19 ≠ 0.
- **Where the menu level does act** (Read): RawImageTuning::IsDemandNoiseExtract 0x536ec524 and
  TuningElf 0x536ec928 pick 40-byte per-ISO "ELF" records by level (descriptors 0x53eb43b4…0x53eb440c).
  Their callers are MovieControl (0x53513000, 0x534fe434, 0x53501c50) and LiveViewProcessRecipe
  0x53457cc0. So the level drives movie and live-view NR.
- **CNR**: 0x5364f8b0 is the CnrFactory constructor (Read). It creates the OTF and OFL pipe services
  and carries no tuning values.

Record meanings (Inferred):
- LumaNr field 1 is an edge/detail-keep level: 4 below ISO 10000, falling to 0 at ISO ≥ 80000.
- Suppress arrays are chroma-suppression strengths per luma/colour group. Array 1 grows ×2 per two
  stops up to ISO 3200 (∝ √ISO, like the noise σ in normalised units), then more slowly.
- The PPU u16 fields are noise thresholds.
- Reduce is a coarse chroma reduction from ISO 12800.

## 3. ColorLpf (Read; meaning Inferred)

- Writer 0x536e4e94:
  - byte 0 → regs+0x14a8 bit 0 (enable = 1); byte 1 → bit 4 (0).
  - 9 u16 → 9-bit fields regs+0x14c8…0x14d8 = **12, 11, 10, 11, 10, 10, 10, 10, 10**.
  - bytes 8–11 → regs+0x14e8… and seven 10-bit fields regs+0x14f0… are all 0.
  - Same record for all 144 indices.
- The sum is 94, so there is no power-of-two normaliser. As raster 3×3 taps,
  [[12,11,10],[11,10,10],[10,10,10]] is not symmetric, so the values are more likely three symmetric
  3×3 kernels given as (centre, edge, corner) triplets: (12,11,10), (11,10,10), (10,10,10). Sums
  12 + 4·11 + 4·10 = 96, 91 and 90 (Inferred).
- Either way the weights are nearly flat. **Treat it as a separable 3×3 box (radius 1) on Cb/Cr,
  normalised by its sum, ISO-independent.** Footprint and normaliser are not established; no threshold
  fields are set.

## 4. Approximation recipe for a renderer (Inferred)

1. **Levels**: L = (raw − BL)/WL · 2^BE, clip at r = WL (§1). BE already holds the HC +1.
2. **Bayer NR** (PPU, when used):
   - from ISO 160, threshold T ≈ 4·2^((idx − 52)/8) raw LSB (14-bit), capped at 1023;
   - blend weight s/32 with s = min(32, 2·(idx − 36) + 1);
   - idx = 8·log2(ISO/3.125) − 8;
   - implement as a per-CFA-channel bilateral or sigma filter, radius 1–2, range σ ≈ T.
3. **Luma NR**: none to speak of below ISO 10000 (LumaNr field 1 = 4). Above it, an edge-preserving
   filter whose detail-keep falls 4 → 0 by ISO 80000, e.g. a guided filter with ε ∝ ISO.
4. **Chroma NR**:
   - a 3×3 box (ColorLpf) on Cb/Cr;
   - then a bilateral or guided filter on Cb/Cr, guided by Y, with range σ (8-bit) ≈ the Suppress
     array-1 value: about 4 at ISO 100–200, 8 at 800, 16 at 3200, 24 at 12800, 44 at 51200;
     interpolate in log ISO;
   - from ISO 12800 add a coarser pass, radius about 4 px on half-resolution chroma, for Reduce.
5. The menu setting can be ignored for stills (§2).

## 5. Unknown

- Units and per-ISO origin of E's inputs beyond what the DNG shows. WL depends on per-unit adjust data
  (gain, offsets), so read it from each DNG and do not tabulate it.
- Where Reduce's record goes, and the meaning of capture +0x19 / +0x2f / +0x30 / +0x38 in the PPU spec.
- Whether the High-ISO NR menu acts on stills anywhere outside the traced ISP (no NR-on photos yet).
- The ColorLpf footprint and normaliser.
- The small rest at ISO 6400 and above (−0.03 … −0.07 EV, §1). Candidates: noise through the
  tone curve, the missing noise reduction.
