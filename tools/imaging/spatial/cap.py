"""Full ImageTuning (still) built by its own ctor/Create/Initialize, run per capture via 0x536dd51c."""
import os, sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from emu import *
NEW, DELETE = 0x536AF2A8, 0x536AF2E4
class E2(Emu):
    def _hook(self,u,addr,size,_):
        if addr==NEW:
            n=u.reg_read(UC_ARM_REG_R0); u.reg_write(UC_ARM_REG_R0,self.alloc(max(n,4))); u.reg_write(UC_ARM_REG_PC,u.reg_read(UC_ARM_REG_LR)); return
        if addr==DELETE: u.reg_write(UC_ARM_REG_PC,u.reg_read(UC_ARM_REG_LR)); return
        return Emu._hook(self,u,addr,size,_)
TUNER_NAMES=['Interpolation','ColorMatrix','MultiAxial','LumaNr','YCbCrMatrix','ColorReference','CoordinateScale','ColorLpf','EdgeEnhancement','YCbCrOperation','Gamma','ToneControl','ResizeEdge','Suppress','Reduce']
class Cap:
    def __init__(self, stubs=None):
        st={0x53820074:None,0x536db2f0:None,0x536db5a8:None}
        st.update(stubs or {})
        self.e=e=E2(st)
        e.w8(0x55018AE0,0)   # SystemConfig ProjectType: 0 = KB609 (GR IIIx), set at boot by 0x536b4160
        it=e.alloc(0x210); e.call(0x536ddc7c,it); e.call(0x536da1fc,it,0); e.call(0x536da62c,it,0)
        self.it=it
        self.tuners=[e.r32(it+0x154+4*k) for k in range(15)]
        self.inp=e.alloc(0x10000); self.C=e.alloc(0x80000)
        self.snap=None
    def run(self,tone=0x0b,sv=5.0,bv=5.0,cset=None,iset=None):
        e=self.e; C=self.C; inp=self.inp
        e.w(inp+0x8000,b"\0"*0x1000); e.w32(inp+0x82d0,C)
        e.w(C+0x700,[4]*0x100); e.w8(C+0x77c,tone)
        for k in (0x785,0x786,0x787,0x788,0x78a,0x793-0,0x795,0x796,0x797,0x798,0x7be,0x7c0,0x7c1,0x7c3): pass
        e.w(C+0x785,[0]*4); e.w8(C+0x78a,0); e.w8(C+0x795,0); e.w8(C+0x796,0); e.w8(C+0x797,0); e.w8(C+0x7be,0)
        e.wf(C+0xb68,sv); e.wf(C+0xb60,bv)
        if cset:
            for off,val in cset.items():
                if isinstance(val,float): e.wf(C+off,val)
                else: e.w8(C+off,val)
        if iset:
            for off,val in iset.items(): e.w8(inp+off,val)
        e.call(0x536dd51c,self.it,inp,0,0)
        return inp+0x120
