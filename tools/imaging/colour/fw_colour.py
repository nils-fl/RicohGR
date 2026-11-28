#!/usr/bin/env python3
"""Extract the Image Control colour tables from GR IIIx firmware 1.60 (read-only, offline).

Usage:  python3 fw_colour.py [--no-emu]      (writes work/imaging/fw-colour.json)

What it does
  1. Reads the per-look tables straight from the decoded image (addresses below; see fw-colour.md).
  2. Recomputes the hardware register values in Python, the way the firmware code does.
  3. Unless --no-emu: runs the real firmware functions in unicorn (fw_emu.py) for every
     look / saturation / hue / toning step and asserts both give identical numbers.

Addresses (VMA, RTOS base 0x53000000 at file offset 0x10870; .data VMA 0x55000000 is loaded
from LMA 0x5407b540, 0x3a080 bytes, per the startup table at 0x53000450).
"""
import json, os, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fw_emu import Emu, HEAP, d, fo, DATA_LMA, DATA_VMA, DATA_LEN  # noqa: E402

# ---------------------------------------------------------------- raw readers
def F(v):
    if DATA_VMA <= v < DATA_VMA + DATA_LEN:
        return fo(v - DATA_VMA + DATA_LMA)
    return fo(v)
def u32(v): return struct.unpack("<I", d[F(v):F(v) + 4])[0]
def s16v(v, n): return list(struct.unpack("<%dh" % n, d[F(v):F(v) + 2 * n]))
def s32v(v, n): return list(struct.unpack("<%di" % n, d[F(v):F(v) + 4 * n]))
def mat(v): return [s16v(v, 9)[i * 3:i * 3 + 3] for i in range(3)]

# ---------------------------------------------------------------- addresses (Read)
CM_BY_INDEX = 0x55018D94     # ColorMatrix data struct per data index (26 x ptr), 0x536dc294
MA_BY_INDEX = 0x55018CF0     # MultiAxial data per data index, 0x536dc2a0 (all 0x53dc2ba0)
YH_BY_INDEX = 0x55018E4C     # YCbCrMatrix hue data per data index, 0x536dc2bc
SAT_MAP = 0x53DC1400         # cond+0x57 -> saturation matrix index (identity 0..8), 0x536def04
GAIN_T = 0x53DC140C          # 17 x u16 gain table indexed by cond+0x58, 0x536deff8
ADOBE = 0x53DC1430           # extra matrix when cond+0x52 (C+0x7be == 1), 0x536def80
YCC_BASE = 0x53DC1444        # 3x3 s32 RGB->YCbCr (Q8), 0x536e4734

LOOKS = {  # image tone id (C+0x77c) -> look; Inferred from UI order + per-look parameter names
    0x0B: "Standard", 0x0C: "Vivid", 0x0D: "Monotone", 0x0E: "Soft Monotone",
    0x0F: "Hard Monotone", 0x10: "Hi-Contrast B&W", 0x11: "Positive Film",
    0x12: "Bleach Bypass", 0x13: "Retro", 0x14: "HDR Tone", 0x15: "Cross Processing",
    0x16: "Negative Film",
}
MONO_ROWS = {0x0D, 0x0E, 0x10}          # cond+0x79 set (0x536dc4c8..0x536dc4f8)
TONING_BYTE = {0x0D: 0x785, 0x0E: 0x785, 0x0F: 0x785, 0x10: 0x785,
               0x12: 0x786, 0x13: 0x787, 0x14: 0x788}   # -> obj+0x1f0 (emulated 0x536db7d8)


def data_index(tone, toning):
    """0x536dc26c..0x536dc288, 0x536dc7dc, 0x536dc818 (Read)."""
    if tone == 0x12:
        return 0x16 if toning == 2 else 0x17 if toning == 3 else 0x12
    if tone == 0x14:
        return 0x18 if toning in (1, 2) else 0x14
    if tone == 0x16:
        return 0x19
    return tone


# ---------------------------------------------------------------- arithmetic as in the code
def mul13_floor(A, B):      # 0x536deddc / 0x536e46b0: (sum + 0x1000) >> 13, floor
    return [[(sum(A[i][k] * B[k][j] for k in range(3)) + 0x1000) >> 13 for j in range(3)] for i in range(3)]
def tdiv(a, b):             # C-style truncating division
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q
def mul13_trunc(A, B):      # 0x536dee50: trunc((sum + 0x1000) / 8192)
    return [[tdiv(sum(A[i][k] * B[k][j] for k in range(3)) + 0x1000, 8192) for j in range(3)] for i in range(3)]
def s16(x): x &= 0xFFFF; return x - 0x10000 if x & 0x8000 else x


def color_matrix(idx, sat, mono_w=None, adobe=False, gain_idx=8, gain_scale=0x100):
    """0x536deecc. Returns the 3x3 RGB->RGB register matrix, signed 12-bit, Q8 (256 = 1.0)."""
    D = u32(CM_BY_INDEX + 4 * idx)
    D0, D4 = mat(u32(D + 0)), mat(u32(D + 4))
    if mono_w is not None:
        A = [list(mono_w)] * 3
    else:
        A = mat(u32(u32(D + 8) + 4 * d[F(SAT_MAP) + sat]))
    M = [[s16(x) for x in r] for r in mul13_floor(A, D4)]
    if adobe:
        M = [[s16(x) for x in r] for r in mul13_floor(mat(ADOBE), M)]
    M = mul13_trunc(M, D0)
    g = min((struct.unpack("<H", d[F(GAIN_T) + 2 * gain_idx:F(GAIN_T) + 2 * gain_idx + 2])[0] * gain_scale) >> 8, 0x2000)
    M = [[s16(tdiv(x * g, 4096)) for x in r] for r in M]
    if mono_w is None:                      # rows forced to sum to g (white kept), 0x536df04c
        for i in range(3):
            M[i][i] = s16(2 * g - sum(M[i][j] for j in range(3) if j != i))
    return [[max(-0x800, min(0x7FF, x)) for x in r] for r in M]


def ycc_matrix(idx, hue):
    """0x536e4720: H[hue] x BT.601 base. Signed 9-bit register values, Q8."""
    H = s32v(u32(u32(u32(YH_BY_INDEX + 4 * idx)) + 4 * hue), 9)
    H = [H[0:3], H[3:6], H[6:9]]
    B = s32v(YCC_BASE, 9); B = [B[0:3], B[3:6], B[6:9]]
    return mul13_floor(H, B), H


def cbcr_offsets(idx, toning, adobe=False):
    """0x536e73d0 (cond+0x94 == 0 path). Returns obj+0xa,+0xc,+0xe,+0x10 =
    (D34[t], D38[t], D2c[t], D30[t]), signed 16-bit."""
    D = u32(CM_BY_INDEX + 4 * idx)
    t = lambda o: s16v(u32(D + o) + 2 * toning, 1)[0]
    a, b, c, e = t(0x34), t(0x38), t(0x2C), t(0x30)
    if adobe:  # 0x536e7468..0x536e7504
        def fix(x, y):
            x2 = ((249 * x + 22 * y + 0x80) + (0xFF if (249 * x + 22 * y + 0x80) < 0 else 0)) >> 8
            x2 = s16(x2)
            y2 = (-11 * x2 + 180 * y + 0x80); y2 = s16((y2 + (0xFF if y2 < 0 else 0)) >> 8)
            return x2, y2
        c, e = fix(c, e)
        a, b = fix(a, b)
    return [a, b, c, e]


# ---------------------------------------------------------------- emulation of the real code
class Real:
    def __init__(self):
        self.e = e = Emu(stubs={0x536F00C4: HEAP + 0x300000, 0x536F028C: None})
        self.obj, self.inp, self.C = e.alloc(0x400), e.alloc(0x9000), e.alloc(0x80000)
        self.cond, self.cm, self.yc, self.yo = e.alloc(0x200), e.alloc(0x100), e.alloc(0x100), e.alloc(0x100)
        e.u.mem_write(self.inp + 0x82D0, struct.pack("<I", self.C))

    def run(self, tone, sat=4, hue=4, toning=0, filt=0, rgb=(0, 0, 0), adobe=False, sub=0):
        e, C = self.e, self.C
        e.u.mem_write(C + 0x700, b"\0" * 0x100)
        e.u.mem_write(C + 0x77C, bytes([tone, sat, hue] + [4] * 6))
        if tone in TONING_BYTE: e.w8(C + TONING_BYTE[tone], toning)
        e.w8(C + 0x78A, filt)
        e.u.mem_write(C + 0x78C, struct.pack("<3h", *rgb))
        e.w8(C + 0x797, sub)
        e.w8(C + 0x7BE, 1 if adobe else 0)
        for b in (self.obj, self.cond, self.cm, self.yc, self.yo): e.u.mem_write(b, b"\0" * 0x100)
        e.call(0x536DC0F4, self.obj, self.inp, self.cond)   # condition builder
        e.call(0x536DEECC, self.cm, self.cond)               # ColorMatrixTuning calc
        e.call(0x536E4720, self.yc, self.cond)               # YCbCrMatrixTuning calc
        e.call(0x536E73D0, self.yo, self.cond)               # YCbCrOperationTuning calc
        cm = [s16(e.r32(self.cm + 4 + 4 * k)) for k in range(9)]
        yc = [((e.r32(self.yc + 4 * k) & 0x1FF) ^ 0x100) - 0x100 for k in range(9)]
        yo = [e.rs16(self.yo + o) for o in (0xA, 0xC, 0xE, 0x10)]
        return [cm[0:3], cm[3:6], cm[6:9]], [yc[0:3], yc[3:6], yc[6:9]], yo, e.r32(self.cond + 8)


def s9(M): return [[((x & 0x1FF) ^ 0x100) - 0x100 for x in r] for r in M]


def main():
    emu = None if "--no-emu" in sys.argv else Real()
    checks = 0
    out = {
        "firmware": "GR IIIx 1.60 (fwdc243b-v160.decoded.bin)",
        "conventions": {
            "matrix": "out = M . in (column vectors), rows listed first",
            "Q13": "8192 = 1.0 (source tables)", "Q8": "256 = 1.0 (register values)",
            "steps": "user step -4..+4 is stored as 0..8 (4 = neutral)",
            "pipeline": "RGB_out = sat[s] x look x cam (x AdobeRGB if selected); then gamma; then "
                        "YCbCr = hue[h] x BT601; then Cb/Cr offsets (toning)",
        },
        "shared": {
            "cam_matrix_Q13 (D+0 @0x53dc2b58)": mat(0x53DC2B58),
            "adobe_rgb_Q13 @0x53dc1430": mat(ADOBE),
            "ycc_base_Q8 @0x53dc1444": [s32v(YCC_BASE, 9)[i * 3:i * 3 + 3] for i in range(3)],
            "gain_table_u16 @0x53dc140c": list(struct.unpack("<17H", d[F(GAIN_T):F(GAIN_T) + 34])),
            "multiaxial_data @0x53dc2ba0": "same block for every data index; hue-axis words (0x53dc3198, 0x53dc2bb8) are all zero",
        },
        "looks": {},
    }
    # shared saturation and hue matrices (colour looks)
    satp = u32(u32(CM_BY_INDEX + 4 * 0x0B) + 8)
    out["shared"]["saturation_Q13 @0x%08x" % satp] = {str(s - 4): mat(u32(satp + 4 * s)) for s in range(9)}
    huep = u32(u32(YH_BY_INDEX + 4 * 0x0B))
    out["shared"]["hue_Q13 @0x%08x" % huep] = {str(h - 4): [s32v(u32(huep + 4 * h), 9)[i * 3:i * 3 + 3] for i in range(3)] for h in range(9)}

    for tone, name in LOOKS.items():
        ntoning = {0x12: 4, 0x13: 9, 0x14: 3}.get(tone, 6 if tone in TONING_BYTE else 1)
        look = {"tone_id": tone, "variants": {}}
        for tn in range(ntoning):
            idx = data_index(tone, tn)
            D = u32(CM_BY_INDEX + 4 * idx)
            v = {"data_index": idx, "cm_struct": "0x%08x" % D,
                 "look_matrix_Q13": mat(u32(D + 4)),
                 "look_matrix_addr": "0x%08x" % u32(D + 4),
                 "sat_array_addr": "0x%08x" % u32(D + 8),
                 "cbcr_offsets [D34,D38,D2c,D30]": cbcr_offsets(idx, tn),
                 "tonecontrol_words D+0x3c": s16v(u32(D + 0x3C), 4),
                 "cm_register_Q8": {}, "ycc_register_Q8": {}}
            mono = tone in MONO_ROWS
            sats = [4] if (mono or tone in (0x0F,)) else range(9)
            for s in sats:
                cm = color_matrix(idx, s, mono_w=(0xAAA,) * 3 if mono else None)
                v["cm_register_Q8"][str(s - 4)] = cm
                if emu:
                    rc, ry, ro, _ = emu.run(tone, sat=s, toning=tn)
                    assert rc == cm, (name, tn, s, rc, cm); checks += 1
                    assert ro == v["cbcr_offsets [D34,D38,D2c,D30]"], (name, tn, ro); checks += 1
                    if emu and s in (0, 8):   # AdobeRGB path
                        rc, ry, ro, _ = emu.run(tone, sat=s, toning=tn, adobe=True)
                        assert rc == color_matrix(idx, s, adobe=True, mono_w=(0xAAA,) * 3 if mono else None), (name, "adobe")
                        assert ro == cbcr_offsets(idx, tn, adobe=True), (name, "adobe off", ro, cbcr_offsets(idx, tn, adobe=True))
                        checks += 2
            hues = [4] if tone in (0x0D, 0x0E, 0x0F, 0x10) else range(9)
            for h in hues:
                yc, _ = ycc_matrix(idx, h)
                v["ycc_register_Q8"][str(h - 4)] = s9(yc)
                if emu:
                    _, ry, _, _ = emu.run(tone, hue=h, toning=tn)
                    assert ry == s9(yc), (name, tn, h, ry, s9(yc)); checks += 1
            if mono and emu:   # custom filter (C+0x78a == 1, weights in % at C+0x78c/e/0x790)
                rgb = (30, 59, 11)
                w = tuple(tdiv(x * 8192, 100) for x in rgb)
                rc, _, _, _ = emu.run(tone, toning=tn, filt=1, rgb=rgb)
                assert rc == color_matrix(idx, 4, mono_w=w), (name, "filter"); checks += 1
            look["variants"][str(tn)] = v
        out["looks"][name] = look
    out["emulation_checks_passed"] = checks
    REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
    path = os.path.join(REPO, "work", "imaging", "fw-colour.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(out, open(path, "w"), indent=1)
    print("wrote", path, "emulation checks:", checks)


if __name__ == "__main__":
    main()
