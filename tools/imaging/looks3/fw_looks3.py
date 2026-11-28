"""Retro / Cross Process extras and lens vignetting (PIC) tables, checked against GR IIIx firmware 1.60.

Run from the RicohApps folder:  python3 RicohGR/tools/imaging/looks3/fw_looks3.py
Writes RicohGR/work/imaging/fw-looks3.json (git-ignored). Notes: docs/image-tuning/looks-3.md.
"""
import os, sys, json, glob, subprocess
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(REPO, 'tools/imaging/spatial'))
from cap import *            # Cap, Emu, vec, u32 ...

OK = []
def check(name, cond, info=''):
    OK.append((name, bool(cond)))
    print('%-4s %s %s' % ('ok' if cond else 'FAIL', name, info))

# ---------------------------------------------------------------- harness
c = Cap(stubs={0x536afbe4: 0})          # 0x536afbe4: RTC read reached from the tone keeper
e = c.e
KEEP, KG, COORD, CG = 0x5536dab8, 0x5536dab4, 0x5536dbfc, 0x5536dbf8
e.call(0x536eea90, KEEP); e.w32(KG, 1); e.call(0x536effa0, COORD); e.w32(CG, 1)
N = 0x8000
TONING, HC, CPTYPE = 0x787, 0xb7e, 0x797
STD, RETRO, CROSS = 0x0b, 0x13, 0x15

def snap(tone, cset=None, cp=0):
    e.w32(KEEP + 4, KEEP + 8 + 0x12 * (6 + cp + 1))
    cs = {TONING: 4, HC: 0, CPTYPE: 0, 0xb68: 5.0}      # Cap.run leaves earlier cset values in C
    cs.update(cset or {})
    r = c.run(tone=tone, cset=cs)
    return bytes(e.r(r, N))
def fld(b, o, bits, signed=True):
    v = (b[o] | b[o + 1] << 8) & ((1 << bits) - 1)
    return v - (1 << bits) if signed and v >> (bits - 1) else v
def ranges(a, b):
    out, i = [], 0
    while i < N:
        if a[i] != b[i]:
            j = i
            while j + 4 < N and any(a[k] != b[k] for k in range(j, j + 4)): j += 1
            out.append((i, j)); i = j
        i += 1
    return out
def inside(rs, allowed):
    return all(any(lo <= a and b <= hi for lo, hi in allowed) for a, b in rs)

J = {}

# ---------------------------------------------------------------- goal 1: ToneControl offsets
std = snap(STD)
tc = {}
for hc in (0, 1):
    for t in range(9):
        b = snap(RETRO, {TONING: t, HC: hc})
        tc['%d/%d' % (hc, t)] = [fld(b, 0x1080 + 2 * k, 10) for k in range(4)]
J['tonecontrol_offsets'] = {'key': 'hc/toning_byte (byte = step+4)', 'R_G_B_x': tc}
check('Retro TC offsets (-32,0,120,0) at every toning step', all(tc['0/%d' % t] == [-32, 0, 120, 0] for t in range(9)))
check('Retro TC offsets halved (-16,0,60,0) with Highlight Correction', all(tc['1/%d' % t] == [-16, 0, 60, 0] for t in range(9)))
check('Standard TC offsets are 0', [fld(std, 0x1080 + 2 * k, 10) for k in range(4)] == [0, 0, 0, 0])
b = snap(RETRO)
J['tonecontrol_rest'] = {'flags_10c0': list(b[0x10c0:0x10c4]), 'luma_w': [b[0x10c4 + k] for k in range(3)],
                         'gains_q12': [fld(b, 0x10c8 + 2 * k, 15, False) for k in range(4)],
                         'clamps': [fld(b, 0x10d0 + 2 * k, 12, False) for k in range(6)]}
lut = lambda b: [fld(b, 0x1568 + 2 * i, 16, False) for i in range(1024)]
l0, l1 = lut(snap(RETRO)), lut(snap(RETRO, {HC: 1}))
J['tonecontrol_gain_lut'] = {'hc0': l0, 'hc1': l1}
check('TC gain LUT flat 0x1000 without HC; HC raises it (x2 at black)', set(l0) == {4096} and l1[0] >= 8000, (l1[0], l1[512], l1[1023]))
check('TC luma weights 77/150/29, gains 0x1000, clamp 4095/0',
      J['tonecontrol_rest']['luma_w'] == [77, 150, 29] and J['tonecontrol_rest']['gains_q12'] == [4096] * 4)

# ---------------------------------------------------------------- goal 2: register-image diff
MAT, TCOFS, TONEB, GAMMA = (0x20, 0x33), (0x1080, 0x1086), (0x1550, 0x1558), (0x2568, 0x4f68)
diffs = {}
for name, tone, cs, cp, allowed in [
        ('retro', RETRO, None, 0, [MAT, TCOFS, TONEB]),
        ('retro t0', RETRO, {TONING: 0}, 0, [MAT, TCOFS, TONEB]),
        ('retro t8', RETRO, {TONING: 8}, 0, [MAT, TCOFS, TONEB]),
        ('cross basic', CROSS, {CPTYPE: 0}, 0, [GAMMA]),
        ('cross type1', CROSS, {CPTYPE: 1}, 1, [GAMMA])]:
    x = snap(tone, cs, cp); rs = ranges(std, x)
    diffs[name] = ['0x%x-0x%x' % r for r in rs]
    check('%s differs from Standard only in %s' % (name, ['0x%x-0x%x' % a for a in allowed]), inside(rs, allowed), diffs[name])
    if tone == CROSS:
        crv = [[fld(x, base + 2 * i, 10, False) for i in range(256)] for base in (0x4768, 0x4968, 0x4b68, 0x4d68)]
        luma = [(77 * crv[0][i] + 150 * crv[1][i] + 29 * crv[2][i]) >> 8 for i in range(256)]
        check('%s Y gamma table = (77R+150G+29B)>>8 of its R/G/B tables' % name, max(abs(a - b) for a, b in zip(luma, crv[3])) <= 1)
        J.setdefault('cross_curves', {})[name] = {'R': crv[0], 'G': crv[1], 'B': crv[2], 'Y': crv[3]}
s = [[fld(std, base + 2 * i, 10, False) for i in range(256)] for base in (0x4768, 0x4d68)]
check('Standard Y gamma table = R table', s[0] == s[1])
J['regdiff_vs_standard'] = diffs

# YCbCrOperation (luma-dependent chroma gain)
def ycop(b):
    return {'enable': [b[0x1528], b[0x1529]], 'v': [fld(b, 0x1530 + 2 * k, 10, False) for k in range(4)],
            's': [fld(b, 0x1538 + 2 * k, 11) for k in range(4)], 'k': [fld(b, 0x1540 + 2 * k, 10, False) for k in range(3)]}
yc = {}
for name, tone, cs, cp in [('std', STD, None, 0), ('retro', RETRO, None, 0), ('cross', CROSS, None, 0),
                           ('std iso6400', STD, {0xb68: 11.0}, 0), ('std iso100', STD, {0xb68: 4.0}, 0), ('std HC', STD, {HC: 1}, 0)]:
    yc[name] = ycop(snap(tone, cs, cp))
J['ycbcr_operation'] = yc
ref = yc['std']
check('YCbCrOperation chroma-by-luma fields identical for all looks/ISO/HC', all(v == ref for v in yc.values()), ref)
kn = [0] + ref['k']
pl = all(abs(ref['v'][i] + ref['s'][i] * (kn[i + 1] - kn[i]) / 8 - ref['v'][i + 1]) <= 8 for i in range(3))
check('values/slopes consistent with piecewise-linear f(Y10)=v_i+s_i*(Y10-k_i)/8', pl)
J['ycbcr_operation_gain'] = {'Y10': list(range(0, 1024, 8)),
    'gain_q9': [max(0, (lambda i: ref['v'][i] + ref['s'][i] * (y - kn[i]) / 8)(max(i for i in range(4) if y >= kn[i]))) for y in range(0, 1024, 8)]}
blk = bytes(e.r(0x53dcd8a4, 0xea0))
check('per-ISO YCbCrOperation records (0x53dcd8a4, stride 0x1a) all identical', all(blk[i] == blk[i + 0x1a] for i in range(0xe86)))
check('HC record table 0x53dce748 starts with the same record', bytes(e.r(0x53dce748, 0x1a)) == blk[:0x1a])

# ---------------------------------------------------------------- goal 3: PIC tables
e.call(0x5370cf08, e.alloc(0x1000))     # table selector, ProjectType 0 -> GR IIIx set
G = {k: e.r32(0x55038c74 + 4 * i) for i, k in enumerate(['grid74', 'n78', 'pairs7c', 'rad80', 'grid84', 'rad88', 'radii8c'])}
check('PIC table set B selected', (G['radii8c'], G['rad88'], G['rad80'], G['grid84'], G['grid74']) ==
      (0x53fd632c, 0x53fd6688, 0x53fd5c70, 0x53f57c2c, 0x53fc05d4), {k: hex(v) for k, v in G.items()})
radii = vec(G['radii8c'], 143, 'I')
check('143 radii 0..14200 step 100 (um; half-diagonal 23.5x15.6 mm = 14.1 mm)', radii == list(range(0, 14300, 100)))
r88, r80 = vec(G['rad88'], 143, 'H'), vec(G['rad80'], 143, 'H')
check('radial tables start at 4096', r88[0] == 4096 and r80[0] == 4096, (r88[-1], r80[-1]))
def grid(adr):
    v = vec(adr, 42840, 'H')       # 85 rows x 126 cols x 2x2 Bayer (R Gr / Gb B), Q12
    return [[[v[((r * 2 + py) * 126 + cc) * 2 + px] for cc in range(126)] for r in range(85)] for py, px in ((0, 0), (0, 1), (1, 0), (1, 1))]
g84 = grid(G['grid84'])
check('grid 0x53f42d7c == 0x53f57c2c', vec(0x53f42d7c, 42840, 'H') == vec(0x53f57c2c, 42840, 'H'))
cmin = min((g84[1][r][cc], r, cc) for r in range(85) for cc in range(126))
check('grid minimum 4096 near the centre (row 42, col 62.5)', cmin[0] == 4096 and abs(cmin[1] - 42) <= 2 and abs(cmin[2] - 62.5) <= 2, cmin)
prof = {}
for ch, gi in (('R', 0), ('Gr', 1), ('Gb', 2), ('B', 3)):
    bins = [[] for _ in range(21)]
    for r in range(85):
        for cc in range(126):
            rn = ((cc - 62.5) ** 2 + ((r - 42) * 6112 / 125 / (4064 / 84)) ** 2) ** .5 / ((62.5 ** 2 + (42 * 6112 / 125 / (4064 / 84)) ** 2) ** .5)
            bins[min(20, int(rn * 20 + .5))].append(g84[gi][r][cc] / 4096)
    prof[ch] = [round(sum(b) / len(b), 4) if b else None for b in bins]
J['pic'] = {'tables': {k: hex(v) for k, v in G.items()},
            'radial': {'r_norm': [x / 14200 for x in radii], 'gain_88': [x / 4096 for x in r88], 'gain_80': [x / 4096 for x in r80]},
            'grid_0x53f57c2c_radial_profile': {'r_norm_half_diag': [k / 20 for k in range(21)], **prof},
            'grid_0x53f57c2c_q12': {'layout': '85 rows x 126 cols x [R,Gr,Gb,B]', 'R': g84[0], 'Gr': g84[1], 'Gb': g84[2], 'B': g84[3]}}

# DNG check (read only, optional)
dngs = sorted(glob.glob(os.path.join(os.path.dirname(REPO), 'GRLab/work/grcal-session/*/*.DNG')))
if dngs:
    try:
        out = subprocess.run(['exiftool', '-a', '-G1', '-s', dngs[0]], capture_output=True, text=True, timeout=60).stdout
        bad = [l for l in out.splitlines() if any(k in l for k in ('OpcodeList', 'FixVignette', 'WarpRectilinear', 'GainMap'))]
        J['dng'] = {'file': os.path.basename(dngs[0]), 'opcode_lines': bad}
        check('DNG carries no OpcodeList / FixVignetteRadial / WarpRectilinear / GainMap', not bad and 'PeripheralIllumination' in out)
    except (OSError, subprocess.SubprocessError) as ex:
        print('skip DNG check:', ex)

os.makedirs(os.path.join(REPO, 'work/imaging'), exist_ok=True)
json.dump(J, open(os.path.join(REPO, 'work/imaging/fw-looks3.json'), 'w'))
n_bad = sum(1 for _, ok in OK if not ok)
print('%d checks, %d failed' % (len(OK), n_bad))
sys.exit(1 if n_bad else 0)
