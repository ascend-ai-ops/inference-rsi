"""Shift the start of a 64-byte four-way STP loop while keeping the code identical."""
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
    from .entry_layout import verify
else:
    import local_search as base
    from entry_layout import verify


def source():
    # Use the same scalar remainder before each loop. No timed path executes NOPs.
    text = '.text\n.p2align 9\n'
    for label,pad in [('off32',8),('aligned',0)]:
        name = ('_' if sys.platform=='darwin' else '')+'lut_'+label
        text += f"""
.p2align 8
.globl {name}
{name}:
1:
tst x2,#3
b.eq 2f
ldrb w4,[x0],#1
ldr s0,[x3,x4,lsl #2]
str s0,[x1],#4
sub x2,x2,#1
b 1b
2:
cbnz x2,3f
ret
.p2align 6
.rept {pad}
nop
.endr
3:
ldrb w4,[x0]
ldrb w5,[x0,#1]
ldrb w6,[x0,#2]
ldrb w7,[x0,#3]
ldr s0,[x3,x4,lsl #2]
ldr s1,[x3,x5,lsl #2]
ldr s2,[x3,x6,lsl #2]
ldr s3,[x3,x7,lsl #2]
stp s0,s1,[x1]
stp s2,s3,[x1,#8]
add x0,x0,#4
add x1,x1,#16
sub x2,x2,#4
cmp x2,#4
b.hs 3b
ret
"""
    if sys.platform.startswith('linux'):
        text += '.section .note.GNU-stack,"",%progbits\n'
    return text


def compile_pair(out):
    if platform.machine().lower() not in ('arm64','aarch64'):
        raise RuntimeError('AArch64 required')
    cc = shutil.which('cc') or shutil.which('clang')
    tool = shutil.which('objdump') or shutil.which('llvm-objdump')
    if not cc or not tool:
        raise RuntimeError('assembler and disassembler required')
    (out/'entry.s').write_text(source())
    args = [cc,base.FLAGS[-1],'entry.s','-o','entry.so']
    with tempfile.TemporaryDirectory() as temp:
        shutil.copyfile(out/'entry.s',Path(temp)/'entry.s')
        subprocess.run(args,cwd=temp,check=True,timeout=30,capture_output=True)
        dump = subprocess.check_output([tool,'-d','--no-show-raw-insn','entry.so'],
                                       cwd=temp,timeout=20,text=True)
        (out/'lookup.s').write_text(dump)
        binary = Path(temp)/'entry.so'
        lib = C.CDLL(str(binary))
        ops = {'baseline':lib.lut_off32,'aligned':lib.lut_aligned}
        live,addrs = {},[]
        for label,fn,offset in [('off32',ops['baseline'],96),('aligned',ops['aligned'],64)]:
            fn.restype = None
            fn.argtypes = [C.c_void_p,C.c_void_p,C.c_size_t,C.c_void_p]
            addr = C.cast(fn,C.c_void_p).value
            addrs.append(addr)
            # Only the immediate in the one-time CBNZ at byte 28 can differ.
            live[label] = dict(entry_mod256=addr%256,loop_mod64=(addr+offset)%64,
                prefix_sha256=base.sha(C.string_at(addr,28)+C.string_at(addr+32,4)),
                loop_sha256=base.sha(C.string_at(addr+offset,64)))
        live.update(spacing=addrs[1]-addrs[0],same_page=addrs[0]//4096==(addrs[1]+127)//4096)
        verify(dump,live)
        return ops,dict(command=args,binary_sha256=base.sha(binary.read_bytes()),
                        disassembly_sha256=base.sha(dump.encode()),live=live)


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    ops,compiler = compile_pair(out)
    lut = base.lookup_table()
    tails = [base.buffers(bytes(i%256 for i in range(n)),lut,ops)[2]
             for n in [*range(13),255,256,257,258,259]]
    dims = {**base.LOADS,'672':[(672,672)],'wide':[(1600,400)]}
    blocks = []
    with patch.object(base,'LOADS',dims):
        for seed in range(64021,64026):
            _,raw = base.measure(ops,['aligned'],lut,seed)
            blocks.append(dict(seed=seed,raw=raw))
    base.write_json(out/'pairs.json',dict(arch=platform.machine().lower(),os=platform.system(),
        compiler=compiler,threads=1,affinity='default',baseline='off32',candidate='aligned',
        tails=tails,blocks=blocks))
    base.write_json(out/'result.json',dict(
        decision='已测量四路 STP 查表循环入口对齐，以逐对复算为准。',
        limits='普通 ARM64 合成 RGB 单线程，未绑核。循环入口地址模 64，A 为 32，B 为 0。两组运行时循环机器码相同，入口分支跨过填充，使用同一数据地址。预热后计时含调用开销，七图块按组计时。只测代码入口布局，不能推断数据对齐、鲲鹏或 TTFT。',
        next='保持服务原版。另行审核混跑中短文本实际复用图片线程的时间分解。'))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--out',type=Path,required=True)
    run(cli.parse_args().out)
