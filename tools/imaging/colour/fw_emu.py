"""Minimal unicorn harness for GR IIIx 1.60 RTOS code (read-only, offline)."""
import struct
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UcError
from unicorn.arm_const import *

import os
REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
FW = os.environ.get("GR_FW", os.path.join(REPO, "work", "fwdc243b-v160.decoded.bin"))
BASE, OFF = 0x53000000, 0x10870
# startup section table at 0x53000450 (Read): LMA 0x5407b540 -> VMA 0x55000000, 0x3a080 bytes; bss to 0x55804374
DATA_LMA, DATA_VMA, DATA_LEN = 0x5407B540, 0x55000000, 0x3A080
STOP = 0x5FFFF000
HEAP = 0x60000000
STACK = 0x61000000

d = open(FW, "rb").read()


def fo(v):
    return v - BASE + OFF


class Emu:
    def __init__(self, stubs=()):
        u = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        size = DATA_VMA - BASE  # code + rodata + .data LMA
        u.mem_map(BASE, size)
        u.mem_write(BASE, d[OFF:OFF + size])
        u.mem_map(DATA_VMA, 0x900000)  # .data + .bss
        u.mem_write(DATA_VMA, d[fo(DATA_LMA):fo(DATA_LMA) + DATA_LEN])
        u.mem_map(STOP, 0x1000)
        u.mem_map(HEAP, 0x400000)
        u.mem_map(STACK - 0x100000, 0x100000)
        # enable VFP
        u.reg_write(UC_ARM_REG_C1_C0_2, u.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
        u.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        self.u = u
        self.heap = HEAP
        self.stubs = dict(stubs)
        if self.stubs:
            u.hook_add(UC_HOOK_CODE, self._hook)

    def _hook(self, u, addr, size, _):
        if addr in self.stubs:
            ret = self.stubs[addr]
            if ret is not None:
                u.reg_write(UC_ARM_REG_R0, ret)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    def alloc(self, n):
        a = self.heap
        self.heap += (n + 0xFF) & ~0xFF
        self.u.mem_write(a, b"\0" * n)
        return a

    def call(self, fn, *args):
        u = self.u
        regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
        for r, v in zip(regs, args):
            u.reg_write(r, v)
        u.reg_write(UC_ARM_REG_SP, STACK - 0x100)
        u.reg_write(UC_ARM_REG_LR, STOP)
        u.emu_start(fn, STOP, count=2_000_000)
        return u.reg_read(UC_ARM_REG_R0)

    def w8(self, a, v): self.u.mem_write(a, bytes([v & 0xFF]))
    def r8(self, a): return self.u.mem_read(a, 1)[0]
    def r16(self, a): return struct.unpack("<H", self.u.mem_read(a, 2))[0]
    def rs16(self, a): return struct.unpack("<h", self.u.mem_read(a, 2))[0]
    def r32(self, a): return struct.unpack("<I", self.u.mem_read(a, 4))[0]
    def rs32(self, a): return struct.unpack("<i", self.u.mem_read(a, 4))[0]
