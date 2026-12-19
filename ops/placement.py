"""Static replica bounds by node, NUMA domain and optional device inventory."""
from collections import defaultdict
from dataclasses import dataclass, field
import re

from loop import check

RESOURCES = ('free_cores', 'free_devices')
BLOCKERS = frozenset(('invalid_inventory', 'no_capacity', 'missing_numa', 'missing_device_ids',
                      'missing_device_memory', 'insufficient_device_memory',
                      'no_common_node', 'no_common_numa', 'no_common_devices',
                      'insufficient_replicas', 'insufficient_failover'))


@dataclass
class Inventory:
    """Use the sets for local joins only. Only plans may enter a receipt."""
    plans: list
    per_replica: int
    devices: dict = field(repr=False)
    min_device_memory_mib: int = 0


def _counts(row):
    for key in RESOURCES:
        check(type(row.get(key)) is int and row[key] >= 0, 'invalid resource count')


def _device_id(value):
    check(isinstance(value, str) and re.fullmatch('[0-9a-fA-F]{64}', value),
          'invalid device identifiers')
    return value.lower()


def device_ids(row):
    """Read only pre-pseudonymized IDs, never raw serial numbers or bus paths."""
    values = row['free_device_ids']
    check(isinstance(values, list), 'invalid device identifiers')
    return [_device_id(v) for v in values]


def memory_floor(policy):
    minimum = policy.get('min_device_memory_mib', 0)
    check(type(minimum) is int and minimum >= 0, 'invalid device memory minimum')
    return minimum


def replica_requirements(policy):
    target = policy.get('target_replicas', 1)
    losses = policy.get('tolerated_node_failures', 0)
    check(type(target) is int and target > 0, 'invalid replica target')
    check(type(losses) is int and losses >= 0, 'invalid node failure count')
    return target, losses


def replica_capacity(nodes, policy):
    """Use one bound per common node. Losing a node removes all its NUMA domains."""
    if 'target_replicas' not in policy and 'tolerated_node_failures' not in policy:
        return None
    target, losses = replica_requirements(policy)
    bounds = sorted((n['resource_upper_bound'] for n in nodes if n['resource_upper_bound']),
                    reverse=True)
    total = sum(bounds)
    remaining = sum(bounds[losses:])
    blocker = None
    if total < target:
        blocker = 'insufficient_replicas'
    elif remaining < target:
        blocker = 'insufficient_failover'
    return dict(target_replicas=target, tolerated_node_failures=losses,
                eligible_node_count=len(bounds), resource_upper_bound=total,
                surviving_upper_bound=remaining, blocker=blocker)


def device_memory(row):
    """Parse an exact ID-to-MiB map without reflecting private values in errors."""
    values = row['free_device_memory_mib']
    check(isinstance(values, dict), 'invalid device memory map')
    result = {}
    for name, amount in values.items():
        key = _device_id(name)
        check(key not in result and type(amount) is int and amount >= 0,
              'invalid or duplicate device memory observation')
        result[key] = amount
    return result


def _memory_map(node, rows, members):
    parent = device_memory(node) if 'free_device_memory_mib' in node else None
    if 'numa_domains' in node and any('free_device_memory_mib' in row for row in rows):
        combined = {}
        for row in rows:
            check('free_device_memory_mib' in row, 'partial domain memory inventory')
            observed = device_memory(row)
            check(observed.keys() == members[row['id']], 'wrong domain memory membership')
            combined.update(observed)
        check(parent is None or parent == combined, 'node and domain memory disagree')
        return combined
    if parent is not None:
        check(parent.keys() == set().union(*members.values()), 'wrong node memory membership')
    return parent


def _identified(row):
    values = device_ids(row)
    unique = frozenset(values)
    check(len(values) == len(unique) == row['free_devices'], 'invalid device membership')
    return unique


def inventory(service, nodes, policy):
    """Validate one snapshot, checking ownership before filtering incompatible nodes."""
    require_numa = policy.get('require_numa', False)
    require_ids = policy.get('require_device_ids', False)
    minimum = memory_floor(policy)
    check(type(require_numa) is bool and type(require_ids) is bool and
          isinstance(nodes, list), 'invalid placement input')
    for key in ('cores', 'devices'):
        check(type(service.get(key)) is int and service[key] > 0, 'invalid replica size')

    plans, devices = [], {}
    names, assigned = set(), set()
    for node in nodes:
        name = node['node']
        check(isinstance(name, str) and name.strip() and name not in names, 'invalid or duplicate node')
        names.add(name)
        _counts(node)
        matched = all(service[k] == node[k] for k in ('device', 'platform'))
        detailed = 'numa_domains' in node
        rows = node.get('numa_domains', [node])
        check(isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows),
              'incomplete NUMA inventory')
        identified = 'free_device_ids' in node or any('free_device_ids' in r for r in rows)
        allowed = matched and (detailed or not require_numa) and (identified or not require_ids)
        members, capacities, local = {}, {}, set()
        for row in rows:
            key = row.get('id') if detailed else None
            if detailed:
                check(type(key) is int and key >= 0 and key not in capacities, 'invalid or duplicate NUMA id')
            _counts(row)
            if identified:
                check('free_device_ids' in row, 'partial device inventory')
                ids = _identified(row)
                check(assigned.isdisjoint(ids), 'duplicate device assignment')
                members[key] = ids
                assigned.update(ids)
                local.update(ids)
            capacities[key] = min(row['free_cores'] // service['cores'],
                                  row['free_devices'] // service['devices']) if allowed else 0

        # Validate *all* ownership before filtering. An undersized card must
        # still count toward the declared inventory and duplicate checks.
        check(identified or not any('free_device_memory_mib' in r for r in [node, *rows]),
              'memory observations require identified devices')
        memory = _memory_map(node, rows, members)
        limits = dict(capacities)
        if minimum and memory is None:
            limits = dict.fromkeys(capacities, 0)
        for key, ids in members.items():
            if minimum:
                ids = frozenset(i for i in ids if memory is not None and memory[i] >= minimum)
                limits[key] = min(limits[key], len(ids) // service['devices'])
            devices[name, key] = ids
        plan = dict(node=name, platform_match=matched, resource_upper_bound=sum(limits.values()),
                    device_evidence='identified' if identified else 'counts_only')
        if minimum:
            plan['min_device_memory_mib'] = minimum
            if memory is None:
                plan['memory_check'] = 'missing'
            elif sum(capacities.values()) and not any(limits.values()):
                plan['memory_check'] = 'insufficient'
            else:
                plan['memory_check'] = 'checked'
        if detailed:
            for resource in RESOURCES:
                check(sum(r[resource] for r in rows) == node[resource], 'inconsistent NUMA totals')
            if 'free_device_ids' in node:
                check(_identified(node) == local, 'inconsistent node device membership')
            plan.update(scope='numa', numa_domains=[dict(id=k, resource_upper_bound=limits[k])
                                                    for k in sorted(limits)])
        else:
            plan['scope'] = 'missing_numa' if require_numa else 'node'
        plans.append(plan)
    return Inventory(plans, service['devices'], devices, minimum)


def fit(service, nodes, *, require_numa=False, require_device_ids=False,
        min_device_memory_mib=0):
    """Return redacted bounds for one inventory, without its device sets."""
    return inventory(service, nodes, dict(require_numa=require_numa,
                                          require_device_ids=require_device_ids,
                                          min_device_memory_mib=min_device_memory_mib)).plans


def _slots(plans):
    # None denotes node-level estimates. It is not a wildcard for a known domain.
    for plan in plans:
        for entry in plan.get('numa_domains', [plan]):
            if entry['resource_upper_bound'] > 0:
                yield (plan['node'], entry.get('id')), entry['resource_upper_bound']


def intersect(inventories):
    """Intersect actual free sets before rounding down to whole replicas."""
    common = names = None
    snapshots = []
    for item in inventories:
        if not isinstance(item, Inventory):
            # Older callers pass count-only plans. Identified plans have lost
            # membership information and must never be rejoined using totals.
            check(all(p.get('device_evidence') != 'identified' for p in item),
                  'device intersection requires source inventories')
            item = Inventory(item, 1, {})
        check(not snapshots or snapshots[0].min_device_memory_mib == item.min_device_memory_mib,
              'device memory requirement changed')
        snapshots.append(item)
        slots = dict(_slots(item.plans))
        available = {node for node, _ in slots}
        names = available if names is None else names & available
        if common is None:
            common = slots
        else:
            common = {key: min(common[key], slots[key]) for key in common.keys() & slots.keys()}
    if not common:
        return [], 'no_common_numa' if names else 'no_common_node'

    by_node = defaultdict(dict)
    identified = set()
    for slot, count in common.items():
        name, domain = slot
        sets = [s.devices[slot] for s in snapshots if slot in s.devices]
        if sets:
            if len(sets) != len(snapshots):
                continue
            shared = frozenset.intersection(*sets)
            count = min(count, len(shared) // max(s.per_replica for s in snapshots))
            if not count:
                continue
            identified.add(name)
        by_node[name][domain] = count
    if not by_node:
        return [], 'no_common_devices'

    nodes = []
    for name, limits in sorted(by_node.items()):
        result = dict(node=name, resource_upper_bound=sum(limits.values()))
        if snapshots[0].min_device_memory_mib:
            result['min_device_memory_mib'] = snapshots[0].min_device_memory_mib
        if name in identified:
            result['device_evidence'] = 'identified'
        if None not in limits:
            result['numa_domains'] = [dict(id=k, resource_upper_bound=limits[k]) for k in sorted(limits)]
        nodes.append(result)
    return nodes, None
