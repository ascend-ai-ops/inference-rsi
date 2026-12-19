"""Static replica bounds by node, NUMA domain and optional device inventory."""
from collections import defaultdict
from dataclasses import dataclass, field
import re

from loop import check

RESOURCES = ('free_cores', 'free_devices')
BLOCKERS = frozenset(('invalid_inventory', 'no_capacity', 'missing_numa', 'missing_device_ids',
                      'no_common_node', 'no_common_numa', 'no_common_devices'))


@dataclass
class Inventory:
    """Use the sets for local joins only. Only plans may enter a receipt."""
    plans: list
    per_replica: int
    devices: dict = field(repr=False)


def _counts(row):
    for key in RESOURCES:
        check(type(row.get(key)) is int and row[key] >= 0, 'invalid resource count')


def device_ids(row):
    """Read only pre-pseudonymized IDs, never raw serial numbers or bus paths."""
    values = row['free_device_ids']
    check(isinstance(values, list) and all(isinstance(v, str) and
          re.fullmatch('[0-9a-fA-F]{64}', v) for v in values), 'invalid device identifiers')
    return [v.lower() for v in values]


def _identified(row):
    values = device_ids(row)
    unique = frozenset(values)
    check(len(values) == len(unique) == row['free_devices'], 'invalid device membership')
    return unique


def inventory(service, nodes, policy):
    """Validate one snapshot, checking ownership before filtering incompatible nodes."""
    require_numa = policy.get('require_numa', False)
    require_ids = policy.get('require_device_ids', False)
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
        limits, local = {}, set()
        for row in rows:
            key = row.get('id') if detailed else None
            if detailed:
                check(type(key) is int and key >= 0 and key not in limits, 'invalid or duplicate NUMA id')
            _counts(row)
            if identified:
                check('free_device_ids' in row, 'partial device inventory')
                ids = _identified(row)
                check(assigned.isdisjoint(ids), 'duplicate device assignment')
                devices[name, key] = ids
                assigned.update(ids)
                local.update(ids)
            limits[key] = min(row['free_cores'] // service['cores'],
                              row['free_devices'] // service['devices']) if allowed else 0
        plan = dict(node=name, platform_match=matched, resource_upper_bound=sum(limits.values()),
                    device_evidence='identified' if identified else 'counts_only')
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
    return Inventory(plans, service['devices'], devices)


def fit(service, nodes, *, require_numa=False, require_device_ids=False):
    """Return redacted bounds for one inventory, without its device sets."""
    return inventory(service, nodes, dict(require_numa=require_numa,
                                          require_device_ids=require_device_ids)).plans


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
        if name in identified:
            result['device_evidence'] = 'identified'
        if None not in limits:
            result['numa_domains'] = [dict(id=k, resource_upper_bound=limits[k]) for k in sorted(limits)]
        nodes.append(result)
    return nodes, None
