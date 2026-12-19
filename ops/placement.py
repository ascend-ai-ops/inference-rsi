"""Static replica bounds. A declared NUMA domain cannot lend resources to another."""
from collections import defaultdict

from loop import check

RESOURCES = ('free_cores', 'free_devices')


def _counts(row):
    for key in RESOURCES:
        check(type(row.get(key)) is int and row[key] >= 0, 'invalid resource count')


def fit(service, nodes, *, require_numa=False):
    """Use node totals only for legacy inventories without a topology requirement."""
    check(type(require_numa) is bool and isinstance(nodes, list), 'invalid placement input')
    for key in ('cores', 'devices'):
        check(type(service.get(key)) is int and service[key] > 0, 'invalid replica size')

    def bound(row):
        return min(row['free_cores'] // service['cores'], row['free_devices'] // service['devices'])

    plans = []
    seen = set()
    for node in nodes:
        name = node['node']
        check(isinstance(name, str) and name.strip() and name not in seen, 'invalid or duplicate node')
        seen.add(name)
        _counts(node)
        matched = all(service[k] == node[k] for k in ('device', 'platform'))
        plan = dict(node=name, platform_match=matched, resource_upper_bound=0)
        if 'numa_domains' not in node:
            plan['scope'] = 'missing_numa' if require_numa else 'node'
            if matched and not require_numa:
                plan['resource_upper_bound'] = bound(node)
        else:
            domains = node['numa_domains']
            check(isinstance(domains, list) and domains, 'incomplete NUMA inventory')
            limits = {}
            for domain in domains:
                check(isinstance(domain, dict), 'invalid NUMA domain')
                key = domain.get('id')
                check(type(key) is int and key >= 0 and key not in limits, 'invalid or duplicate NUMA id')
                _counts(domain)
                limits[key] = bound(domain) if matched else 0
            for key in RESOURCES:
                check(sum(d[key] for d in domains) == node[key], 'inconsistent NUMA totals')
            plan.update(scope='numa', resource_upper_bound=sum(limits.values()),
                        numa_domains=[dict(id=k, resource_upper_bound=limits[k]) for k in sorted(limits)])
        plans.append(plan)
    return plans


def _slots(plans):
    # None denotes node-level estimates. It is not a wildcard for a known domain.
    for plan in plans:
        for entry in plan.get('numa_domains', [plan]):
            if entry['resource_upper_bound'] > 0:
                yield (plan['node'], entry.get('id')), entry['resource_upper_bound']


def intersect(inventories):
    """Minimize per common domain before summing, within and across windows."""
    common = names = None
    for plans in inventories:
        slots = dict(_slots(plans))
        available = {node for node, _ in slots}
        names = available if names is None else names & available
        if common is None:
            common = slots
        else:
            common = {key: min(common[key], slots[key]) for key in common.keys() & slots.keys()}
    if not common:
        return [], 'no_common_numa' if names else 'no_common_node'

    by_node = defaultdict(dict)
    for (name, domain), count in common.items():
        by_node[name][domain] = count
    nodes = []
    for name, limits in sorted(by_node.items()):
        result = dict(node=name, resource_upper_bound=sum(limits.values()))
        if None not in limits:
            result['numa_domains'] = [dict(id=k, resource_upper_bound=limits[k]) for k in sorted(limits)]
        nodes.append(result)
    return nodes, None
