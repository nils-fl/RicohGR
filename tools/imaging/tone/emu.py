"""Unicorn harness for GR IIIx 1.60 RTOS functions (read-only, offline)."""
import os, struct
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import *

REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
FW = os.path.join(REPO, "work/fwdc243b-v160.decoded.bin")
BASE, OFF = 0x53000000, 0x10870
RTOS_LEN = 0x10b55c0            # docs/gr3x-vs-gr4.html §3.1 (Read)
RAM, INIT_VA, INIT_LEN = 0x55000000, 0x5407b540, 0x3a080   # initialised RAM image -> 0x55000000
STACK, SCRATCH, RET = 0x60000000, 0x61000000, 0x6f000000

data = open(FW, "rb").read()
def fo(v): return v - BASE + OFF

class Emu:
    def __init__(self):
        u = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        size = (RTOS_LEN + 0xfff) & ~0xfff
        u.mem_map(BASE, size)
        u.mem_write(BASE, data[OFF:OFF + RTOS_LEN])
        u.mem_map(RAM, 0x01000000)                      # RTOS RAM: init data + zero bss
        u.mem_write(RAM, data[fo(INIT_VA):fo(INIT_VA) + INIT_LEN])
        u.mem_map(STACK - 0x100000, 0x100000)
        u.mem_map(SCRATCH, 0x100000)
        u.mem_map(RET, 0x1000)
        u.mem_write(RET, b"\xfe\xff\xff\xea")            # b . (sentinel)
        # enable VFP/NEON
        u.reg_write(UC_ARM_REG_C1_C0_2, u.reg_read(UC_ARM_REG_C1_C0_2) | (0xf << 20))
        u.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        self.u = u
    def call(self, fn, *args, max_insn=50_000_000):
        u = self.u
        regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
        for r, a in zip(regs, args): u.reg_write(r, a)
        u.reg_write(UC_ARM_REG_SP, STACK - 0x100)
        u.reg_write(UC_ARM_REG_LR, RET)
        u.emu_start(fn, RET, count=max_insn)
        return u.reg_read(UC_ARM_REG_R0)
    def w(self, a, b): self.u.mem_write(a, b)
    def r(self, a, n): return bytes(self.u.mem_read(a, n))
    def u16s(self, a, n): return list(struct.unpack("<%dH" % n, self.r(a, 2 * n)))
