"""Independently bound residuals by assigning each event to an unused worker."""
from collections import defaultdict
import json

from .thread_clock_check import extract
from .handoff_check import check


def match(slots,events):
    # Work in non-CPU time directly. The entire gap G can be split between
    # inside (capacity C) and outside (capacity P-C), conserving G.
    paths={0:[[0,0]]}
    for event in events:
        a,b=event['start'],event['end']
        check(b>a)
        nxt=defaultdict(list)
        for j,(start,end,gap) in enumerate(slots):
            if not start<=a<b<=end:
                continue
            outside=(a-start)+(end-b)
            lo=gap-min(gap,outside)
            hi=min(gap,b-a)
            check(0<=lo<=hi)
            for mask,values in paths.items():
                if mask & (1<<j):
                    continue
                nxt[mask|(1<<j)].extend([x+lo,y+hi] for x,y in values)
        paths=nxt
    check(len(slots)==len(events)==4 and paths.get(15))
    return sorted(paths[15])


def replay_bounds(raw,stages):
    samples,rows=extract(raw,stages)
    ends={}
    for line in stages.splitlines():
        p=line.split()
        if p[5:]==['preprocessing','preprocess_end']:
            ends[p[4]]=int(p[0])
    groups={k:[None]*8 for k in 'NAE'}
    for w in map(json.loads,raw.splitlines()):
        tag,n=w['tag'],w['n']
        if tag not in groups or n<0:
            continue
        slots=[]
        for r,(wall,cpu,gap) in zip(w['rows'][2:],samples[tag][n]):
            end=ends[r['rid']]
            slots.append((end-wall,end,gap))
        groups[tag][n]=match(slots,w['events'])
    return groups,rows


def verify(raw,stages,doc):
    try:
        groups,rows=replay_bounds(raw,stages)
    except (ValueError,KeyError,IndexError,TypeError):
        check(doc['verdict']=='undetermined')
        return None
    check(doc['options']==groups)
    stats={}
    for k,waves in groups.items():
        stats[k]=[[len(w),min(x for x,y in w),max(y for x,y in w)] for w in waves]
    sums={k:[sum(x[i] for x in records) for i in (1,2)] for k,records in stats.items()}
    check(sums==doc['totals'])
    delta={}
    for k in 'AE':
        # Each comparison uses the original eight-wave baseline, not a pairing.
        delta[k]=[sum(8*x[i]-sums['N'][2-i] for x in stats[k])//8 for i in (1,2)]
    check(delta==doc['delta'])
    e,n=rows['E'],rows['N']
    wall,cpu,gap=[sum(r[i] for r in n) for i in range(3)]
    previous=[j for j,(w,t,g) in enumerate(e,1) if 8*w>wall and 2*(8*t-cpu)>=8*w-wall]
    change=sum(r[2] for r in e)-gap
    check(previous==doc['stage_exceptions'] and change==doc['stage_gap_change'])
    allowed=[j for j,r in enumerate(stats['E'],1) if 8*r[1]<=sums['N'][1]]
    verdict='supported' if sums['E'][0]>sums['N'][1] else 'refuted'
    check(verdict==doc['verdict'])
    return dict(verdict=verdict,by_round=stats,group_bounds_ns=sums,delta_bounds_ns=delta,
                nonpositive_possible_rounds=allowed,prior_stage_exceptions=previous,
                stage_gap_change_ns=change,conditional_only=True)
