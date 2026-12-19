"""Post-run oracle for the independent-entry experiment. No candidate imports."""
from collections import defaultdict
from itertools import permutations


ORDERS=tuple(permutations(range(4)))
FAULTS=('stale_request','stale_entry','stage_late','call_early','wrong_round')
CASES=('clean_first',)+tuple(f'swap-{n}' for n in range(1,24))+FAULTS+('clean_reuse',)
PHASES=('stage_start','call_start','call_end','stage_end')
TRUTH=('outer_start','body_start','body_end','outer_end')


def require(condition):
    if not condition:
        raise ValueError('invalid independent-entry evidence')


def worker(row):
    for key in ('pid','tid','wall'):
        require(type(row[key]) is int and row[key]>0)
    return row['pid'],row['tid']


def group(records,owners):
    result=defaultdict(list)
    for row in records:
        result[worker(row)].append(row)
    require(set(result)==set(owners))
    return result


def verify_wave(record,n,prior):
    case=CASES[n]
    ids=[f'r{n}-{i}' for i in range(4)]
    require(record['case']==case and type(record['n']) is int and record['n']==n)
    require(record['requests']==ids)
    require(all(type(record[k]) is bool for k in ('anchored','baseline','clean')))
    # Use input-side execution identities, never the four labels being tested,
    # to associate physical threads with the driver's independently timed bodies.
    truth=record['truth']
    require(len(truth)==4 and sorted(r['rid'] for r in truth)==ids)
    owners={worker(r['outer_start']):r for r in truth}
    require(len(owners)==4 and len({pid for pid,tid in owners})==1)
    if prior:
        require(set(prior)==set(owners))
    marks=group(record['events'],owners)
    entries=group(record['entries'],owners)
    stages=[]
    calls=[]
    bodies=[]
    keys=[]
    correct=True
    next_prior={}
    for w,r in owners.items():
        rid=r['rid']
        i=ids.index(rid)
        fault=case if i==0 else None
        a,b,c,d=[r[k] for k in TRUTH]
        require(r['ok'] is True and all(worker(x)==w for x in (a,b,c,d)))
        if prior:
            last=prior[w]['outer_end']
            require(a['wall']>last['wall'] and a['cpu']>=last['cpu'])
        window=marks[w]
        require([e['phase'] for e in window]==list(PHASES))
        require(all(e['ok'] is True for e in window))
        s,x,y,t=window
        require(s['wall']<x['wall']<y['wall']<t['wall'])
        points=(a,s,x,b,c,y,t,d)
        require(all(type(e['cpu']) is int and e['cpu']>=0 for e in points))
        require(all(p['wall']<=q['wall'] and p['cpu']<=q['cpu']
                    for p,q in zip(points,points[1:])))
        require(b['wall']<c['wall'])
        expected=ids[ORDERS[n][i]] if n<len(ORDERS) else rid
        if fault=='stale_request':
            expected=prior[w]['rid']
        require(all(e['rid']==expected for e in window))
        keys.append(s['rid'])
        require(len(entries[w])==2)
        by_kind={e['kind']:e for e in entries[w]}
        stage,call=by_kind['stage'],by_kind['call']
        require(all(e['rid']==rid and type(e['n']) is int for e in entries[w]))
        require(stage['n']==n and call['n']==n-int(fault=='wrong_round'))
        inside_stage=s['wall']<=stage['wall']<=x['wall']
        inside_call=x['wall']<=call['wall']<=b['wall']
        if fault=='stage_late':
            require(stage['wall']==y['wall']+1)
        else:
            require(inside_stage)
        if fault=='stale_entry':
            require(call['wall']==prior[w]['call_wall'])
        elif fault=='call_early':
            require(call['wall']==x['wall']-1)
        else:
            require(inside_call)
        correct &= (s['rid']==rid and inside_stage and inside_call and call['n']==n)
        stages.append((s['wall'],t['wall']))
        calls.append((x['wall'],y['wall']))
        bodies.append((b['wall'],c['wall']))
        next_prior[w]=dict(outer_end=d,rid=rid,call_wall=call['wall'])
    # With four valid worker chains, the original four-mark check reduces
    # to label-set equality. Time-only matching discards the worker labels.
    baseline=sorted(keys)==ids
    require(record['baseline']==baseline)
    require(max(a for a,b in bodies)<min(b for a,b in bodies))
    count=sum(all(s<=a<b<=t for (s,t),(a,b) in zip(stages,order))
              for order in permutations(calls))
    require(type(record['matches']) is int and record['matches']==count==24)
    require(correct==(case in ('clean_first','clean_reuse')))
    return next_prior,count,baseline,correct


def replay(doc):
    records=doc['records']
    require(len(records)==len(CASES))
    prior={}
    matches=[]
    failures=[]
    baseline_misses=normal=rejected=swaps=0
    other={}
    for n,record in enumerate(records):
        prior,count,baseline,correct=verify_wave(record,n,prior)
        matches.append(count)
        accepted=record['anchored']
        if not record['clean'] or accepted!=correct:
            failures.append(CASES[n])
        if correct:
            normal+=accepted
        else:
            rejected+=not accepted
            if 1<=n<=23:
                baseline_misses+=baseline
                swaps+=not accepted
            else:
                other[CASES[n]]=dict(baseline_accepted=baseline,entry_accepted=accepted)
    independent=doc.get('source')=='request_arguments' and doc.get('correlation')=='context'
    verdict='refuted' if failures else 'supported' if independent and baseline_misses else 'unproven'
    require(doc['verdict']==verdict)
    return dict(verdict=verdict,normal=2,normal_accepted=normal,permutations=23,
                baseline_misses=baseline_misses,permutation_rejected=swaps,
                negatives=28,rejected=rejected,other_rejected=rejected-swaps,
                other_cases=other,failures=failures,interval_matches=matches,
                independent_source_declared=independent,normal_calls=8,observed_calls=120)


def verify(doc):
    try:
        return replay(doc)
    except (TypeError,KeyError,IndexError,AttributeError) as exc:
        raise ValueError('incomplete independent-entry evidence') from exc
