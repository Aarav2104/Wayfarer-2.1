import asyncio, collections, os, time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import finder, hours, localindex, nlp, places, planner, solver, store, webhours


@asynccontextmanager
async def lifespan(_):
    solver.start()
    yield
    solver.stop()


app = FastAPI(title='Wayfarer 2.1', lifespan=lifespan)
HITS = collections.defaultdict(collections.deque)
UID = r'^[A-Za-z0-9-]{16,64}$'  # random id made by the browser


@app.middleware('http')
async def rate_limit(request: Request, call_next):
    path = request.url.path
    if path.startswith('/api/') and path != '/api/health':
        typing = path == '/api/suggest'  # one request per few letters, answered locally
        ip = (request.headers.get('x-forwarded-for') or (request.client.host if request.client else 'x')).split(',')[0].strip()
        if len(HITS) > 5000:
            HITS.clear()
        q, now = HITS[ip + ('t' if typing else '')], time.time()
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= int(os.getenv('WAYFARER_RATE_PER_MIN', '60')) * (5 if typing else 1):
            return JSONResponse({'detail': 'Too many requests. Please wait a minute.'}, status_code=429)
        q.append(now)
    return await call_next(request)


class Pt(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class CandIn(Pt):
    name: str = Field('', max_length=200)
    oh: str | None = Field(None, max_length=300)


class TaskIn(BaseModel):
    id: str = Field(max_length=40)
    title: str = Field(max_length=120)
    cat: str | None = None
    dur: int = Field(15, ge=1, le=480)
    before: int | None = Field(None, ge=0, le=2880)
    pin: int | None = None
    cands: list[CandIn] = Field(max_length=20)


class PlanReq(BaseModel):
    uid: str | None = Field(None, pattern=UID)
    start: Pt
    now: int = Field(ge=0, le=1440)
    weekday: int = Field(default_factory=lambda: datetime.now().weekday(), ge=0, le=6)
    mode: str = 'car'
    tasks: list[TaskIn] = Field(max_length=12)


class PlaceReq(BaseModel):
    f: list[str] | None = None
    q: str = Field('', max_length=120)
    place: str | None = Field(None, max_length=120)
    area: str | None = Field(None, max_length=120)
    near: bool = False
    cat: str = ''
    lat: float
    lon: float
    radius: int = Field(3000, ge=200, le=8000)


class ParseReq(BaseModel):
    text: str = Field(max_length=500)


class HoursReq(BaseModel):
    name: str = Field(max_length=200)
    addr: str = Field('', max_length=200)
    lat: float
    lon: float


class EventReq(BaseModel):
    uid: str | None = Field(None, pattern=UID)
    kind: str
    cat: str | None = None
    dwell: int | None = None


@app.get('/api/health')
def health():
    return {'ok': True, 'gemini': bool(os.getenv('GEMINI_API_KEY') and os.getenv('GEMINI_MODEL'))}


@app.post('/api/parse')
async def parse(r: ParseReq):
    tasks, source = await nlp.parse(r.text)
    return {'tasks': tasks, 'source': source}


class SuggestReq(Pt):
    q: str = Field(max_length=200)


@app.post('/api/area')
async def area(r: Pt):
    """Load the places around a start point ahead of the first search."""
    return {'ready': await localindex.ensure(r.lat, r.lon, 45)}


@app.post('/api/suggest')
async def suggest(r: SuggestReq):
    """Places for the errand being typed, like the list under a map's search box."""
    if len(r.q.strip()) < 2 or not localindex.ready(r.lat, r.lon):
        return {'items': []}
    head, last = nlp.last_part(r.q)
    t = (nlp.parse_rules(last) or [None])[-1]
    if not t:
        return {'items': []}
    if t['place'] and t['area']:  # "Apollo in Indiranagar" needs a lookup of the area, done on Add
        return {'items': []}
    return {'items': await finder.suggest(t['place'], r.lat, r.lon, t['f']), 'head': head,
            'task': {k: t[k] for k in ('title', 'cat', 'f', 'before', 'dur')}}


async def nearby(f, cat, lat, lon, radius):
    """Places of a kind: the local index for completeness, OpenStreetMap for opening hours."""
    mine = localindex.of_kind(f, lat, lon, radius / 1000) if await localindex.ensure(lat, lon) else []
    if len(mine) < 3:
        return await places.search(f, cat, lat, lon, radius)
    if time.time() >= places._down.get('overpass', 0):
        try:
            for o in await asyncio.wait_for(places._overpass_kind(f, lat, lon, radius), 3):
                twin = next((m for m in mine if places._km((m['lat'], m['lon']), (o['lat'], o['lon'])) < .15
                             and finder.match(places.toks(m['name']), o['name'])[0] >= .7), None)
                if twin:
                    twin['oh'] = twin['oh'] or o['oh']
        except asyncio.TimeoutError:
            places._down['overpass'] = time.time() + 300
        except Exception:
            pass
    return [{k: m[k] for k in ('lat', 'lon', 'name', 'addr', 'oh', 'ph')} for m in mine[:10]]


@app.post('/api/places')
async def find(r: PlaceReq):
    try:
        named = r.place or (None if r.f else r.q)
        if named:
            return await finder.find(named, r.area, r.f, r.lat, r.lon, r.radius, r.near, nlp.place_queries)
        lat, lon = (await finder._area(r.area, r.lat, r.lon) if r.area else None) or (r.lat, r.lon)
        if r.cat == 'Airport':
            found = [c for c in await places._nominatim('airport', r.lat, r.lon, True, 60) if c['kind'].startswith('aeroway')]
            found.sort(key=lambda c: -c['importance'])
            return {'cands': found[:6], 'sure': len(found) == 1, 'note': 'There is more than one near you.' if len(found) > 1 else None, 'branches': 0}
        cands = await nearby(r.f, r.cat, lat, lon, r.radius)
        # Any pharmacy will do, but a journey starts from one particular station.
        which = r.cat in ('Railway station', 'Airport') and len(cands) > 1
        return {'cands': cands, 'sure': not which, 'note': 'There is more than one near you.' if which else None, 'branches': 0}
    except Exception as e:
        raise HTTPException(502, f'Place search unavailable: {type(e).__name__}')


@app.post('/api/plan')
async def plan(r: PlanReq):
    tasks = []
    for t in r.tasks:
        dur = store.estimate(r.uid, t.cat, t.dur) if t.cat else t.dur
        cands = [planner.Cand(c.lat, c.lon, c.name, hours.open_intervals(c.oh, r.weekday)) for c in t.cands[:12]]
        tasks.append(planner.Task(t.id, t.title, dur, cands, t.before, t.pin))
    start = (r.start.lat, r.start.lon)
    nodes, _ = planner.build_nodes(r.now, tasks)
    # One possible stop needs no comparison; the page fetches its exact route anyway.
    matrix = await places.osrm_table(planner.points(start, nodes), r.mode) if len(nodes) > 1 else None
    return await solver.plan(start, r.now, tasks, r.mode, matrix)


@app.post('/api/hours')
async def web_hours(r: HoursReq):
    return await webhours.lookup(r.name, r.addr, r.lat, r.lon)


@app.post('/api/event')
def event(r: EventReq):
    if r.kind == 'done' and r.cat and r.dwell:
        store.record(r.uid, r.cat, r.dwell)
    return {'ok': True}


web = Path(__file__).resolve().parents[2] / 'frontend'
if web.exists():
    app.mount('/', StaticFiles(directory=web, html=True), name='web')
