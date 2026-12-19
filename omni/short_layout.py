"""Reject altered loads, paired stores, fall-through padding or a hidden tail."""
import re


def verify(dump, live):
    pcs={int(pc,16):txt for pc,txt in re.findall(r'^[ \t]*([0-9a-f]+):[ \t]+([^\n]+)',dump,re.M)}
    for k in (4,3):
        match=re.findall(r'^([0-9a-f]+) <_?short'+str(k)+r'>:',dump,re.M)
        if len(match)!=1 or int(match[0],16)%256 or live[str(k)]!=0:
            raise ValueError('unaligned four- or three-way kernel')
        origin=int(match[0],16)
        ops=[]
        for i in range(16+3*k+6):
            text=pcs.get(origin+4*i,'').split('<')[0]
            op=''.join(text.split()).replace('b.cs','b.hs')
            op=re.sub(r'#0x([0-9a-f]+)',lambda m:'#'+str(int(m[1],16)),op)
            branch=re.fullmatch(r'b.hs(?:0x)?([0-9a-f]+)',op)
            ops.append('branch@'+str(int(branch[1],16)-origin) if branch else op)
        expected=[f'cmpx2,#{k}','branch@64','ret']+['nop']*13
        expected+=['ldrbw4,[x0]']+[f'ldrbw{i+4},[x0,#{i}]' for i in range(1,k)]
        expected+=[f'ldrs{i},[x3,x{i+4},lsl#2]' for i in range(k)]
        expected+=['strs0,[x1]']+[f'strs{i},[x1,#{4*i}]' for i in range(1,k)]
        expected+=[f'addx0,x0,#{k}',f'addx1,x1,#{4*k}',f'subx2,x2,#{k}',
                   f'cmpx2,#{k}','branch@64','ret']
        if ops!=expected:
            raise ValueError('unexpected loop, store or tail instructions')
