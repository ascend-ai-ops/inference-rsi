"""Read-only release review across matched service scenarios and node inventories."""
from . import contract, placement, stream_timing
from .service import validate_policy


SCENARIOS = ('new', 'replay', 'mixed', 'text')
IDENTITY = ('engine', 'model', 'baseline', 'candidate', 'environment',
            'platform', 'device', 'cores', 'devices')
INVALID = (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError)


def evaluate_suite(docs, policy, required_scenarios):
    """Recompute each comparison, then require one common deployment target.

    Workload and concurrency can vary by scenario. Every observed candidate
    request must meet its role's SLO. Resource counts are upper bounds only.
    """
    reasons = []
    scenarios = {}
    result = dict(schema='ops-decision-v1', state='hold', auto_promote=False,
                  reasons=reasons, rollback=None, eligible_nodes=[], scenarios=scenarios)
    if (not isinstance(required_scenarios, (list, tuple, set, frozenset))
            or not required_scenarios or any(s not in SCENARIOS for s in required_scenarios)
            or len(set(required_scenarios)) != len(required_scenarios)):
        reasons.append('invalid_required_scenarios')
        return result
    result['required_scenarios'] = sorted(required_scenarios)
    try:
        validate_policy(policy)
    except INVALID:
        reasons.append('invalid_policy')
        return result
    if not isinstance(docs, (list, tuple)) or not docs:
        reasons.append('no_evidence')
        return result

    result['policy_name'] = policy['name']
    inventories = []
    seen = set()
    unmeasured = set()
    identity = None
    consistent = True
    for index, doc in enumerate(docs):
        try:
            service = doc['service']
            scene = service['scenario']
            if scene not in SCENARIOS:
                raise ValueError('unknown scenario')
            if scene in seen:
                consistent = False
                reasons.append(f'duplicate_scenario:{scene}')
                continue
            seen.add(scene)
            score = contract.evaluate(doc, policy)
        except stream_timing.MissingEvidence:
            unmeasured.add(scene)
            consistent = False
            reasons.append(f'stream_evidence:{scene}')
            continue
        except INVALID:
            # Never reflect request content from parsing errors in a decision.
            consistent = False
            reasons.append(f'invalid_evidence:{index}')
            continue

        if identity is None:
            identity = {k: service[k] for k in IDENTITY}
        else:
            for k in IDENTITY:
                if service[k] != identity[k]:
                    consistent = False
                    reasons.append(f'service_mismatch:{scene}:{k}')
        scenarios[scene] = {k: score[k] for k in (
            'state', 'warnings', 'arrival', 'cache', 'input_unmatched', 'output_mismatches', 'baseline', 'candidate')}
        scenarios[scene].update(workload=service['workload'], concurrency=service['concurrency'])
        if score['state'] != 'inspect':
            reasons.append(f"{scene}:{score['state']}")
        reasons.extend(f'{scene}:warning:{warning}' for warning in score['warnings'])
        for role, stats in score['candidate']['roles'].items():
            if stats['passed'] != stats['n']:
                reasons.append(f"{scene}:slo:{role}:{stats['passed']}/{stats['n']}")

        try:
            snapshot = placement.inventory(service, doc.get('nodes', []), policy)
            plans = snapshot.plans
        except INVALID:
            reasons.append(f'invalid_inventory:{scene}')
            continue
        inventories.append(snapshot)
        if not any(p['resource_upper_bound'] for p in plans):
            matching = [p for p in plans if p['platform_match']]
            if matching and all(p['scope'] == 'missing_numa' for p in matching):
                reasons.append(f'missing_numa:{scene}')
            elif ((policy.get('require_device_ids') or policy.get('min_device_memory_mib')) and matching and
                  all(p['device_evidence'] == 'counts_only' for p in matching)):
                reasons.append(f'missing_device_ids:{scene}')
            elif any(p.get('memory_check') == 'insufficient' for p in matching):
                reasons.append(f'insufficient_device_memory:{scene}')
            elif any(p.get('memory_check') == 'missing' for p in matching):
                reasons.append(f'missing_device_memory:{scene}')
            else:
                reasons.append(f'no_capacity:{scene}')

    missing = set(required_scenarios) - scenarios.keys() - unmeasured
    reasons.extend(f'missing_scenario:{s}' for s in sorted(missing))
    common, blocker = placement.intersect(inventories)
    if not blocker and consistent and not missing and len(inventories) == len(docs):
        capacity = placement.replica_capacity(common, policy)
        if capacity:
            result['replica_capacity'] = capacity
            blocker = capacity['blocker']
    if blocker:
        reasons.append(blocker)
    if identity and consistent:
        result['service'] = identity
        result['rollback'] = identity['baseline']
    if not reasons:
        result['state'] = 'manual_review'
        result['eligible_nodes'] = common
    return result
