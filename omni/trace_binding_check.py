"""Independent replay of synthetic ground truth and the time-only control."""
from itertools import permutations


CASES=('clean_first','cross_thread','wrong_request','missing','duplicate','exception',
       'stale_reuse','wrong_pid','cpu_reversal','clean_reuse')
PHASES=('stage_start','call_start','call_end','stage_end')
TRUTH=('outer_start','body_start','body_end','outer_end')


def check(value):
    if not value:
        raise ValueError('invalid trace binding evidence')


def identity(e):
    return e['pid'],e['tid']


def stamp(e):
    check(all(type(e[k]) is int and e[k]>0 for k in ('wall','pid','tid')))
    check(type(e['cpu']) is int and e['cpu']>=0)


def control(record):
    # Count complete containment bijections without using identities or record order.
    stages=record['intervals']['stages']
    calls=record['intervals']['calls']
    for collection in (stages,calls):
        check(len(collection)==4)
        for a,b in collection:
            check(type(a) is type(b) is int and 0<a<b)
    count=sum(all(s<=a<b<=t for (s,t),(a,b) in zip(stages,order))
              for order in permutations(calls))
    check(type(record['interval_matches']) is int and count==record['interval_matches']==24)
    return count


def reference(record,case):
    rows=record['truth']
    expected=[f'{case}-{i}' for i in range(4)]
    check(len(rows)==4 and sorted(r['rid'] for r in rows)==expected)
    by_id={r['rid']:r for r in rows}
    ordered=[by_id[k] for k in expected]
    for i,r in enumerate(ordered):
        a,b,c,d=[r[k] for k in TRUTH]
        for snapshot in (a,b,c,d):
            stamp(snapshot)
        check(a['wall']<=b['wall']<c['wall']<=d['wall'])
        check(identity(a)==identity(d) and identity(b)==identity(c))
        check(a['pid']==b['pid'])
        check((identity(a)!=identity(b))==(i==0 and case=='cross_thread'))
        check(a['cpu']<=d['cpu'] and b['cpu']<=c['cpu'])
        check(type(r['ok']) is bool and r['ok']==(i!=0 or case!='exception'))
    starts=[r['body_start']['wall'] for r in ordered]
    ends=[r['body_end']['wall'] for r in reversed(ordered)]
    check(all(x<y for x,y in zip(starts+ends,(starts+ends)[1:])))
    check(len({identity(r['outer_start']) for r in ordered})==4)
    check(len({r['outer_start']['pid'] for r in ordered})==1)
    return ordered


def validate_events(record,case,rows,prior):
    """Match slots to the driver's request order, undoing only the specified fault."""
    events=record['events']
    check(len(events)==16+(case=='duplicate')-(case=='missing'))
    index={}
    for position,e in enumerate(events):
        stamp(e)
        check(e['phase'] in PHASES and type(e['ok']) is bool)
        key=e['rid'],e['phase']
        if key in index:
            check(case=='duplicate' and key==(rows[0]['rid'],'call_start'))
            check(index[key]==position-1 and e==events[position-1])
        else:
            index[key]=position
    check(len(index)==16-(case=='missing'))
    valid=record['emitted']==4-(case=='exception')
    for i,r in enumerate(rows):
        a,b,c,d=[r[k] for k in TRUTH]
        stage=record['intervals']['stages'][i]
        call=record['intervals']['calls'][i]
        check(a['wall']<=stage[0]<=call[0]<=b['wall']<c['wall']<=call[1]<=stage[1]<=d['wall'])
        call_id=r['rid']
        if case=='wrong_request' and i<2:
            call_id=rows[1-i]['rid']
        if case=='stale_reuse' and i==0:
            call_id=prior[identity(a)]['rid']
        # The keys are synthetic input labels supplied by the driver, never inferred
        # by zipping the chronological lists of stage starts and call completions.
        last=-1
        points=[a]
        for phase,wall in zip(PHASES,(stage[0],call[0],call[1],stage[1])):
            inner=phase.startswith('call_')
            key=(call_id if inner else r['rid'],phase)
            if phase=='call_end':
                points.extend([b,c])
                if case=='missing' and i==0:
                    check(key not in index)
                    continue
            position=index[key]
            e=events[position]
            owner=b if inner else a
            pid=owner['pid']+int(inner and i==0 and case=='wrong_pid')
            if i==0 and case=='wrong_pid' and inner:
                check(e['pid']==pid)
            if case=='exception' and i==0 and phase.endswith('_end'):
                check(not e['ok'])
            if case in ('wrong_request','stale_reuse') and inner:
                check(e['wall']==wall)
            valid &= (position>last and e['wall']==wall and e['pid']==pid
                      and e['tid']==owner['tid'] and e['ok']==(phase.endswith('_start') or r['ok']))
            last=position
            if case=='cpu_reversal' and i==0 and phase=='call_end':
                check(e['cpu']==events[index[call_id,'call_start']]['cpu']-1)
                continue
            points.append(e)
        points.append(d)
        # CPU clocks may tie and are incomparable across workers. Wall and CPU
        # stamps are separate reads, so don't compare subinterval lengths.
        clocks={}
        for point in points:
            worker=identity(point)
            valid &= point['cpu']>=clocks.get(worker,0)
            clocks[worker]=point['cpu']
    return valid


def replay(doc):
    records=doc['records']
    check(set(records)==set(CASES))
    prior={}
    failures=[]
    matches=[]
    rejected=0
    for case in CASES:
        record=records[case]
        matches.append(control(record))
        rows=reference(record,case)
        workers={identity(r['outer_start']) for r in rows}
        if prior:
            check(set(prior)==workers)
            for r in rows:
                now=r['outer_start']
                old=prior[identity(now)]['outer_end']
                check(now['wall']>old['wall'] and now['cpu']>=old['cpu'])
        normal=case in ('clean_first','clean_reuse')
        accepted=record['accepted']
        check(type(accepted) is bool and type(record['clean']) is bool)
        check(type(record['emitted']) is int)
        valid=validate_events(record,case,rows,prior)
        if not normal and not accepted:
            rejected+=1
        if not valid or accepted!=normal or not record['clean']:
            failures.append(case)
        prior={identity(r['outer_start']):r for r in rows}
    verdict='refuted' if failures else 'supported'
    check(doc['verdict']==verdict)
    return dict(verdict=verdict,normal_calls=8,negatives=8,rejected=rejected,failures=failures,
                interval_matches=matches,observed_calls=40,worker_pool_size=4,
                cases=[dict(case=k,accepted=records[k]['accepted'],reset=records[k]['clean'],
                            marks=len(records[k]['events']),wrapper_logs=records[k]['emitted']) for k in CASES])


def verify(doc):
    try:
        return replay(doc)
    except (IndexError,KeyError,TypeError,AttributeError) as exc:
        raise ValueError('missing trace binding evidence') from exc
