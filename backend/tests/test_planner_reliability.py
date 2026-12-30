"""Today-only plans, finish-by deadlines, a responsive server, and per-device learning."""
import asyncio, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from fastapi.testclient import TestClient
from app import main, places, planner
from app.main import app

START = (0.0, 0.0)
A, B = 'device-aaaaaaaaaaaaaaaa', 'device-bbbbbbbbbbbbbbbb'
def C(lat, lon, iv=None): return planner.Cand(lat, lon, '', iv)


@pytest.fixture
def client(monkeypatch, tmp_path):
    async def no_table(*a, **k): return None
    monkeypatch.setattr(places, 'osrm_table', no_table)
    monkeypatch.setenv('WAYFARER_DB', str(tmp_path / 'w.db'))
    main.HITS.clear()
    yield TestClient(app)
    main.HITS.clear()


# ---- 1. nothing slips to tomorrow silently ----
def test_task_closed_until_tomorrow_is_reported_and_does_not_delay_others():
    bank = planner.Task('bank', 'Bank', 15, [C(0.001, 0, [(540, 1020), (1980, 2460)])])
    milk = planner.Task('milk', 'Milk', 10, [C(0.02, 0.02)])
    r = planner.plan(START, 20 * 60, [bank, milk])
    assert [s['task_id'] for s in r['stops']] == ['milk'] and r['stops'][0]['arrive'] < 21 * 60
    assert r['dropped'][0]['task_id'] == 'bank' and 'tomorrow at 9:00 am' in r['dropped'][0]['reason']


def test_does_other_errands_instead_of_waiting_outside_a_closed_shop():
    shut = planner.Task('shut', 'Opens at 11', 10, [C(0.01, 0, [(660, 1080)])])
    free = planner.Task('free', 'Any time', 30, [C(0.02, 0)])
    r = planner.plan(START, 600, [shut, free])
    assert [s['task_id'] for s in r['stops']] == ['free', 'shut']
    assert r['stops'][1]['arrive'] == 660 and r['stops'][1]['wait'] > 0


def test_late_evening_plan_may_run_past_midnight():
    t = planner.Task('m', 'Medicines', 10, [C(0.05, 0, [(0, 1440), (1440, 2880)])])
    s = planner.plan(START, 23 * 60 + 50, [t])['stops'][0]
    assert s['arrive'] > 1440 and 'closes' not in s['why']


# ---- 2. "before 2 pm" means finished by 2 pm ----
def test_deadline_applies_to_finishing():
    now = 13 * 60 + 55
    late = planner.plan(START, now, [planner.Task('x', 'X', 60, [C(0.0001, 0)], before=840)])
    assert not late['stops'] and 'finished by 2:00 pm' in late['dropped'][0]['reason']
    ok = planner.plan(START, 12 * 60 + 55, [planner.Task('x', 'X', 60, [C(0.0001, 0)], before=840)])['stops'][0]
    assert ok['depart'] <= 840 and 'done by 2:00 pm' in ok['why']


# ---- 3. planning does not freeze other visitors ----
def test_server_stays_responsive_while_planning(client):
    cands = [{'lat': 0.01 * i, 'lon': 0.007 * i} for i in range(1, 9)]
    req = main.PlanReq(start={'lat': 0, 'lon': 0}, now=600, tasks=[
        {'id': str(n), 'title': 't', 'cands': [{'lat': c['lat'] + n * .003, 'lon': c['lon'] - n * .004} for c in cands]} for n in range(12)])

    async def run():
        gaps, done = [], False
        async def ticker():
            while not done:
                t = time.perf_counter(); await asyncio.sleep(0.01); gaps.append(time.perf_counter() - t)
        tick = asyncio.create_task(ticker())
        await asyncio.sleep(0.03)
        r = await main.plan(req)
        done = True
        await tick
        return r, max(gaps)
    r, worst = asyncio.run(run())
    assert len(r['stops']) == 12 and worst < 0.5


def test_small_plans_are_quick():
    t = time.perf_counter()
    planner.plan(START, 600, [planner.Task(str(i), '', 10, [C(0.01 * i, 0)]) for i in range(3)])
    assert time.perf_counter() - t < 1


# ---- 4. one visitor cannot change another visitor's timings ----
def _dur(client, uid):
    r = client.post('/api/plan', json={'uid': uid, 'start': {'lat': 0, 'lon': 0}, 'now': 600, 'weekday': 1, 'tasks': [
        {'id': 'b', 'title': 'Bank', 'cat': 'Bank', 'dur': 15, 'cands': [{'lat': 0.01, 'lon': 0}]}]})
    return r.json()['stops'][0]['dur']


def test_learned_times_stay_with_the_device_that_recorded_them(client):
    for _ in range(20):
        client.post('/api/event', json={'uid': A, 'kind': 'done', 'cat': 'Bank', 'dwell': 60})
        client.post('/api/event', json={'kind': 'done', 'cat': 'Bank', 'dwell': 60})
    assert _dur(client, A) > 40
    assert _dur(client, B) == 15 and _dur(client, None) == 15


def test_malformed_device_id_and_unknown_category_are_rejected_or_ignored(client):
    assert client.post('/api/event', json={'uid': 'x', 'kind': 'done', 'cat': 'Bank', 'dwell': 60}).status_code == 422
    client.post('/api/event', json={'uid': A, 'kind': 'done', 'cat': 'made up', 'dwell': 60})
    from app import store
    assert store.estimate(A, 'made up', 15) == 15


def test_planner_recovers_if_its_worker_process_dies(client):
    from app import solver
    assert _dur(client, None) == 15
    for p in list(solver._pool._processes.values()):
        p.kill(); p.join()
    assert _dur(client, None) == 15
