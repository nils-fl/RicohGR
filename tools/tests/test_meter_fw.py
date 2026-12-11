"""The firmware snap meter's RAM prototype (tools/focus/meter_fw.py) in the unicorn ARM emulator.

The hook runs inside the camera's own function: the stock 1.60 image is mapped at 0x53000000 (read-only,
as the RTOS maps it), the site carries its bl, the block sits at CAVE, and each test calls the real
ApplySnapDistance 0x532af3d4. The functions they call are stubs that record their
arguments. FWM.BIN runs against a page model of /dev/mem. Needs the decoded 1.60 image, clang and unicorn."""
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = ROOT / "work" / "fwdc243b-v160.decoded.bin"
if not IMAGE.exists():
    pytest.skip("decoded 1.60 image missing (tools/firmware/gr_unpack.py)", allow_module_level=True)
sys.path[:0] = [str(ROOT / "tools" / a) for a in ("firmware", "af", "focus")]
unicorn = pytest.importorskip("unicorn")
from unicorn import arm_const as A  # noqa: E402

import af_debug_card as card  # noqa: E402
import focus_probe3 as p3  # noqa: E402
import meter_fw as mfw  # noqa: E402

OFF, BASE, RLEN = 0x10870, 0x53000000, 17520064
ROM_SIZE = 0x1100000                      # to 0x54100000: the image and CAVE
RAM, RAM_SIZE = 0x55000000, 0x400000
STACK = 0x7F000000
SENTINEL = 0x7E000000
SETOBJ, LA, LB, LC = 0x55300000, 0x55310000, 0x55320000, 0x55330000
MODEL, MSG = 0x55067958, 0x55340000      # ShootingModel (+0x2c the lock byte), a message
EVENTS = 0x550645F0
REG = {n: getattr(A, f"UC_ARM_REG_R{n}") for n in range(13)}

_rom = None


def rom():
    global _rom
    if _rom is None:
        _rom = IMAGE.read_bytes()[OFF:OFF + RLEN]
    return _rom


class Cam:
    """The RTOS: image, block and sites installed, RAM with the settings and the lens chain."""

    def __init__(self, focus=0, lens=1830, hyper=0, on=1, settings=True):
        uc = self.uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
        uc.mem_map(BASE, ROM_SIZE)
        uc.mem_write(BASE, rom())
        blob = mfw.hook_blob()
        uc.mem_write(mfw.CAVE, blob)
        for a, stock, new in mfw.SITES:
            assert self.u32(a) == stock
            self.w32(a, new)
        uc.mem_map(RAM, RAM_SIZE)
        uc.mem_map(STACK - 0x10000, 0x10000)
        uc.mem_map(SENTINEL, 0x1000)
        self.w32(mfw.CAVE + mfw.CB["on"], on)
        self.w32(mfw.CAVE + mfw.CB["hyper"], hyper)
        self.w32(p3.SETTINGS_PTR, SETOBJ if settings else 0)
        self.w32(SETOBJ + p3.OFF["focus"], 0x000D0000 | focus)
        self.w32(mfw.LENS_ROOT, LA)
        self.w32(LA + mfw.LENS_A, LB)
        self.w32(LB, LC)
        self.w32(LC + mfw.LENS_MM, lens)
        # As the RTOS's page table (0x53004000, APX for 0x53000000..0x541fffff): the image and the block
        # read-only, so a store into either faults (camera runs 22-24 hung there).
        uc.mem_protect(BASE, ROM_SIZE, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        self.calls = []
        self.stubs = {}
        uc.hook_add(unicorn.UC_HOOK_CODE, self.code)

    def u32(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def cb(self, name):
        return self.u32(mfw.CAVE + mfw.CB[name])

    def stub(self, addr, name, ret=0):
        self.stubs[addr] = (name, ret)

    def code(self, uc, address, size, _):
        if address == SENTINEL:
            uc.emu_stop()
            return
        if address in self.stubs:
            name, ret = self.stubs[address]
            self.calls.append((name,) + tuple(uc.reg_read(REG[n]) for n in range(4)))
            uc.reg_write(A.UC_ARM_REG_R0, ret(self) if callable(ret) else ret)
            uc.reg_write(A.UC_ARM_REG_PC, uc.reg_read(A.UC_ARM_REG_LR))

    def call(self, fn, *args):
        uc = self.uc
        for n, v in enumerate(args):
            uc.reg_write(REG[n], v)
        for n in range(len(args), 13):
            uc.reg_write(REG[n], 0xA0A0A000 + n)          # callee-saved values to compare
        self.saved = {n: uc.reg_read(REG[n]) for n in range(4, 12)}
        uc.reg_write(A.UC_ARM_REG_SP, STACK - 0x100)
        uc.reg_write(A.UC_ARM_REG_LR, SENTINEL)
        uc.emu_start(fn, SENTINEL, count=100000)
        assert uc.reg_read(A.UC_ARM_REG_PC) == SENTINEL
        assert uc.reg_read(A.UC_ARM_REG_SP) == STACK - 0x100
        assert {n: uc.reg_read(REG[n]) for n in range(4, 12)} == self.saved
        return uc.reg_read(A.UC_ARM_REG_R0)

    def posts(self):
        return [c[2] for c in self.calls if c[0] == "post"]


# --- the distance -----------------------------------------------------------------------------------------

def apply(slot_cm, focus=10, **kw):
    cam = Cam(**kw)
    cam.stub(0x5320AD88, "app", 0x55068224)
    cam.stub(0x5320B31C, "focusmodel", 0x55069000)
    cam.stub(0x532AF07C, "slot", slot_cm)
    cam.stub(0x5326C5F8, "focusmode", focus)
    cam.stub(0x532AEB68, "apply", 0)
    r0 = cam.call(0x532AF3D4, MODEL, 0x1234)
    return r0, [c[2] for c in cam.calls if c[0] == "apply"]


@pytest.mark.parametrize("cm,mm", [(30, 300), (40, 400), (100, 1000), (150, 1500), (250, 2500), (350, 3500),
                                   (500, 5000)])
def test_slots_stay_stock_with_the_switch_off(cm, mm):
    assert apply(cm, on=0) == (1, [mm])


@pytest.mark.parametrize("cm", [30, 100, 250, 500])
def test_the_lens_distance_replaces_every_slot(cm):
    assert apply(cm, lens=1830) == (1, [1830])


@pytest.mark.parametrize("lens", [0, 1000000, 0xFFFFFFFF])
def test_no_lens_distance_keeps_the_slot(lens):
    assert apply(250, lens=lens) == (1, [2500])


@pytest.mark.parametrize("lens,hyper,want", [(1830, 0, 1830), (1830, 1500, 1500), (120, 0, mfw.NEAR_MM),
                                             (90000, 0, 65535), (4000, 4000, 4000), (3999, 4000, 3999)])
def test_snap_distance_is_the_lens_within_near_and_hyperfocal(lens, hyper, want):
    """As snap_meter's meter(): min(subject, hyperfocal), at least the nearest snap, at most 65535."""
    assert apply(250, lens=lens, hyper=hyper) == (1, [want])


@pytest.mark.parametrize("kw", [dict(cm=-1 & 0xFFFFFFFF), dict(cm=250, focus=11)])
def test_infinity_stays_infinity(kw):
    assert apply(kw["cm"], focus=kw.get("focus", 10), lens=1830) == (1, [0xFFFFFFFF])


def test_the_block_fits_and_the_sites_reach_it():
    blob = mfw.hook_blob()
    assert len(blob) <= 0x1000 - (mfw.CAVE & 0xFFF)
    assert struct.unpack_from("<I", blob, 0)[0] == mfw.MAGIC
    assert 0x53001000 <= mfw.CAVE and mfw.CAVE + len(blob) <= 0x53002000    # the stock zero page, zero in run 21
    entry = dict(zip(mfw.STOCK, mfw.ENTRY.values()))
    for a, stock, new in mfw.SITES:
        assert mfw.bl(a, mfw.CAVE + entry[a]) == new


CAVE_PAGE = (0x53001000, 0x53002000)
WIPE = (0x53000C00, 0x53002000)          # from the boot code's end to the build header (which is read)


def test_the_cave_page_is_zero_and_unreferenced_in_stock():
    import array
    import rtos_analysis as r
    lo, hi = CAVE_PAGE
    assert rom()[lo - BASE:hi - BASE] == bytes(hi - lo)
    assert rom()[0x53000D4C - BASE:0x53000D50 - BASE] != bytes(4)          # the boot code's last pool word
    assert rom()[0x53002000 - BASE:0x53002005 - BASE] == b"RICOH"            # the build header
    assert not [v for v in r.build_xrefs() if WIPE[0] <= v < WIPE[1]]       # no movw/movt pair
    words = array.array("I", rom()[:len(rom()) & ~3])
    lits = [BASE + 4 * i for i, w in enumerate(words) if WIPE[0] <= w < WIPE[1]]
    assert lits == [0x53A59398, 0x53A7A078]                                  # in one blob, stored twice
    assert rom()[0x53A59398 - BASE - 0x40:0x53A59398 - BASE + 0x40] == rom()[0x53A7A078 - BASE - 0x40:0x53A7A078 - BASE + 0x40]
    for lit in lits:                                                          # no ldr [pc] loads them
        for a in range(lit - 0x1000, lit + 0x1000, 4):
            w = words[(a - BASE) // 4]
            if (w & 0x0F7F0000) == 0x051F0000:
                assert a + 8 + (w & 0xFFF if (w >> 23) & 1 else -(w & 0xFFF)) != lit


GRMOD = ROOT / "work" / "firmware-grmod-dimaf" / "FWDC243B.BIN"


@pytest.mark.skipif(not GRMOD.exists(), reason="GR Mod build missing (work/firmware-grmod-dimaf)")
def test_the_cave_page_is_the_same_in_gr_mods_build():
    import gr_unpack
    g = gr_unpack.unpack(GRMOD.read_bytes())[OFF:OFF + 0x4000]
    diff = [BASE + i for i in range(0, 0x4000, 4) if g[i:i + 4] != rom()[i:i + 4]]
    assert diff == [0x53000460]
    assert g[CAVE_PAGE[0] - BASE:CAVE_PAGE[1] - BASE] == bytes(0x1000)


def test_the_rtos_maps_the_block_read_only():
    """The boot page table: 1 MB sections, APX set (read-only) over the image and the block, RAM writable."""
    import rtos_analysis as r
    ttb = r.u32(0x530002CC + 8 + 0x160)
    assert ttb == 0x53004000
    sect = lambda a: r.u32(ttb + 4 * (a >> 20))      # noqa: E731
    assert (sect(mfw.CAVE) >> 15) & 1 == 1 and sect(mfw.CAVE) & 3 == 2
    assert (sect(p3.SETTINGS_PTR) >> 15) & 1 == 0 and (sect(p3.SETTINGS_PTR) >> 10) & 3 == 3


# --- FWM.BIN ----------------------------------------------------------------------------------------------

ELF_BASE, HEADERS, DEV_VA = 0x10000, 84, 0x40000000


class Dev:
    """/dev/mem as pages: mmap2 copies a page in, exit writes every mapping back."""

    def __init__(self, cave=b"", sites=None, identity=card.GR3X_160):
        self.mem = {}
        r = rom()
        for a, stock, new in mfw.SITES:
            self.put(a, (sites or {}).get(a, stock))
        self.put(card.RTOS_IDENTITY, identity)
        for i in range(0, len(cave), 4):
            self.put(mfw.CAVE + i, struct.unpack_from("<I", cave, i)[0])
        self.rom = r
        self.holes = set()

    def page(self, p):
        return self.mem.setdefault(p, bytearray(0x1000))

    def put(self, a, v):
        struct.pack_into("<I", self.page(a >> 12), a & 0xFFF, v & 0xFFFFFFFF)

    def get(self, a):
        return struct.unpack_from("<I", self.page(a >> 12), a & 0xFFF)[0]

    def cb(self, name):
        return self.get(mfw.CAVE + mfw.CB[name])

    def run(self, *args, elf=None, flags=0x101002):
        elf = elf or mfw.loader_bin()
        out = self.out = bytearray()
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
        uc.mem_map(ELF_BASE, (len(elf) + 0xFFF) & ~0xFFF)
        uc.mem_write(ELF_BASE, elf)
        uc.mem_map(STACK - 0x10000, 0x10000)
        argv = [b"FWM.BIN"] + [a.encode() for a in args]
        strs, ptrs, p = b"", [], STACK - 0x8000
        for a in argv:
            ptrs.append(p + len(strs))
            strs += a + b"\0"
        uc.mem_write(p, strs)
        sp = STACK - 0xC000
        uc.mem_write(sp, struct.pack(f"<{len(ptrs) + 3}I", len(argv), *ptrs, 0, 0))
        uc.reg_write(A.UC_ARM_REG_SP, sp)
        maps, result, self.flushes = [], [], 0

        def svc(uc, intno, _):
            r = lambda n: uc.reg_read(REG[n])   # noqa: E731
            nr, ret = r(7), 0
            if nr == 1:
                result.append(r(0))
                uc.emu_stop()
                return
            if nr == 5:
                assert self.string(uc, r(0)) == "/dev/mem" and r(1) == flags
                ret = 3
            elif nr == 192:
                assert r(4) == 3 and r(1) == 4096 and r(3) == 1 and r(0) == 0
                if r(5) in self.holes:
                    uc.reg_write(A.UC_ARM_REG_R0, -22 & 0xFFFFFFFF)
                    return
                va = DEV_VA + 0x1000 * len(maps)
                uc.mem_map(va, 0x1000)
                uc.mem_write(va, bytes(self.page(r(5))))
                maps.append((va, r(5)))
                ret = va
            elif nr == 0xF0002:
                self.flushes += 1
            elif nr == 91:
                assert r(1) == 4096 and any(va == r(0) for va, _ in maps)
            elif nr == 4:
                assert r(0) == 1
                out.extend(uc.mem_read(r(1), r(2)))
                ret = r(2)
            else:
                raise AssertionError(f"unexpected syscall {nr:#x}")
            uc.reg_write(A.UC_ARM_REG_R0, ret & 0xFFFFFFFF)

        uc.hook_add(unicorn.UC_HOOK_INTR, svc)
        uc.emu_start(ELF_BASE + HEADERS, 0, count=2000000)
        assert result, "FWM.BIN did not exit"
        for va, pg in maps:
            self.mem[pg] = bytearray(uc.mem_read(va, 0x1000))
        return result[0]

    @staticmethod
    def string(uc, a):
        b = bytes(uc.mem_read(a, 64))
        return b[:b.index(0)].decode()

    def sites(self):
        return [self.get(a) for a, _, _ in mfw.SITES]


STOCKS = [s for _, s, _ in mfw.SITES]
BLS = [n for _, _, n in mfw.SITES]


def test_load_puts_the_block_patches_the_sites_and_switches_on():
    d = Dev()
    assert d.run("a", "1f4c") == 0
    blob = mfw.hook_blob()
    assert bytes(d.page(mfw.CAVE >> 12)[mfw.CAVE & 0xFFF:][:len(blob)]) == blob[:0x04] + struct.pack("<II", 1, 0x1F4C) + blob[0x0C:]
    assert d.sites() == BLS and (d.cb("on"), d.cb("hyper")) == (1, 0x1F4C) and d.flushes == 2 + len(mfw.SITES)


def test_load_again_after_off():
    d = Dev()
    assert d.run("a", "1000") == 0
    assert d.run("o") == 0 and d.sites() == STOCKS and d.cb("on") == 0
    assert d.cb("magic") == mfw.MAGIC                     # the block stays, off: a stale bl reaches the passthrough
    assert d.run("a", "2000") == 0
    assert d.sites() == BLS and (d.cb("on"), d.cb("hyper"), d.cb("near")) == (1, 0x2000, mfw.NEAR_MM)


def test_hyper_and_off():
    d = Dev()
    assert d.run("a", "1000") == 0
    assert d.run("h", "abc") == 0 and d.cb("hyper") == 0xABC and d.cb("on") == 1 and d.sites() == BLS
    assert d.run("o") == 0 and d.cb("on") == 0 and d.sites() == STOCKS
    assert d.run("o") == 0 and d.sites() == STOCKS                 # twice: nothing to do


@pytest.mark.parametrize("dev,args,code", [
    (dict(identity=0x12345678), ("a", "1000"), 3),
    (dict(cave=b"\1\0\0\0"), ("a", "1000"), 8),                    # something else lives there
    (dict(sites={mfw.DISTANCE_SITE: 0xE1A00000}), ("a", "1000"), 5),
    (dict(), ("h", "1000"), 10),                                   # nothing loaded
    (dict(), ("c",), 9),                                           # gone with the counters
    (dict(), ("a",), 9),
    (dict(), ("a", "zz"), 9),
    (dict(), ("x",), 9),
    (dict(), (), 9),
])
def test_loader_refuses(dev, args, code):
    d = Dev(**dev)
    before = {k: bytes(v) for k, v in d.mem.items()}
    assert d.run(*args) == code
    if code != 5:
        assert {k: bytes(v) for k, v in d.mem.items() if k in before} == before


def test_loader_refuses_other_code_with_our_magic():
    blob = bytearray(mfw.hook_blob())
    blob[0x44] ^= 1
    d = Dev(cave=bytes(blob))
    assert d.run("a", "1000") == 7 and d.sites() == STOCKS


def test_a_site_already_hooked_is_left_and_the_rest_done():
    d = Dev(sites={mfw.DISTANCE_SITE: BLS[0]})
    assert d.run("a", "1000") == 0 and d.sites() == BLS


# --- the watcher's meter mode with the hooks (WATCH.SH against watch_harness's mocks) ----------------------

import watch_harness as wh  # noqa: E402


def fw_rows(cm=250):
    """U2 in AF-S at 2.5 m; a half-press on 1.83 m; Fn to Snap and back to AF; P."""
    return [(1, "U2", "2.8", 7000, 2500, 1, 100), (3, "U2", "2.8", 7000, 1830, 1, 101),
            (5, "U2", "2.8", 7000, 1830, 1, 102), (8, "U2", "2.8", 7000, 1830, 10, 103),
            (10, "U2", "2.8", 7000, 1830, 1, 104), (13, "P", "2.8", 7000, 1830, 1, 105), (14, "P", "2.8", 7000, 1830, 1, 106)]


def test_watcher_loads_the_hook_on_the_meter_mode_and_unloads_it_on_leaving(tmp_path):
    log, relay, fwm, _ = wh.run_watch(tmp_path, fw_rows(), meter_fw=True, lang=0)
    calls = fwm.split("\n")
    assert calls[0].startswith("a ") and calls[-2] == "o", fwm
    hyper = int(calls[0].split()[1], 16)
    assert int(wh.awk_out(tmp_path, 'meter 999999 "2.8"')[0]) == hyper
    assert "meter fw on hyper" in log and "meter fw off rc 0" in log and "meter fw sites" in log
    assert relay == ""                                        # no relay batches: Fn switches, the hook measures


def test_watcher_writes_the_measured_distance_into_the_snap_label(tmp_path):
    log, _, _, patch = wh.run_watch(tmp_path, fw_rows(), meter_fw=True, lang=0)
    assert "meter fw label 2.5m cm 250 lens 2500" not in log           # the stock text: nothing to write
    assert "meter fw label stock 2.5m cm 250 lens 2500" in log, log
    assert "meter fw label 1.8m cm 250 lens 1830 snap 1830" in log, log
    assert patch.split("\n").count("L.BIN ") == 1, patch                # patched once, for 1.83 m
    assert patch.rstrip("\n").split("\n")[-1] == "L.BIN restore"     # and back on leaving U2


def test_watcher_follows_a_new_subject_with_the_label(tmp_path):
    rows = fw_rows()[:2] + [(5, "U2", "2.8", 7000, 640, 1, 102), (7, "U2", "2.8", 7000, 640, 1, 103), (8, "P", "2.8", 7000, 640, 1, 104)]
    log, _, _, patch = wh.run_watch(tmp_path, rows, meter_fw=True, lang=0)
    assert "meter fw label 1.8m cm 250" in log and "meter fw label 64cm cm 250 lens 640 snap 640" in log, log
    assert [l for l in patch.split("\n") if l] == ["L.BIN ", "L.BIN restore", "L.BIN ", "L.BIN restore"], patch


def test_watcher_leaves_a_label_it_cannot_write(tmp_path):
    log, _, _, patch = wh.run_watch(tmp_path, fw_rows(), meter_fw=True, lang=0, snap_cm=200)
    assert log.count("meter fw label off cm 200") == 1 and "L.BIN " not in patch, (log, patch)


def test_watcher_follows_the_aperture(tmp_path):
    rows = [(1, "U2", "2.8", 7000, 2500, 1, 100), (3, "U2", "5.6", 7000, 2500, 1, 101), (5, "P", "5.6", 7000, 2500, 1, 102)]
    log, _, fwm, _ = wh.run_watch(tmp_path, rows, meter_fw=True)
    h = [c for c in fwm.split("\n") if c.startswith("h ")]
    assert len(h) == 1 and int(h[0].split()[1], 16) == int(wh.awk_out(tmp_path, 'meter 999999 "5.6"')[0])


def test_watcher_logs_a_refused_load_and_stays_out_of_the_way(tmp_path):
    log, relay, fwm, patch = wh.run_watch(tmp_path, fw_rows(), meter_fw=True, fw_fail=8, lang=0)
    assert "meter fw load 8" in log and fwm.split("\n")[:-1] == ["a " + fwm.split()[1]]
    assert relay == "" and "L.BIN " not in patch


def test_card_has_the_loader_only_with_the_option():
    import focus_watch as fw
    assert "WATCH/FWM.BIN" not in " ".join(fw.card_files())
    files = fw.card_files(meter_fw=True)
    assert files[next(k for k in files if k.endswith("WATCH/FWM.BIN"))] == mfw.loader_bin()
    assert "fwm a" in files[next(k for k in files if k.endswith("WATCH.SH"))].decode()


# --- SCAN.BIN ---------------------------------------------------------------------------------------------

def test_scan_counts_nonzero_words_per_page():
    d = Dev()
    base = 0x540D0000
    d.put(base + 0x10, 5)
    d.put(base + 0x2000, 1)
    d.put(base + 0x2FFC, 0xFFFFFFFF)
    for i in range(0, 0x1000, 4):
        d.put(base + 0x3000 + i, i + 1)
    d.holes.add((base + 0x4000) >> 12)
    assert d.run("540d0000", "6", elf=mfw.scan_bin(), flags=0x101000) == 0
    assert [v for _, v in mfw.scan_decode(bytes(d.out), base)] == [1, 0, 2, 1024, 0xFFFF, 0]
    assert d.flushes == 0


@pytest.mark.parametrize("args", [("540d0010", "1"), ("540d0000", "0"), ("540d0000", "1001"), ("52fff000", "1"),
                                  ("5ffff000", "2"), ("540d0000",), ("x", "1")])
def test_scan_refuses(args):
    d = Dev()
    assert d.run(*args, elf=mfw.scan_bin(), flags=0x101000) == 9 and not d.out


def test_scan_areas_cover_the_block_and_its_neighbours():
    (a, n), = mfw.SCAN_AREAS
    assert a < mfw.CAVE and a + (n << 12) > mfw.CAVE + 0x1000


def test_the_watcher_read_fits_samp():
    assert mfw.READ_WORDS <= mfw.SAMP_MAX_EXTRAS


def test_the_hooks_never_store_into_the_block():
    """Every str/stm in the hook code goes through sp or a register the handler passed in (r0 the model)."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    md = Cs(CS_ARCH_ARM, CS_MODE_ARM)
    blob = mfw.hook_blob()
    pool = blob.index(struct.pack("<I", mfw.LENS_ROOT))
    stores = [(i.address, i.mnemonic, i.op_str) for i in md.disasm(blob[0x40:pool], mfw.CAVE + 0x40)
              if i.mnemonic.startswith(("str", "stm", "push"))]
    assert stores and all(m == "push" for _, m, op in stores), stores
