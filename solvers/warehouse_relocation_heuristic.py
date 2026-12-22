"""搬箱量少优先、其次就近的快速移库任务选择。"""
from time import monotonic


def solve(pairs, options, deadline):
    selected, used = [], set()
    for i,p in enumerate(pairs):
        if monotonic()>=deadline:
            break
        slots = {p['source_slot'],p['floor_slot']}
        if not used & slots:
            selected.append(i)
            used |= slots
        if len(selected)>=options['max_tasks']:
            break
    return selected, 'not_proven'
