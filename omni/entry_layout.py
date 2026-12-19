"""Validate both loop addresses and the code actually executed by the paired test."""
import re


def verify(dump, live):
    lines = {int(pc,16): body for pc,body in
             re.findall(r'^[ \t]*([0-9a-f]+):[ \t]+([^\n]+)',dump,re.M)}
    main = ['ldrbw4,[x0]','ldrbw5,[x0,#1]','ldrbw6,[x0,#2]','ldrbw7,[x0,#3]']
    main += [f'ldrs{i},[x3,x{i+4},lsl#2]' for i in range(4)]
    main += ['stps0,s1,[x1]','stps2,s3,[x1,#8]','addx0,x0,#4','addx1,x1,#16',
             'subx2,x2,#4','cmpx2,#4']
    origins = []
    for label,offset in [('off32',96), ('aligned',64)]:
        symbols = re.findall(r'^([0-9a-f]+) <_?lut_'+label+r'>:',dump,re.M)
        if len(symbols)!=1:
            raise ValueError('ambiguous symbol')
        pc = int(symbols[0],16)
        origins.append(pc)
        if pc%256 or live[label]['entry_mod256'] or live[label]['loop_mod64']!=offset%64:
            raise ValueError('incorrect entry or loop alignment')
        ops = []
        for i in range(offset//4+16):
            text = lines.get(pc+4*i,'').split('<')[0]
            op = ''.join(text.split()).replace('b.cs','b.hs')
            op = re.sub(r'#0x([0-9a-f]+)',lambda m: '#'+str(int(m[1],16)),op)
            branch = re.fullmatch(r'(b(?:\.hs|\.eq)?|cbnzx2,)(?:0x)?([0-9a-f]+)',op)
            if branch:
                op = branch[1]+'@'+str(int(branch[2],16)-pc)
            ops.append(op)
        prefix = ['tstx2,#3','b.eq@28','ldrbw4,[x0],#1','ldrs0,[x3,x4,lsl#2]',
                  'strs0,[x1],#4','subx2,x2,#1','b@0',f'cbnzx2,@{offset}','ret']
        expected = prefix + ['nop']*(offset//4-len(prefix))+main+[f'b.hs@{offset}','ret']
        if ops!=expected:
            raise ValueError('unverified control flow, padding or body')
    if origins[1]-origins[0]!=256 or live['spacing']!=256 or not live['same_page']:
        raise ValueError('unexpected surrounding layout')
    for field in ['prefix_sha256','loop_sha256']:
        value = live['off32'][field]
        if value!=live['aligned'][field] or not re.fullmatch('[0-9a-f]{64}',value):
            raise ValueError('loaded code differs')
