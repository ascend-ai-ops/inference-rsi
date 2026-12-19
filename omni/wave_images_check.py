"""Independently check all image slots and bound valid earliest-completion choices."""
from collections import defaultdict
import json
from math import prod

from .handoff_check import check, recompute


def extract(raw,stages):
    stamps=defaultdict(lambda:defaultdict(list))
    for line in stages.splitlines():
        parts=line.split()
        if len(parts)==7 and parts[5]=='preprocessing':
            stamps[parts[4]][parts[6]].append(tuple(int(parts[j]) for j in (0,2,3)))
    waves=[w for w in map(json.loads,raw.splitlines()) if w['n']>=0 and w['tag'] in ('N','A','E')]
    check(len({r['rid'] for w in waves for r in w['rows']})==24*6)
    groups={}
    for tag in 'NAE':
        records=sorted((w for w in waves if w['tag']==tag),key=lambda w:w['n'])
        recompute(records,stamps)
        rows=[]
        for w in records:
            slots=[stamps[r['rid']] for r in w['rows'][2:]]
            times=[(s['preprocess_start'][0][0],s['preprocess_end'][0][0]) for s in slots]
            latest_start=max(a for a,_ in times)
            check(all(b>latest_start for _,b in times))
            durations=[b-a for a,b in times]
            first=[i for i,(_,end) in enumerate(times) if all(t>=end for _,t in times)]
            kept=[sum(d for i,d in enumerate(durations) if i!=j) for j in first]
            rows.append(dict(durations_ns=durations,earliest=first,kept_ns=kept))
        # Each round's exclusion is independent. The group extrema equal the sums
        # of the per-round extrema, even for unequal durations among tied images.
        groups[tag]=dict(rounds=rows,choices=prod(len(r['earliest']) for r in rows),
                         four_ns=sum(d for r in rows for d in r['durations_ns']),
                         three_ns=[sum(fn(r['kept_ns']) for r in rows) for fn in (min,max)])
    return groups


def verify(raw,stages,doc):
    try:
        groups=extract(raw,stages)
    except (KeyError,TypeError,ValueError,IndexError):
        check(doc['verdict']=='undetermined')
        return None
    check(groups==doc['groups'])
    n=groups['N']
    summaries={}
    for tag,g in groups.items():
        four=[sum(r['durations_ns']) for r in g['rounds']]
        three=[r['kept_ns'] for r in g['rounds']]
        def exceptions(denom,values):
            return [i for i,v in enumerate(values,1) if 8*v<=denom]
        summaries[tag]=dict(n=len(four),ties=sum(len(vals)>1 for vals in three),choices=g['choices'],
                            mean4_ms=g['four_ns']/32e6,mean3_range_ms=[s/24e6 for s in g['three_ns']],
                            four_by_round_ns=four,three_by_round_ns=three)
        if tag!='N':
            summaries[tag]['nonpositive_vs_N_rounds']=dict(
                four=exceptions(n['four_ns'],four),three=exceptions(n['three_ns'][1],map(min,three)))
    e=summaries['E']
    all_grow=sum(e['four_by_round_ns'])>n['four_ns']
    rest_grow=sum(map(min,e['three_by_round_ns']))>sum(map(max,summaries['N']['three_by_round_ns']))
    verdict='supported' if all_grow and rest_grow else 'refuted'
    check(verdict==doc['verdict'])
    return dict(verdict=verdict,groups=summaries)
