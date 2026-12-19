"""Independently replay worker clocks and check decisions in integer nanoseconds."""
from collections import defaultdict
import json
from .handoff_check import check
from .image_call_check import replay


def extract(raw,stages):
    validated=replay(raw,stages)
    selected={}
    for w in map(json.loads,raw.splitlines()):
        if w['tag'] in ('N','A','E') and w['n']>=0:
            for i,r in enumerate(w['rows'][2:]):
                selected[r['rid']]=(w['tag'],w['n'],i)
    check(len(selected)==96)
    workers=defaultdict(list)
    for line in stages.splitlines():
        fields=line.split()
        rid,stage,event=fields[4:]
        if rid in selected and stage=='preprocessing' and event in ('preprocess_start','preprocess_end'):
            stamp,cpu,pid,tid=map(int,fields[:4])
            check(pid>0 and tid>0 and stamp>=0 and cpu>=0)
            workers[pid,tid].append((stamp,cpu,selected[rid],event))
    samples={}
    for records in workers.values():
        seq=sorted(records)
        check(len(seq)%2==0)
        for prev,nxt in zip(seq,seq[1:]):
            check(prev[0]<nxt[0] and prev[1]<=nxt[1])
        for a,b in zip(seq[::2],seq[1::2]):
            key=a[2]
            check(a[3]=='preprocess_start' and b[3]=='preprocess_end' and key==b[2] and key not in samples)
            wall=b[0]-a[0]
            cpu=b[1]-a[1]
            check(cpu>0 and wall>=cpu)
            samples[key]=[wall,cpu,wall-cpu]
    check(len(samples)==96)
    grouped={k:[[samples[k,n,i] for i in range(4)] for n in range(8)] for k in 'NAE'}
    rows={}
    for k,waves in grouped.items():
        rows[k]=[]
        for n,group in enumerate(waves):
            wall=validated[k][n]['p']
            cpu=sum(x[1] for x in group)
            check(sum(x[0] for x in group)==wall)
            rows[k].append([wall,cpu,wall-cpu])
    return grouped,rows


def verify(raw,stages,doc):
    try:
        grouped,rows=extract(raw,stages)
    except (ValueError,KeyError,IndexError,TypeError):
        check(doc['verdict']=='undetermined')
        return None
    check(grouped==doc['samples'] and rows==doc['rounds'])
    totals={k:[sum(r[i] for wave in waves for r in wave) for i in range(3)] for k,waves in grouped.items()}
    check(totals==doc['totals'])
    changes={k:[[8*x-y for x,y in zip(r,totals['N'])] for r in records] for k,records in rows.items()}
    delta={k:[sum(col)//8 for col in zip(*records)] for k,records in changes.items()}
    check(delta==doc['delta'] and all(w==c+g for w,c,g in delta.values()))
    wall,cpu,_=delta['E']
    verdict='no_increase' if wall<=0 else 'refuted' if 2*cpu>=wall else 'supported'
    check(verdict==doc['verdict'])
    bad=[n for n,(w,c,g) in enumerate(changes['E'],1) if 0<w<=2*c]
    skipped=[n for n,(w,c,g) in enumerate(changes['E'],1) if w<=0]
    return dict(verdict=verdict,totals_ns=totals,change_ns=delta,by_round_ns=rows,
                counterexamples=bad,no_increase=skipped)
