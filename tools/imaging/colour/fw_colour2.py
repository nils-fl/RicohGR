#!/usr/bin/env python3
"""GR IIIx fw 1.60, colour follow-up (offline, read-only): what else feeds the colour path.

Usage:  REPO=/path/to/RicohGR python3 fw_colour2.py [--out DIR]
        (REPO defaults to this repo; JSON goes to DIR/fw-colour2.json,
         DIR defaults to this script's folder)

Every number below is either read from the decoded image (Read) or produced by running the real firmware
function in unicorn and compared with a Python re-implementation (Emulated). The script asserts each
comparison and exits non-zero on any mismatch. Reuses the earlier harness tools/imaging/colour/{fw_emu,fw_colour}.py.

Sections
  A  ColorMatrixTuning selector: cond+0x57 is the Saturation step; nothing WB/ISO-related reaches the
     condition fields the colour tuners use, nor the ColorMatrix calc (randomised-input test).
  B  Extra matrix gain T[cond+0x58]: from the float C+0x6d4 (EV, -1..+1) only when input+0x82b1 is set.
  C  Filter Effect (B&W): C+0x78a is on/off; weights are the custom R/G/B % at C+0x78c/e/0x790. The four
     user slots' factory defaults come from the settings-defaults builder 0x5323f424 (emulated).
     Maker-note unpack 0x535c10a0 (emulated) confirms the on/off + sign-magnitude packing.
  D  ToneControl words (D+0x3c / D+0x40): copied verbatim into the R2Y ToneControl register block
     (+0x1080..0x1086, 10-bit signed). Retro only. Independent of the toning byte; halved when cond+0x53.
  E  UI names of toning bytes (Bleach Bypass C/W, mono S/R/G/B/P, Retro -4..+4).
  F  Per-look offset table 0x53dbd1b0 feeding cond+0x4e (index of CoordinateScale/ColorLpf/ToneControl
     parameter sets), and the RAW-dev exposure index cond+0x4a (pre-step 0x536dd270, emulated).
"""
import json, os, random, struct, sys

REPO = os.environ.get("REPO", os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))
HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("GR_FW", os.path.join(REPO, "work", "fwdc243b-v160.decoded.bin"))
sys.dont_write_bytecode = True   # do not drop .pyc files into the repo
sys.path.insert(0, os.path.join(REPO, "tools", "imaging", "colour"))
from fw_emu import Emu, HEAP, d, fo, DATA_LMA, DATA_VMA, DATA_LEN  # noqa: E402
import fw_colour as fc                                               # noqa: E402

def F(v): return fc.F(v)
def u32(v): return fc.u32(v)
def s16v(v, n): return fc.s16v(v, n)
def u16v(v, n): return list(struct.unpack("<%dH" % n, d[F(v):F(v) + 2 * n]))
def cstr(v, n=40):
    o = F(v); e = d.find(b"\0", o, o + n); return d[o:e].decode("latin1")

LOOKS = fc.LOOKS
TONING_BYTE = fc.TONING_BYTE
MONO_ROWS = fc.MONO_ROWS

# ---------------------------------------------------------------- addresses (Read)
COND_BUILDER = 0x536DC0F4      # MakeParameter
PRE_STEP = 0x536DD270          # fills cond+0x44..0x50 (called before the builder by all 3 ImageTuning callers)
CM_CALC = 0x536DEECC           # ColorMatrixTuning calc
TC_SET = 0x536E9D1C            # ToneControlTuning set: 0x536e9bd8(obj,cond) then 0x536e91a8(obj,regs)
TC_CORE = 0x536E9558           # shadow-correction core (stubbed; it does not touch obj+8..0xe)
ASSERT = 0x536B93D0
DEFAULTS_INIT = 0x5323F424     # user-settings defaults builder (0xb28 bytes)
DEFAULTS_SUB = 0x5323F328      # model/region-dependent fields (+0x15c,+0x172,+0x922), stubbed
STACK_FAIL = 0x53820074
SIQ_UNPACK_FILTER = 0x535C10A0 # StoreImageQueue: 4 packed bytes -> C+0x78a, +0x78c/e/0x790
EV_MAP = 0x53DBD20C            # 21 x u16 (low byte used): (int)(C+0x6d4*10)+10 -> gain index
GAIN_T = fc.GAIN_T             # 17 x u16
LOOK_OFF = 0x53DBD1B0          # 23 x s32 per image-tone offset added to cond+0x4e
CS_TABLE = 0x53DC59CC          # cond+0x24 (CoordinateScale): {hdr ptr, 0x90-entry ptr array}
TC_FLAGS_PP = 0x53DDDA5C       # cond+0x10 -> ptr -> ToneControl flag/param struct (24 bytes)

# Filter slot defaults: offsets of R in the defaults struct (Read, GetDefaultValueFilterEffectR 0x532c78a8;
# G getter 0x532c7f0c uses R+4, B getter 0x532c8570 uses R+8). All six (mode, this+0x1b) branches hold
# identical values (checked below).
FILTER_SLOT_R_OFFS = {"mode0": [0x248, 0x254, 0x260, 0x26c], "mode1": [0x32a, 0x336, 0x342, 0x34e],
                      "mode2": [0x40c, 0x418, 0x424, 0x430], "alt_mode0": [0x5f2, 0x5fe, 0x60a, 0x616],
                      "alt_mode1": [0x6a4, 0x6b0, 0x6bc, 0x6c8], "alt_mode2": [0x756, 0x762, 0x76e, 0x77a]}

def f32(x): return struct.unpack("<f", struct.pack("<f", x))[0]

def ev_gain_index(ev, flag):
    """0x536dc5a0..0x536dc5e4 (Read): vcvt.s32 truncates toward zero; unsigned range check."""
    if not flag: return 8
    k = int(f32(ev) * 10.0) + 10
    if not (0 <= k <= 20): return 8
    return d[F(EV_MAP) + 2 * k]

def tdiv(a, b): return fc.tdiv(a, b)


class H:
    """Harness around the real code (fresh structures per call)."""
    def __init__(self):
        self.e = e = Emu(stubs={0x536F00C4: HEAP + 0x300000, 0x536F028C: None, ASSERT: None,
                                TC_CORE: None, DEFAULTS_SUB: None, STACK_FAIL: None})
        self.obj, self.inp, self.C = e.alloc(0x400), e.alloc(0x9000), e.alloc(0x80000)
        self.cond, self.cm = e.alloc(0x200), e.alloc(0x100)
        self.tc, self.regs = e.alloc(0x900), e.alloc(0x2000)
        self.rng = random.Random(1234)

    def setup(self, tone, sat=4, hue=4, toning=0, filt=0, rgb=(0, 0, 0), b7e=0, raw_flag=0, ev=0.0,
              randomise=False):
        e, C, inp = self.e, self.C, self.inp
        if randomise:
            e.u.mem_write(C, bytes(self.rng.getrandbits(8) for _ in range(0x2000)) * 0x40)
            e.u.mem_write(inp, bytes(self.rng.getrandbits(8) for _ in range(0x82A0)))
        else:
            e.u.mem_write(C, b"\0" * 0x80000); e.u.mem_write(inp, b"\0" * 0x9000)
        e.u.mem_write(inp + 0x82A0, b"\0" * 0x40)                 # mode flags 0x82ac..0x82b7, 0x82cc
        e.u.mem_write(inp + 0x82D0, struct.pack("<I", C))
        e.w8(inp + 0x82B1, raw_flag)
        e.u.mem_write(C + 0x77C, b"\0" * 0x48)                    # image-control block 0x77c..0x7c3
        e.u.mem_write(C + 0x77C, bytes([tone, sat, hue] + [4] * 6))
        if tone in TONING_BYTE: e.w8(C + TONING_BYTE[tone], toning)
        e.w8(C + 0x78A, filt)
        e.u.mem_write(C + 0x78C, struct.pack("<3h", *rgb))
        e.u.mem_write(C + 0x6D4, struct.pack("<f", ev))
        e.w8(C + 0xB7E, b7e)
        e.u.mem_write(self.obj, b"\0" * 0x400)
        for b in (self.cond, self.cm): e.u.mem_write(b, b"\0" * 0x200)

    def build(self):
        self.e.call(COND_BUILDER, self.obj, self.inp, self.cond)

    def cond_fields(self):
        e, c = self.e, self.cond
        return {"08": e.r32(c + 8), "0c": e.r32(c + 0xC), "18": e.r32(c + 0x18), "28": e.r32(c + 0x28),
                "52": e.r8(c + 0x52), "57": e.r8(c + 0x57), "58": e.r8(c + 0x58), "5a": e.r16(c + 0x5A),
                "5c": e.r8(c + 0x5C), "60": e.r16(c + 0x60), "79": e.r8(c + 0x79),
                "7c": [e.r16(c + 0x7C + 2 * k) for k in range(3)]}

    def cm_calc(self, scramble=False):
        e = self.e
        if scramble:   # keep only the fields 0x536deecc reads (Read): +8, +0x52, +0x57, +0x58, +0x5a, +0x79, +0x7c..0x81
            keep = bytes(e.u.mem_read(self.cond, 0x200))
            junk = bytearray(self.rng.getrandbits(8) for _ in range(0x200))
            for lo, hi in ((8, 0xC), (0x52, 0x53), (0x57, 0x59), (0x5A, 0x5C), (0x79, 0x7A), (0x7C, 0x82)):
                junk[lo:hi] = keep[lo:hi]
            e.u.mem_write(self.cond, bytes(junk))
        e.u.mem_write(self.cm, b"\0" * 0x100)
        e.call(CM_CALC, self.cm, self.cond)
        m = [fc.s16(e.r32(self.cm + 4 + 4 * k)) for k in range(9)]
        return [m[0:3], m[3:6], m[6:9]]

    def tc_words(self):
        e = self.e
        e.u.mem_write(self.tc, b"\0" * 0x900); e.u.mem_write(self.regs, b"\0" * 0x2000)
        e.call(TC_SET, self.tc, self.cond, self.regs)
        raw = [e.r16(self.regs + 0x1080 + 2 * k) & 0x3FF for k in range(4)]
        return [x - 0x400 if x & 0x200 else x for x in raw], [e.rs16(self.tc + 8 + 2 * k) for k in range(4)]

    def pre_step(self):
        e = self.e
        e.call(PRE_STEP, self.obj, self.inp, self.cond)
        return {"44": e.r16(self.cond + 0x44), "46": e.r16(self.cond + 0x46), "48": e.r16(self.cond + 0x48),
                "4a": e.r16(self.cond + 0x4A), "4c": e.r16(self.cond + 0x4C), "4e": e.r16(self.cond + 0x4E),
                "50": e.r16(self.cond + 0x50), "obj19c": e.r8(self.obj + 0x19C)}


def main():
    out_dir = os.path.join(REPO, "work", "imaging")
    if "--out" in sys.argv: out_dir = sys.argv[sys.argv.index("--out") + 1]
    h = H(); checks = 0
    J = {"firmware": "GR IIIx 1.60 (work/fwdc243b-v160.decoded.bin)",
         "labels": "Read = from code/data at the address; Emulated = real function run in unicorn, matched by Python"}

    # ------------------------------------------------------------ A: selector + independence
    A = {"cond+0x57": "Saturation step = ImageTuning +0x1e0 (0x536dc4ac/0x536dc514) = C+0x77d for colour looks, "
                      "4 for the four mono looks (0x536db7d8). map 0x53dc1400 is the identity.",
         "sat_map_0x53dc1400": list(d[F(fc.SAT_MAP):F(fc.SAT_MAP) + 9]), "per_look": {}}
    assert A["sat_map_0x53dc1400"] == list(range(9))
    for tone, name in LOOKS.items():
        res = []
        for sat in range(9):
            h.setup(tone, sat=sat); h.build(); base = h.cond_fields(); cm0 = h.cm_calc()
            exp57 = 4 if tone in (0x0D, 0x0E, 0x0F, 0x10) else sat
            assert base["57"] == exp57, (name, sat, base["57"]); checks += 1
            assert cm0 == h.cm_calc(scramble=True), (name, sat, "cm reads other cond fields"); checks += 1
            # same image-control bytes, everything else in C and in input[0:0x82a0] random
            h.setup(tone, sat=sat, randomise=True); h.build()
            assert h.cond_fields() == base, (name, sat, h.cond_fields(), base); checks += 1
            assert h.cm_calc() == cm0; checks += 1
            res.append(base["57"])
        A["per_look"][name] = res
    A["independence"] = ("Emulated: with C (0x80000 bytes, incl. WB mode/K at +0x770, WB gains, ISO/AE floats at "
                         "+0xb60..) and input[0..0x82a0] randomised, cond+0x08/0c/18/28/52/57/58/5a/5c/60/79/7c..80 and "
                         "the ColorMatrix output are unchanged; the ColorMatrix calc ignores every other cond byte.")
    J["A_colormatrix_selector"] = A

    # ------------------------------------------------------------ B: RAW-dev exposure gain
    T = u16v(GAIN_T, 17)
    B = {"source": "cond+0x58 = map[(int)(C+0x6d4*10)+10] if input+0x82b1 else 8 (0x536dc5a0..0x536dc5e4). "
                   "input+0x82b1 = C+0xad9 (0x53505ad0..0x53505ae4); C+0x6d4 = CommonProperty float, property id 0x87 "
                   "(setter 0x5355637c).",
         "ev_map_0x53dbd20c": [d[F(EV_MAP) + 2 * k] for k in range(21)],
         "gain_T_0x53dc140c": T,
         "T_k_approx_128*2^((k-8)/8)_for_k": [k for k in range(17) if T[k] != 128 or k == 8],
         "by_ev": {}}
    for k in range(17):          # T[k] ~ 128*2^((k-8)/8) (within 1) where it differs from 128 (Read)
        if T[k] != 128 or k == 8: assert abs(T[k] - 128 * 2 ** ((k - 8) / 8)) < 1, (k, T[k])
    evs = [round(-1 + 0.1 * i, 1) for i in range(21)] + [1 / 3, 2 / 3, -1 / 3, -2 / 3, 1.5, -1.5]
    for tone in (0x0B, 0x0C, 0x0D):
        idx = fc.data_index(tone, 0); mono = tone in MONO_ROWS
        for ev in evs:
            for flag in (0, 1):
                h.setup(tone, sat=6 if not mono else 4, raw_flag=flag, ev=ev); h.build()
                gi = ev_gain_index(ev, flag)
                assert h.e.r8(h.cond + 0x58) == gi, (tone, ev, flag, h.e.r8(h.cond + 0x58), gi); checks += 1
                exp = fc.color_matrix(idx, 6 if not mono else 4, mono_w=(0xAAA,) * 3 if mono else None, gain_idx=gi)
                assert h.cm_calc() == exp, (tone, ev, flag); checks += 1
                if tone == 0x0B and flag:
                    B["by_ev"]["%+.3f" % ev] = {"gain_index": gi, "gain": T[gi] / 128}
    J["B_raw_dev_gain"] = B

    # ------------------------------------------------------------ C: filter effect
    e = h.e
    dbuf = e.alloc(0xC00); dthis = e.alloc(0x100)
    e.call(DEFAULTS_INIT, dthis, dbuf)
    D = bytes(e.u.mem_read(dbuf, 0xB28))
    hs = lambda o: struct.unpack_from("<h", D, o)[0]
    slots = {}
    for mode, offs in FILTER_SLOT_R_OFFS.items():
        slots[mode] = [[hs(o), hs(o + 4), hs(o + 8)] for o in offs]
    ref = slots["mode0"]
    assert all(v == ref for v in slots.values()), slots; checks += 1
    assert ref == [[10, 70, 20], [40, 50, 10], [90, 20, -10], [120, -10, -10]], ref
    C_ = {"rule": "C+0x78a == 1 -> rows (w,w,w) with w = trunc(pct*8192/100) of C+0x78c/0x78e/0x790 (s16, %); "
                  "otherwise 0x0aaa each (0x536dc510..0x536dc74c). Applies only to Monotone, Soft Monotone, "
                  "Hi-Contrast B&W (cond+0x79). Every reader of C+0x78a compares it with 1 (on/off).",
          "slot_defaults_RGB_pct (Emulated 0x5323f424)": {"Custom%d" % (i + 1): v for i, v in enumerate(ref)},
          "off_weights_Q13": [0xAAA] * 3, "register_Q8": {}}
    for tone in sorted(MONO_ROWS):
        name = LOOKS[tone]; C_["register_Q8"][name] = {}
        for i, rgb in enumerate([None] + ref):
            filt = 0 if rgb is None else 1
            h.setup(tone, filt=filt, rgb=rgb or (0, 0, 0)); h.build()
            w = (0xAAA,) * 3 if rgb is None else tuple(tdiv(x * 8192, 100) for x in rgb)
            assert tuple(h.cond_fields()["7c"][k] & 0xFFFF for k in range(3)) == tuple(x & 0xFFFF for x in w); checks += 1
            m = h.cm_calc(); assert m == fc.color_matrix(fc.data_index(tone, 0), 4, mono_w=w), (name, rgb); checks += 1
            C_["register_Q8"][name]["Off" if rgb is None else "Custom%d" % i] = {"weights_Q13": list(w), "matrix": m}
    # maker-note unpack (StoreImageQueue 0x535c10a0): byte0 low nibble ==1 -> on; bits 4/5/6 = sign of R/G/B
    src = e.alloc(0x10); Cb = e.alloc(0x1000)
    for packed, exp in [((0x01, 10, 70, 20), (1, 10, 70, 20)), ((0x41, 90, 20, 10), (1, 90, 20, -10)),
                        ((0x61, 120, 10, 10), (1, 120, -10, -10)), ((0x02, 30, 59, 11), (0, 30, 59, 11)),
                        ((0x10, 5, 6, 7), (0, -5, 6, 7))]:
        e.u.mem_write(src, bytes(packed)); e.u.mem_write(Cb, b"\0" * 0x1000)
        e.call(SIQ_UNPACK_FILTER, 0, src, Cb)
        got = (e.r8(Cb + 0x78A), e.rs16(Cb + 0x78C), e.rs16(Cb + 0x78E), e.rs16(Cb + 0x790))
        assert got == exp, (packed, got); checks += 1
    C_["makernote_pack"] = "4 bytes: b0 bits0-3 = on (1) / off, b0 bit4/5/6 = R/G/B negative, b1..b3 = |R|,|G|,|B| % (Emulated 0x535c10a0)"
    C_["playback_edit_filter"] = ("BaseMakeAdjust (playback edit) has its own Filter list --/R/G/B/IR "
                                  "(0x532ad500); its weights were not traced.")
    J["C_filter_effect"] = C_

    # ------------------------------------------------------------ D: ToneControl words
    Dd = {"rule": "obj+8..0xe = 4 x s16 from [cond+8]+0x3c, or +0x40 when cond+0x53 (0x536e9c38..0x536e9c68); "
                  "written as 10-bit fields to R2Y regs +0x1080..0x1086 (0x536e91a8). cond+0x53 = C+0xb7e (still, "
                  "0x536dc254) / C+0x7c0==1 (input+0x82ac!=0).",
          "flag_struct_0x53ddda60": {"bytes0_8": list(d[F(0x53DDDA60):F(0x53DDDA60) + 9]),
                                     "luma_weights": list(d[F(0x53DDDA69):F(0x53DDDA69) + 3]),
                                     "u16_0xc_0x16": u16v(0x53DDDA6C, 6)},
          "per_look": {}}
    assert u32(TC_FLAGS_PP) == 0x53DDDA60
    for tone, name in LOOKS.items():
        rows = {}
        for b7e in (0, 1):
            for tn in (range(9) if tone in TONING_BYTE else [0]):
                h.setup(tone, toning=tn, b7e=b7e); h.build()
                regs, objw = h.tc_words()
                Dst = u32(fc.CM_BY_INDEX + 4 * fc.data_index(tone, tn))
                exp = s16v(u32(Dst + (0x40 if b7e else 0x3C)), 4)
                assert objw == exp and regs == [((x & 0x3FF) ^ 0x200) - 0x200 for x in exp], (name, tn, b7e, regs, exp)
                checks += 1
                rows.setdefault("cond53=%d" % b7e, {})[str(tn)] = regs
        Dd["per_look"][name] = rows
    retro = {}
    for tn in range(9):
        cb = fc.cbcr_offsets(0x13, tn)
        retro[str(tn)] = {"ui_step": tn - 4, "tonecontrol_words": Dd["per_look"]["Retro"]["cond53=0"][str(tn)],
                          "tonecontrol_words_cond53": Dd["per_look"]["Retro"]["cond53=1"][str(tn)],
                          "CbCr_offset_B (D34,D38)": cb[:2]}
    Dd["retro_by_toning_byte"] = retro
    J["D_tonecontrol_words"] = Dd

    # ------------------------------------------------------------ E: UI names (Read)
    E = {"bleach_bypass (0x532ac7cc)": {"1": cstr(0x5407133C), "2": cstr(0x54022670), "3": cstr(0x53D4C61C)},
         "monotone (0x532ac688)": {str(i): cstr(a) for i, a in enumerate(
             [0x5407133C, 0x53B21D70, 0x53B2F108, 0x5403EA78, 0x5403DA88, 0x53B2F110])},
         "retro (0x532ac8a4)": "0..3 -> '%d' with -4..-1, 4 -> '%d' 0, 5..8 -> '+%d' 1..4",
         "filter_custom (0x532acaa0)": "0 '--', 1..4 '%d' (Custom slot)",
         "base_make_filter (0x532ad500)": {str(i): cstr(a) for i, a in enumerate(
             [0x5407133C, 0x53B2F108, 0x5403EA78, 0x5403DA88, 0x53B2227C])}}
    assert E["bleach_bypass (0x532ac7cc)"] == {"1": "--", "2": "C", "3": "W"}
    J["E_ui_names"] = E

    # ------------------------------------------------------------ F: pre-step / per-look index offsets
    off = [struct.unpack_from("<i", d, F(LOOK_OFF) + 4 * i)[0] for i in range(23)]
    cs_ptrs = [u32(u32(CS_TABLE + 4) + 4 * i) for i in range(0x90)]
    Fx = {"look_offset_0x53dbd1b0": {LOOKS[t]: off[t] for t in LOOKS},
          "cond+0x4e": "sat + 4 + look_offset[tone] (0x536dd3e0..0x536dd42c); used with +0x46/+0x48/+0x4a to pick "
                       "parameter sets in CoordinateScale (0x536e4c80), ColorLpf (0x536e4e44) and ToneControl",
          "coordinate_scale_sets_distinct": len(set(cs_ptrs)), "per_look_emulated": {}}
    for tone, name in LOOKS.items():
        for sat in (0, 4, 8):
            h.setup(tone, sat=sat)
            r = h.pre_step()
            s = 4 if tone in (0x0D, 0x0E, 0x0F, 0x10) else sat
            assert r["4e"] == s + 4 + off[tone], (name, sat, r); checks += 1
            if sat == 4: Fx["per_look_emulated"][name] = r
    for ev in (-1.0, -0.5, 1 / 3, 1.0):
        h.setup(0x0B, raw_flag=1, ev=ev); r = h.pre_step()
        assert r["4a"] == ev_gain_index(ev, 1), (ev, r); checks += 1
    Fx["cond+0x4a"] = "same EV index as cond+0x58 (0x536dd334..0x536dd494), 8 when input+0x82b1 == 0"
    J["F_index_offsets"] = Fx

    J["emulation_checks_passed"] = checks
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "fw-colour2.json")
    json.dump(J, open(path, "w"), indent=1)
    print("wrote", path, "checks passed:", checks)


if __name__ == "__main__":
    main()
