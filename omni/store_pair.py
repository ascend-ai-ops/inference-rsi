"""Fixed four-way FP32 LUT in AArch64 assembly. Only the store block varies."""
import argparse
import ctypes as C
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

if __package__:
    from . import local_search as base
else:
    import local_search as base


def source():
    prefix = '_' if sys.platform == 'darwin' else ''
    code = '.text\n'
    for variant, stores in [
            ('str', 'str s0,[x1]\nstr s1,[x1,#4]\nstr s2,[x1,#8]\nstr s3,[x1,#12]'),
            ('stp', 'stp s0,s1,[x1]\nstp s2,s3,[x1,#8]')]:
        name = prefix+'lut_'+variant
        code += f"""
.p2align 6
.globl {name}
{name}:
cmp x2,#4
b.hs 2f
1:
cbz x2,3f
ldrb w4,[x0],#1
ldr s0,[x3,x4,lsl #2]
str s0,[x1],#4
subs x2,x2,#1
b.ne 1b
3:
ret
.p2align 6
2:
ldrb w4,[x0]
ldrb w5,[x0,#1]
ldrb w6,[x0,#2]
ldrb w7,[x0,#3]
ldr s0,[x3,x4,lsl #2]
ldr s1,[x3,x5,lsl #2]
ldr s2,[x3,x6,lsl #2]
ldr s3,[x3,x7,lsl #2]
{stores}
add x0,x0,#4
add x1,x1,#16
sub x2,x2,#4
cmp x2,#4
b.hs 2b
b 1b
"""
    if sys.platform.startswith('linux'):
        code += '.section .note.GNU-stack,"",%progbits\n'
    return code


if __package__:
    from .store_check import verify
else:
    from store_check import verify


def compile_pair(out):
    if platform.machine().lower() not in ('arm64','aarch64'):
        raise RuntimeError('AArch64 required')
    cc = shutil.which('cc') or shutil.which('clang')
    tool = shutil.which('objdump') or shutil.which('llvm-objdump')
    if not cc or not tool:
        raise RuntimeError('assembler and disassembler required')
    (out/'stores.s').write_text(source())
    args = [cc, base.FLAGS[-1], 'stores.s', '-o', 'stores.so']
    with tempfile.TemporaryDirectory() as temp:
        shutil.copyfile(out/'stores.s',Path(temp)/'stores.s')
        subprocess.run(args,cwd=temp,check=True,timeout=30,capture_output=True)
        dump = subprocess.check_output([tool,'-d','--no-show-raw-insn','stores.so'],
                                       cwd=temp,timeout=20,text=True)
        (out/'lookup.s').write_text(dump)
        verify(dump)
        binary = Path(temp)/'stores.so'
        identity = base.sha(binary.read_bytes())
        lib = C.CDLL(str(binary))
        ops = {'baseline':lib.lut_str,'stp4':lib.lut_stp}
        for fn in ops.values():
            fn.restype = None
            fn.argtypes = [C.c_void_p,C.c_void_p,C.c_size_t,C.c_void_p]
        if C.cast(lib.lut_str,C.c_void_p).value == C.cast(lib.lut_stp,C.c_void_p).value:
            raise ValueError('same function')
        return ops, dict(command=args,binary_sha256=identity,disassembly_sha256=base.sha(dump.encode()))


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    ops,compiler = compile_pair(out)
    lut = base.lookup_table()
    tails = [base.buffers(bytes(i%256 for i in range(n)),lut,ops)[2]
             for n in [*range(13),255,256,257,258,259]]
    dims = {**base.LOADS,'672':[(672,672)],'wide':[(1600,400)]}
    blocks = []
    with patch.object(base,'LOADS',dims):
        for seed in range(44021,44026):
            _,raw = base.measure(ops,['stp4'],lut,seed)
            blocks.append(dict(seed=seed,raw=raw))
    base.write_json(out/'pairs.json',dict(arch=platform.machine().lower(),os=platform.system(),
        compiler=compiler,threads=1,affinity='default',baseline='str4',candidate='stp4',
        tails=tails,blocks=blocks))
    base.write_json(out/'result.json',dict(
        decision='四路 STR 与 STP 配对完成，结论以独立复算为准。',
        limits='普通 ARM64，手写四路汇编，A 为四条 STR，B 为两条 STP。共用查表顺序、寄存器和输出缓冲，均写 16 字节。单线程未绑核，预热后计时含调用开销，七图块按组计时。仅限合成 RGB，不能推断三路收益成因、鲲鹏或 TTFT。',
        next='保留原版。优先回到四图混跑实测记录，核对短文本等待空闲与线程交接的时间。'))


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
