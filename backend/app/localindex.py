"""Every shop and place around the user, kept in a local SQLite index, so that search is instant and complete.
Source: Overture Maps "places" (open data: CDLA-Permissive-2.0, and Apache-2.0 for the Foursquare part). A square of about 33 km around the user is
read once from the public dataset, then all searches there run locally. Only that square's corners leave the server."""
import asyncio, collections, json, math, multiprocessing, os, re, sqlite3, statistics, time, zlib
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.parse import urljoin
import httpx
from . import places
from .aliases import _skeleton, expand, form_starting, sounds_like

CATALOG = 'https://stac.overturemaps.org/catalog.json'
HALF, KEEP_KM, KEEP_DAYS, MAX_ROWS = 0.15, 9, 90, 1_200_000
KINDS = {  # Overture category -> the OpenStreetMap kind the rest of the app uses
    'bank_or_credit_union': 'amenity=bank', 'atm': 'amenity=atm', 'pharmacy_and_drug_store': 'amenity=pharmacy', 'pharmacy': 'amenity=pharmacy',
    'drug_store': 'amenity=pharmacy', 'grocery_store': 'shop=supermarket', 'supermarket': 'shop=supermarket',
    'convenience_store': 'shop=convenience', 'warehouse_club_store': 'shop=supermarket', 'post_office': 'amenity=post_office',
    'shipping_or_delivery_service': 'amenity=post_office', 'flowers_and_gifts_store': 'shop=gift', 'printing_service': 'shop=copyshop',
    'gas_station': 'amenity=fuel', 'bakery': 'shop=bakery', 'candy_store': 'shop=confectionery', 'dessert_shop': 'shop=confectionery',
    'hospital': 'amenity=hospital', 'outpatient_care_facility': 'amenity=clinic', 'medical_service': 'amenity=clinic',
    'train_station': 'railway=station', 'bus_station': 'amenity=bus_station',
    'restaurant': 'amenity=restaurant', 'casual_eatery': 'amenity=restaurant', 'fast_food_restaurant': 'amenity=fast_food',
    'cafe': 'amenity=cafe', 'coffee_shop': 'amenity=cafe', 'shopping_mall': 'shop=mall', 'gym': 'leisure=fitness_centre',
    'fitness_studio': 'leisure=fitness_centre', 'hindu_place_of_worship': 'amenity=place_of_worship',
    'christian_place_of_worship': 'amenity=place_of_worship', 'muslim_place_of_worship': 'amenity=place_of_worship',
    'police_station': 'amenity=police', 'personal_or_beauty_service': 'shop=beauty', 'hair_salon': 'shop=hairdresser',
    'park': 'leisure=park', 'garden': 'leisure=garden', 'library': 'amenity=library', 'stadium_arena': 'leisure=stadium',
    'historic_site': 'tourism=attraction', 'hotel': 'tourism=hotel', 'resort': 'tourism=hotel', 'lodging': 'tourism=hotel'}
SHOPS = re.compile(r'store|shop|dealer|retail')
EXTRA = Path(__file__).with_name('extra_places.json')  # optional: real places the open data lacks, checked by hand
VERSION = 3  # raise it when the rules for storing places change, so that saved indexes are loaded again
KNOWN = 0.4  # listings the source is less sure of than this are labelled, and shown only when nothing confirmed is near
_synced = set()


def _path():
    return os.getenv('WAYFARER_PLACES', 'places.db')


def enabled():
    return _path() != 'off'


def _conn():
    c = sqlite3.connect(_path(), timeout=20)
    c.execute('pragma journal_mode=wal')
    c.executescript('''create table if not exists p(id integer primary key, gid text unique, name text, addr text, ph text, kind text,
        brand integer, cf real, lat real, lon real, skel text);
        create index if not exists p_skel on p(skel); create index if not exists p_kind on p(kind, lat);
        create virtual table if not exists f using fts5(words, content='', prefix='2 3');
        create table if not exists words(word text primary key, skel text); create index if not exists w_skel on words(skel);
        create table if not exists areas(lat real, lon real, ts integer);''')
    if _path() not in _synced:
        with c:
            if c.execute('pragma user_version').fetchone()[0] != VERSION:
                _clear(c)
                c.execute(f'pragma user_version={VERSION}')
            _add_extra(c)
        _synced.add(_path())
    return c


def _clear(c):
    for t in ('p', 'words', 'areas'):
        c.execute(f'delete from {t}')
    c.execute("insert into f(f) values('delete-all')")


def _add_extra(c):
    """Put the checked places in the index. Their ids are negative and change with the entry, so a corrected entry replaces the old one."""
    items = {-zlib.crc32(json.dumps(x, sort_keys=True).encode()) - 1: x for x in json.loads(EXTRA.read_text('utf-8'))}
    have = {i for i, in c.execute('select id from p where id<0')}
    c.executemany('delete from p where id=?', [(i,) for i in have - items.keys()])
    for i in items.keys() - have:
        x = items[i]
        ts = places.toks(x['name'])
        c.execute('insert or ignore into p values(?,?,?,?,?,?,?,?,?,?,?)', (i, f'extra:{i}', x['name'], x['address'], x.get('phone', ''),
                  _kind(x['category']), int(bool(x.get('brand'))), .95, x['lat'], x['lon'], _skeleton(' '.join(ts))))
        c.execute('insert into f(rowid, words) values(?,?)', (i, ' '.join(ts + places.toks(x.get('brand') or '') + x['category'].split('_'))))
        c.executemany('insert or ignore into words values(?,?)', [(w, _skeleton(w)) for w in ts if len(w) > 2])


def _kind(cat):
    return KINDS.get(cat) or ('shop=' + cat if cat and SHOPS.search(cat) else 'shop=yes' if cat == 'shopping' else 'place=' + (cat or 'unknown'))


def well_placed(rows):
    """Drop listings whose position is wrong. Some are put on the city centre when their address could not be located,
    which would make a shop across town look like the nearest one. A listing far from the middle of its postcode is suspect,
    but postcodes at the edge of a city are wide and shops mistype them, so it stays if its surroundings agree with it."""
    by_code, by_point = collections.defaultdict(list), collections.defaultdict(collections.Counter)
    code = lambda r: re.sub(r'\s', '', r[10] or '')
    point = lambda r: (round(r[8], 4), round(r[9], 4))
    for r in rows:
        if code(r):
            by_code[code(r)].append((r[8], r[9]))
        by_point[point(r)][code(r)] += 1
    area = {}
    for k, v in by_code.items():
        if len(v) >= 20:
            mid = statistics.median(p[0] for p in v), statistics.median(p[1] for p in v)
            area[k] = mid, min(6, max(2, 3 * statistics.median(places._km(mid, p) for p in v)))
    astray = [code(r) in area and places._km(area[code(r)][0], (r[8], r[9])) > area[code(r)][1] for r in rows]
    agrees = _surroundings(rows, code, point) if any(astray) else None
    out = []
    for r, far in zip(rows, astray):
        here = by_point[point(r)]
        if sum(here.values()) >= 8 and len(here) >= 4 and here.most_common(1)[0][1] < 0.6 * sum(here.values()):
            continue  # a dumping spot, not a shopping mall: listings at one point that belong to many postcodes
        if not far or agrees(r):
            out.append(r)
    return out


def _surroundings(rows, code, point):
    """A test for one listing: do others around it share its postcode, or does its address name a locality that is here?
    Listings at one point count once, so a pile of badly placed ones cannot vouch for each other."""
    cell = lambda p: (int(p[0] / .015), int(p[1] / .015))  # about 1.6 km
    words = lambda r: {w for w in places.toks(r[5] or '') if len(w) >= 5 and w.isalpha()}
    codes, coded, names, total, spots = (collections.Counter() for _ in range(5))
    for k, c in {(code(r), point(r)) for r in rows if code(r)}:
        codes[k, cell(c)] += 1
        coded[cell(c)] += 1
    for w, c in {(w, point(r)) for r in rows for w in words(r)}:
        names[w, cell(c)] += 1
        total[w] += 1

    spots.update(cell(c) for c in {point(r) for r in rows})
    every = sum(spots.values())

    def agrees(r):
        y, x = cell(point(r))
        near = [(y + i, x + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        same = sum(codes[code(r), c] for c in near)
        if same > 3 and same >= .05 * sum(coded[c] for c in near):
            return True
        usual = sum(spots[c] for c in near) / every  # how much of everything is here, so that busy centres prove nothing
        shares = [sum(names[w, c] for c in near) / total[w] for w in words(r) if total[w] >= 5]
        return any(s >= .5 or s >= .3 and s >= 10 * usual for s in shares)
    return agrees


def store(rows, lat, lon):
    """rows: (id, name, brand, category, confidence, address, locality, phone, lat, lon, postcode)"""
    rows = well_placed(rows)
    with closing(_conn()) as c, c:
        if c.execute('select count(*) from p').fetchone()[0] > MAX_ROWS:
            _clear(c)
            _add_extra(c)
        have = {g for g, in c.execute('select gid from p where lat between ? and ? and lon between ? and ?',
                                      (lat - HALF - .01, lat + HALF + .01, lon - HALF - .01, lon + HALF + .01))}
        n = c.execute('select max(0, coalesce(max(id),0)) from p').fetchone()[0]
        words, ps, fs, seen = set(), [], [], {}
        for gid, name, brand, cat, cf, addr, loc, ph, la, lo, _ in rows:
            if gid in have or not name or cat == 'airport':  # airports here are mostly check-ins made elsewhere
                continue
            name, _, rest = name.partition('|')  # "Domino's Pizza | Magadi Road, Bangalore"
            name = name.strip()[:120]
            if name not in seen:
                ts = places.toks(name)
                seen[name] = (ts, _skeleton(' '.join(ts)))
                words.update(ts)
            ts, sk = seen[name]
            if not ts:
                continue
            n += 1
            where = ', '.join(dict.fromkeys(x.strip() for x in (addr or rest, loc or '') if x and x.strip()))
            ps.append((n, gid, name, where[:160], ph or '', _kind(cat), int(bool(brand)), cf, la, lo, sk))
            fs.append((n, ' '.join(ts + (places.toks(brand) if brand else []) + (cat or '').split('_'))))
        c.executemany('insert or ignore into p values(?,?,?,?,?,?,?,?,?,?,?)', ps)
        c.executemany('insert into f(rowid, words) values(?,?)', fs)
        c.executemany('insert or ignore into words values(?,?)', [(w, _skeleton(w)) for w in words if len(w) > 2])
        c.execute('insert into areas values(?,?,?)', (lat, lon, int(time.time())))
    return len(ps)


def _fetch(source, lat, lon):
    """Runs in its own process, so its memory is returned afterwards."""
    import duckdb
    with duckdb.connect() as d:
        d.execute("install httpfs; load httpfs; set s3_region='us-west-2'; set enable_progress_bar=false; set memory_limit='250MB'; set threads=2")
        rows = d.execute(f"""select id, names.primary, brand.names.primary, basic_category, confidence, addresses[1].freeform, addresses[1].locality,
            phones[1], bbox.ymin, bbox.xmin, addresses[1].postcode from read_parquet('{source}')
            where bbox.xmin between ? and ? and bbox.ymin between ? and ? and confidence >= 0.2
            and coalesce(operating_status, 'open') <> 'permanently_closed'""", [lon - HALF, lon + HALF, lat - HALF, lat + HALF]).fetchall()
    return store(rows, lat, lon)


def ready(lat, lon):
    """True if everything within KEEP_KM of here is in the index."""
    if not enabled():
        return False
    m = HALF - KEEP_KM / 111.2
    k = HALF - KEEP_KM / 111.2 / max(.2, math.cos(math.radians(lat)))
    with closing(_conn()) as c:
        return bool(c.execute('select 1 from areas where abs(lat-?)<=? and abs(lon-?)<=? and ts>?',
                              (lat, m, lon, max(k, .02), int(time.time()) - KEEP_DAYS * 86400)).fetchone())


_busy, _failed = {}, {}


async def _source(lat, lon):
    """The newest release, and within it the one file that covers this area (reading all of them takes twice as long)."""
    async with httpx.AsyncClient(timeout=15) as h:
        links = (await h.get(CATALOG)).json()['links']
        release = max(m[1] for x in links if (m := re.search(r'/(\d{4}-\d\d-\d\d\.\d+)/', x.get('href', ''))))
        everything = f's3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*'
        try:
            base = f'{CATALOG.rsplit("/", 1)[0]}/{release}/places/place/collection.json'
            items = [urljoin(base, x['href']) for x in (await h.get(base)).json()['links'] if x['rel'] == 'item']
            got = [r.json() for r in await asyncio.gather(*(h.get(u) for u in items))]
            hit = [i for i in got if i['bbox'][0] <= lon + HALF and i['bbox'][2] >= lon - HALF and i['bbox'][1] <= lat + HALF and i['bbox'][3] >= lat - HALF]
            name = hit[0]['assets']['aws']['href'].rsplit('/', 1)[1]
            return everything[:-1] + name if len(hit) == 1 and re.fullmatch(r'[\w.-]+\.parquet', name) else everything
        except Exception:
            return everything


async def _load(lat, lon):
    source = await _source(lat, lon)
    pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context('spawn'))
    try:
        return await asyncio.get_running_loop().run_in_executor(pool, _fetch, source, lat, lon)
    finally:
        pool.shutdown(wait=False)


async def ensure(lat, lon, wait=25):
    """Load the area if needed. Returns True once it can be searched."""
    if not enabled():
        return False
    if ready(lat, lon):
        return True
    key = (round(lat / .05) * .05, round(lon / .05) * .05)
    if time.time() < _failed.get(key, 0) or len(_busy) >= 2 and key not in _busy:
        return False
    if key not in _busy:
        _busy[key] = asyncio.ensure_future(_load(*key))
        _busy[key].add_done_callback(lambda t: (_busy.pop(key, None), t.cancelled() or t.exception() and _failed.update({key: time.time() + 120})))
    try:
        await asyncio.wait_for(asyncio.shield(_busy[key]), wait)
    except Exception:
        return False
    return ready(lat, lon)


COLS = 'p.name, p.addr, p.ph, p.kind, p.brand, p.cf, p.lat, p.lon'


def _row(r):
    addr = r[1] if r[5] >= KNOWN else 'Unconfirmed listing' + (r[1] and ' · ' + r[1])
    return {'name': r[0], 'addr': addr, 'ph': r[2], 'kind': r[3], 'importance': r[5] + .5 * r[4], 'cf': r[5], 'lat': r[6], 'lon': r[7],
            'oh': None, 'text': r[1], 'road': False, 'index': True}


def _near(c, source, where, args, lat, lon, km, limit, unsure=False):
    dy, k = km / 111.2, math.cos(math.radians(lat))
    return [_row(r) for r in c.execute(
        f'select {COLS} from {source} where {where} and p.cf{"<" if unsure else ">="}{KNOWN} and p.lat between ? and ? and p.lon between ? and ? '
        'order by (p.lat-?)*(p.lat-?)+(p.lon-?)*(p.lon-?)*? limit ?',
        (*args, lat - dy, lat + dy, lon - dy / k, lon + dy / k, lat, lat, lon, lon, k * k, limit))]


def _match(c, ts, lat, lon, km, limit, typing=False, unsure=False):
    ts = [t for t in ts if t.isalnum()]
    if not ts:
        return []
    q = ' '.join(f'"{t}"' for t in ts) + ('*' if typing or len(ts[-1]) > 3 else '')
    return _near(c, 'f join p on p.id=f.rowid', 'f match ?', (q,), lat, lon, km, limit, unsure)


def _spelled(c, t):
    """Words in the index close to a word that is not in it: "apolo" -> apollo."""
    from .finder import _sim
    if t.isdigit() or len(t) < 4:
        return [t]
    near = {w for w, in c.execute('select word from words where word glob ? or skel=? limit 4000', (t[:2] + '*', _skeleton(t)))}
    best = sorted(((_sim(t, w), w) for w in near), reverse=True)[:4]
    return [t] + [w for s, w in best if s >= .76 and w != t]


def search(text, lat, lon, km=15, limit=120, typing=False):
    """Places whose name fits the text, nearest first, unscored."""
    ts = places.toks(expand(text))
    with closing(_conn()) as c:
        out = _match(c, ts, lat, lon, km, limit, typing)
        if len(ts) > 1:
            out += _match(c, [''.join(ts)], lat, lon, km, 30, typing)  # "star bucks"
        far = min((places._km((lat, lon), (o['lat'], o['lon'])) for o in out), default=km)
        if far > 3:  # an uncertain listing close by is worth showing before a confirmed one across town
            out += _match(c, ts, lat, lon, min(km, far), 20, typing, unsure=True)
        if len(out) < 5:
            opts = [_spelled(c, t) for t in ts]
            for i, o in enumerate(opts):
                for w in o[1:5]:
                    out += _match(c, [*(x[0] for x in opts[:i]), w, *(x[0] for x in opts[i + 1:])], lat, lon, km, 40, typing)
    return out


def alike(text, lat, lon, km=15, most=3, each=4, typing=False):
    """[(name, its nearest places)] for names that sound like the text or that it may be the start of."""
    text = ' '.join(places.toks(text))
    names, sk = [], _skeleton(text)
    if typing:
        names += form_starting(text)
    names += sounds_like(text)
    out, seen = [], set()
    with closing(_conn()) as c:
        heard = _near(c, 'p', 'p.skel=?', (sk,), lat, lon, km, 60) if len(sk) >= 3 and len(text) >= 4 else []
        count = {}
        for h in heard:
            count[h['name']] = count.get(h['name'], 0) + 1 + h['cf']
        names += sorted(count, key=lambda n: -count[n])[:3]
        for name in names:
            key = ' '.join(places.toks(name))
            if key in seen or len(out) >= most:
                continue
            seen.add(key)
            found = [x for x in _match(c, places.toks(name), lat, lon, km, 60) if places.toks(x['name'])[:1] == places.toks(name)[:1] and x['cf'] >= .55]
            if found:
                out.append((name, distinct(found)[:each]))
    return out


def distinct(rows):
    """The same shop is often listed twice, a few metres apart."""
    res = []
    for r in rows:
        a = set(places.toks(r['name']))
        if not any(places._km((r['lat'], r['lon']), (o['lat'], o['lon'])) < .12 and (a <= set(places.toks(o['name'])) or a >= set(places.toks(o['name'])))
                   for o in res):
            res.append(r)
    return res


def of_kind(kinds, lat, lon, km=5, limit=40):
    with closing(_conn()) as c:
        rows = _near(c, 'p', f"p.kind in ({','.join('?' * len(kinds))}) and p.cf>=0.6", tuple(kinds), lat, lon, km, limit)
    return distinct(rows)
