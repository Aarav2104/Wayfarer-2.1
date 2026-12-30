"""Deterministic planner: Google OR-Tools, vehicle routing with time windows.
Each task may have several candidate places; the solver visits at most one per task,
respects opening hours, finishes by 'before' deadlines, and minimises travel plus waiting time.
Plans cover today only (late in the evening, the next few hours).
Tasks that cannot fit are dropped with a reason instead of being silently ignored."""
import math
from dataclasses import dataclass
from ortools.constraint_solver import pywrapcp, routing_enums_pb2

HORIZON = 3 * 1440
LATE_HOURS = 240  # a plan made late in the evening may run this far past midnight
PENALTY = 100_000
SPEED = {'car': 22.0, 'foot': 4.8}


@dataclass
class Cand:
    lat: float
    lon: float
    name: str = ''
    intervals: list | None = None  # None = hours unknown


@dataclass
class Task:
    id: str
    title: str
    dur: int
    cands: list
    before: int | None = None
    pin: int | None = None


def hav(a, b):
    r = math.pi / 180
    dl, dn = (b[0] - a[0]) * r, (b[1] - a[1]) * r
    x = math.sin(dl / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin(dn / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


def estimate(a, b, mode):
    return math.ceil(hav(a, b) * 1.3 / SPEED.get(mode, 22.0) * 60)


def fmt(m):
    m = int(m) % 1440
    return f"{(m // 60) % 12 or 12}:{m % 60:02d} {'am' if m < 720 else 'pm'}"


def last_start(now):
    """Latest minute at which a visit may begin. Later openings are reported, not planned."""
    return max(1440, now + LATE_HOURS) - 1


def _merged(intervals):
    """Join touching intervals, so 24/7 places do not appear to close at midnight."""
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(e, out[-1][1]))
        else:
            out.append((s, e))
    return out


def _pieces(c, dur, now, before):
    """Ranges of arrival times that leave enough time to finish before closing and before the deadline."""
    out = []
    for s, e in (_merged(c.intervals) if c.intervals is not None else [(0, HORIZON)]):
        lo, hi = max(s, now), min(e - dur, last_start(now))
        if before is not None:
            hi = min(hi, before - dur)
        if lo <= hi:
            out.append((lo, hi))
    return out


def _why_not(t, cands, now):
    if t.before is not None and any(_pieces(c, t.dur, now, None) for c in cands):
        return (f'It cannot be finished by {fmt(t.before)}: it needs about {t.dur} min there. '
                'Try a later deadline or a different place.')
    later = [s for c in cands for s, e in _merged(c.intervals or []) if s > last_start(now) and e - s >= t.dur]
    if later:
        return f'Not open long enough today. Opens tomorrow at {fmt(min(later))}. Plan it tomorrow or pick a different place.'
    return 'No place for this task is open long enough today. Try another day or a different place.'


def build_nodes(now, tasks):
    nodes, dropped = [], []
    for t in tasks:
        idx = [t.pin] if t.pin is not None and 0 <= t.pin < len(t.cands) else range(len(t.cands))
        found = False
        for i in idx:
            p = _pieces(t.cands[i], t.dur, now, t.before)
            if p:
                nodes.append((t, i, p))
                found = True
        if not found:
            dropped.append({'task_id': t.id, 'reason': _why_not(t, [t.cands[i] for i in idx], now)})
    return nodes, dropped


def points(start, nodes):
    return [start] + [(t.cands[i].lat, t.cands[i].lon) for t, i, _ in nodes]


def plan(start, now, tasks, mode='car', matrix=None, limit_ms=None):
    nodes, dropped = build_nodes(now, tasks)
    res = {'stops': [], 'dropped': dropped, 'travel_min': 0}
    if not nodes:
        return res
    pts = points(start, nodes)
    n = len(pts) + 1
    end = n - 1
    M = [[(matrix[i][j] if matrix and matrix[i][j] is not None else estimate(pts[i], pts[j], mode))
          for j in range(len(pts))] for i in range(len(pts))]
    service = [0] + [t.dur for t, _, _ in nodes] + [0]

    def travel(i, j):
        return 0 if i == end or j == end else M[i][j]

    mgr = pywrapcp.RoutingIndexManager(n, 1, [0], [end])
    rt = pywrapcp.RoutingModel(mgr)
    # Matrices rather than Python callbacks: faster, and the solver never has to call back into Python.
    cost = rt.RegisterTransitMatrix([[travel(i, j) for j in range(n)] for i in range(n)])
    tcb = rt.RegisterTransitMatrix([[travel(i, j) + service[i] for j in range(n)] for i in range(n)])
    rt.SetArcCostEvaluatorOfAllVehicles(cost)
    rt.AddDimension(tcb, HORIZON, HORIZON, False, 'T')
    dim = rt.GetDimensionOrDie('T')
    dim.CumulVar(rt.Start(0)).SetRange(now, now)
    dim.SetSpanCostCoefficientForAllVehicles(1)  # finishing sooner matters too, so waiting has a cost
    groups = {}
    for k, (t, i, p) in enumerate(nodes, start=1):
        idx = mgr.NodeToIndex(k)
        dim.CumulVar(idx).SetRange(p[0][0], p[-1][1])
        for (_, b), (c, _) in zip(p, p[1:]):
            if c - b > 1:
                dim.CumulVar(idx).RemoveInterval(b + 1, c - 1)
        groups.setdefault(t.id, []).append(idx)
    for idxs in groups.values():
        rt.AddDisjunction(idxs, PENALTY, 1)
    sp = pywrapcp.DefaultRoutingSearchParameters()
    sp.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    sp.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    sp.time_limit.FromMilliseconds(limit_ms or min(2000, max(150, 25 * len(nodes))))
    sol = rt.SolveWithParameters(sp)
    visited, prev, clock = set(), 0, now
    if sol:
        idx = sol.Value(rt.NextVar(rt.Start(0)))
        while not rt.IsEnd(idx):
            k = mgr.IndexToNode(idx)
            t, ci, pcs = nodes[k - 1]
            reach = clock + M[prev][k]
            arr, hi = next((max(a, reach), b) for a, b in pcs if reach <= b)  # earliest allowed arrival
            wait, clock = arr - reach, arr + t.dur
            urgent = hi - arr < 45 and hi < last_start(now)
            binding_deadline = t.before is not None and hi + t.dur == t.before
            why = 'Nearest next stop'
            if urgent:
                why = ('Early because you need it done by ' + fmt(t.before)) if binding_deadline \
                    else 'Early because it closes at ' + fmt(hi + t.dur)
            res['stops'].append({'task_id': t.id, 'cand': ci, 'arrive': arr, 'depart': arr + t.dur,
                                 'dur': t.dur, 'wait': wait, 'why': why})
            res['travel_min'] += M[prev][k]
            visited.add(t.id)
            prev = k
            idx = sol.Value(rt.NextVar(idx))
    seen = {d['task_id'] for d in dropped}
    for t in tasks:
        if t.id not in visited and t.id not in seen:
            res['dropped'].append({'task_id': t.id, 'reason':
                'It does not fit before its deadline or closing time together with your other tasks. '
                'Consider skipping it today or moving it to tomorrow.'})
    return res
