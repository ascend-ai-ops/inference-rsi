"""Short scalar LUT inputs only. No remainder path. Both kernels store one FP32 at a time."""
import argparse
import ctypes as C
from pathlib import Path
import platform
import random
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter_ns

if __package__:
    from . import local_search as base
    from .short_layout import verify
else:
    import local_search as base
    from short_layout import verify

LENGTHS=(12,48,192,768,3072)
DRIVER="""#include <stddef.h>
#include <stdint.h>
typedef void (*kernel)(const uint8_t*,float*,size_t,const float*);
void repeat_lut(kernel f,const uint8_t *x,float *y,size_t n,const float *lut,size_t count) {
    while (count--) f(x,y,n,lut);
}
"""


def source():
    lines=['.text','.p2align 9']
    for k in (4,3):
        symbol=('_' if sys.platform=='darwin' else '')+f'short{k}'
        lines+=['.p2align 8','.globl '+symbol,symbol+':',f'cmp x2,#{k}','b.hs 1f','ret','.p2align 6','1:']
        lines+=[f'ldrb w{i+4},[x0,#{i}]' for i in range(k)]
        lines+=[f'ldr s{i},[x3,x{i+4},lsl #2]' for i in range(k)]
        lines+=[f'str s{i},[x1,#{i*4}]' for i in range(k)]
        lines+=[f'add x0,x0,#{k}',f'add x1,x1,#{4*k}',f'sub x2,x2,#{k}',f'cmp x2,#{k}','b.hs 1b','ret']
    if sys.platform.startswith('linux'):
        lines.append('.section .note.GNU-stack,"",%progbits')
    return '\n'.join(lines)+'\n'


def compile_pair(out):
    if platform.machine().lower() not in ('arm64','aarch64'):
        raise RuntimeError('AArch64 required')
    cc=shutil.which('cc') or shutil.which('clang')
    tool=shutil.which('objdump') or shutil.which('llvm-objdump')
    if not cc or not tool:
        raise RuntimeError('AArch64 compiler and disassembler required')
    (out/'short.s').write_text(source())
    (out/'driver.c').write_text(DRIVER)
    command=[cc,*base.FLAGS,'driver.c','short.s','-o','lut.so']
    with tempfile.TemporaryDirectory() as tmp:
        for name in ('short.s','driver.c'):
            shutil.copyfile(out/name,Path(tmp)/name)
        subprocess.run(command,cwd=tmp,check=True,timeout=30,capture_output=True)
        dump=subprocess.check_output([tool,'-d','--no-show-raw-insn','lut.so'],cwd=tmp,text=True,timeout=20)
        (out/'lookup.s').write_text(dump)
        path=Path(tmp)/'lut.so'
        lib=C.CDLL(str(path))
        ops={'baseline':lib.short4,'short3':lib.short3}
        signature=[C.c_void_p,C.c_void_p,C.c_size_t,C.c_void_p]
        for fn in ops.values():
            fn.restype=None
            fn.argtypes=signature
        repeat=lib.repeat_lut
        repeat.restype=None
        repeat.argtypes=[C.c_void_p,*signature,C.c_size_t]
        live={str(k):(C.cast(getattr(lib,f'short{k}'),C.c_void_p).value+64)%64 for k in (3,4)}
        verify(dump,live)
        return ops,repeat,dict(live=live,command=command,binary_sha256=base.sha(path.read_bytes()),
                               disassembly_sha256=base.sha(dump.encode()))


def measure(data,ops,repeat,lut):
    n=len(data)
    if n not in LENGTHS or n%12:
        raise ValueError('only the reviewed multiples of twelve are supported')
    args,y,tile=base.buffers(data,lut,ops)
    count=(2_000_000+n-1)//n
    expected=b'\xa5'*4+base.reference(data,lut)+b'\xa5'*4
    calls={'A':ops['baseline'],'B':ops['short3']}
    def timed(name):
        fn=calls[name]
        C.memset(y,0xa5,C.sizeof(y))
        start=perf_counter_ns()
        repeat(fn,*args,count)
        elapsed=perf_counter_ns()-start
        if bytes(y)!=expected:
            raise ValueError('repeat output or guard mismatch')
        return elapsed/count
    timed('A')
    timed('B')
    pairs=[]
    for order in ['AB','BA']*5:
        times={label.lower():timed(label) for label in order}
        pairs.append(dict(order=order,**times))
    return dict(tiles=[tile],repeats=count,pairs={'short3':pairs})


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    ops,repeat,compiler=compile_pair(out)
    lut=base.lookup_table()
    blocks=[]
    for seed in range(34051,34056):
        rng=random.Random(seed)
        raw={str(n):measure(rng.randbytes(n),ops,repeat,lut) for n in LENGTHS}
        blocks.append(dict(seed=seed,raw=raw))
    base.write_json(out/'pairs.json',dict(arch=platform.machine().lower(),os=platform.system(),
        compiler=compiler,threads=1,affinity='default',baseline='short4',candidate='short3',blocks=blocks))
    base.write_json(out/'result.json',dict(
        decision='短输入固定单值写回，三路相对四路，按原始计时复算。',
        limits='本机 ARM64，单线程未绑核，按标量查表次数计长度。两组均逐值 STR、主循环入口按 64 字节对齐，长度均为 12 的倍数。预热后通过同一个 C 驱动重复调用，计入函数调用开销。之前的 RGB 长度同样整除 12，不能将差异归因为消除尾部。不能外推至鲲鹏或 TTFT。',
        next='保留原版。单独复核真实混跑的短文本线程交接。'))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
