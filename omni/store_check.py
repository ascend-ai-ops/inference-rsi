"""Check actual linked LUT instructions before timing and again from the archive."""
import re


def instructions(dump, variant):
    match = re.findall(r'^([0-9a-f]+) <_?lut_'+variant+r'>:', dump, re.M)
    if len(match) != 1 or int(match[0],16) % 64:
        raise ValueError('missing, ambiguous or misaligned function')
    origin = int(match[0],16)
    lines = {int(pc,16): body for pc, body in
             re.findall(r'^[ \t]*([0-9a-f]+):[ \t]+([^\n]+)',dump,re.M)}
    ops = []
    for i in range(34 if variant == 'str' else 32):
        body = lines.get(origin+i*4,'').split('<')[0]
        op = ''.join(body.split()).replace('b.cs','b.hs')
        op = re.sub(r'#0x([0-9a-f]+)',lambda m: '#'+str(int(m[1],16)),op)
        branch = re.fullmatch(r'(b(?:\.hs|\.ne)?|cbzx2,)(?:0x)?([0-9a-f]+)',op)
        if branch:
            op = branch[1]+'@'+str(int(branch[2],16)-origin)
        ops.append(op)
    return ops


def verify(dump):
    # The cold tail precedes the hot loop. Both loop headers are 64-byte aligned.
    common = ['cmpx2,#4','b.hs@64','cbzx2,@32','ldrbw4,[x0],#1',
              'ldrs0,[x3,x4,lsl#2]','strs0,[x1],#4','subsx2,x2,#1',
              'b.ne@8','ret'] + ['nop']*7
    common += ['ldrbw4,[x0]','ldrbw5,[x0,#1]','ldrbw6,[x0,#2]','ldrbw7,[x0,#3]']
    common += [f'ldrs{i},[x3,x{i+4},lsl#2]' for i in range(4)]
    advance = ['addx0,x0,#4','addx1,x1,#16','subx2,x2,#4','cmpx2,#4','b.hs@64','b@8']
    stores = {'str':['strs0,[x1]','strs1,[x1,#4]','strs2,[x1,#8]','strs3,[x1,#12]'],
              'stp':['stps0,s1,[x1]','stps2,s3,[x1,#8]']}
    for variant,write in stores.items():
        if instructions(dump,variant) != common+write+advance:
            raise ValueError('unexpected linked code for '+variant)
