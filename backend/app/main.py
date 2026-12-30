import collections, os, time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import finder, hours, nlp, places, planner, solver, store, webhours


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
        ip = (request.headers.get('x-forwarded-for') or (request.client.host if request.client else 'x')).split(',')[0].strip()
        if len(HITS) > 5000:
            HITS.clear()
        q, now = HITS[ip], time.time()
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= int(os.getenv('WAYFARER_RATE_PER_MIN', '60')):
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


@app.post('/api/places')
async def find(r: PlaceReq):
    try:
        named = r.place or (None if r.f else r.q)
        if named:
            return await finder.find(named, r.area, r.f, r.lat, r.lon, r.radius, r.near, nlp.place_queries)
        lat, lon = (await finder._area(r.area, r.lat, r.lon) if r.area else None) or (r.lat, r.lon)
        cands = await places.search(r.f, r.cat, lat, lon, r.radius)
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
    matrix = await places.osrm_table(planner.points(start, nodes), r.mode) if nodes else None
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
