"""Unicorn harness for GR IIIx 1.60 RTOS code (offline, read-only). Shared by fw_spatial.py."""
import os, struct
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import *

REPO = os.environ.get("REPO", os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))
FW = os.environ.get("GR_FW", os.path.join(REPO, "work", "fwdc243b-v160.decoded.bin"))
BASE, OFF = 0x53000000, 0x10870
DATA_LMA, DATA_VMA, DATA_LEN = 0x5407B540, 0x55000000, 0x3A080   # startup table 0x53000450 (Read)
STOP, HEAP, STACK = 0x5FFFF000, 0x60000000, 0x63000000
MALLOC, FREE, ASSERT = 0x536AF31C, 0x536AF358, 0x536B93D0

d = open(FW, "rb").read()
def fo(v): return v - BASE + OFF
def F(v):
    if DATA_VMA <= v < DATA_VMA + DATA_LEN: return fo(v - DATA_VMA + DATA_LMA)
    return fo(v)
def u32(v): return struct.unpack("<I", d[F(v):F(v) + 4])[0]
def rd(v, n): return d[F(v):F(v) + n]
def vec(v, n, fmt):
    sz = struct.calcsize(fmt); return list(struct.unpack("<%d%s" % (n, fmt), rd(v, n * sz)))

class Emu:
    def __init__(self, stubs=None):
        u = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        size = DATA_VMA - BASE
        u.mem_map(BASE, size); u.mem_write(BASE, d[OFF:OFF + size])
        u.mem_map(DATA_VMA, 0x900000)
        u.mem_write(DATA_VMA, d[fo(DATA_LMA):fo(DATA_LMA) + DATA_LEN])
        u.mem_map(STOP, 0x1000)
        u.mem_map(HEAP, 0x2000000)
        u.mem_map(STACK - 0x100000, 0x100000)
        u.reg_write(UC_ARM_REG_C1_C0_2, u.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
        u.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        self.u, self.heap = u, HEAP
        self.stubs = {FREE: None, ASSERT: None}
        self.stubs.update(stubs or {})
        self.trace = None
        u.hook_add(UC_HOOK_CODE, self._hook)
    def _hook(self, u, addr, size, _):
        if self.trace is not None: self.trace.add(addr)
        if addr == MALLOC:
            n = u.reg_read(UC_ARM_REG_R0); u.reg_write(UC_ARM_REG_R0, self.alloc(max(n, 4)))
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR)); return
        if addr in self.stubs:
            r = self.stubs[addr]
            if callable(r): r = r(self)
            if r is not None: u.reg_write(UC_ARM_REG_R0, r & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
    def alloc(self, n):
        a = self.heap; self.heap += (n + 0xFF) & ~0xFF
        self.u.mem_write(a, b"\0" * n); return a
    def call(self, fn, *args, count=200_000_000):
        u = self.u
        regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
        sp = STACK - 0x1000
        for r, v in zip(regs, args[:4]): u.reg_write(r, v & 0xFFFFFFFF)
        extra = args[4:]
        if extra:
            u.mem_write(sp, b"".join(struct.pack("<I", x & 0xFFFFFFFF) for x in extra))
        u.reg_write(UC_ARM_REG_SP, sp)
        u.reg_write(UC_ARM_REG_LR, STOP)
        u.emu_start(fn, STOP, count=count)
        return u.reg_read(UC_ARM_REG_R0)
    def w(self, a, b): self.u.mem_write(a, bytes(b))
    def w8(self, a, v): self.u.mem_write(a, bytes([v & 0xFF]))
    def w16(self, a, v): self.u.mem_write(a, struct.pack("<H", v & 0xFFFF))
    def w32(self, a, v): self.u.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))
    def wf(self, a, v): self.u.mem_write(a, struct.pack("<f", v))
    def r(self, a, n): return bytes(self.u.mem_read(a, n))
    def r8(self, a): return self.r(a, 1)[0]
    def r16(self, a): return struct.unpack("<H", self.r(a, 2))[0]
    def rs16(self, a): return struct.unpack("<h", self.r(a, 2))[0]
    def r32(self, a): return struct.unpack("<I", self.r(a, 4))[0]
    def v(self, a, n, fmt):
        sz = struct.calcsize(fmt); return list(struct.unpack("<%d%s" % (n, fmt), self.r(a, n * sz)))
