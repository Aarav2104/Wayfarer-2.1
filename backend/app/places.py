"""Free map data: Overpass (shops + opening hours), Nominatim (named search), OSRM table (travel times).
Results are cached for 10 minutes to stay inside the free fair-use limits."""
import asyncio, math, os, re, time
import httpx

UA = {'User-Agent': 'Wayfarer/2.1 (%s)' % os.getenv('WAYFARER_CONTACT', 'student project')}
OVERPASS = 'https://overpass-api.de/api/interpreter'
NOMINATIM = 'https://nominatim.openstreetmap.org/search'
_cache, _lock, _last = {}, asyncio.Lock(), [0.0]
FILTER = re.compile(r'^[a-z_]+=[a-z_]+$')


def _km(a, b):
    r = math.pi / 180
    x = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


_down = {}  # server -> time until which it is skipped


def _check(server):
    if time.time() < _down.get(server, 0):
        raise RuntimeError(f'{server} is unavailable')


async def _overpass(ql):
    """After a connection failure, skip Overpass for five minutes so that searches stay quick."""
    _check('overpass')
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=4), headers=UA) as c:
            r = await c.post(OVERPASS, data={'data': ql})
    except httpx.TransportError:
        _down['overpass'] = time.time() + 300
        raise
    r.raise_for_status()
    return [_osm(e) for e in r.json().get('elements', []) if _pos(e)[0] is not None]


async def _overpass_kind(f, lat, lon, radius):
    if not all(FILTER.match(x) for x in f):
        raise ValueError('bad filter')
    parts = ''.join('nwr["%s"="%s"](around:%d,%f,%f);' % (*x.split('='), int(radius), lat, lon) for x in f)
    return await _overpass(f'[out:json][timeout:15];({parts});out center tags 1500;')


async def by_category(f, lat, lon, radius):
    """Every place of the given kinds within the radius, nearest first."""
    key = (tuple(f), round(lat, 3), round(lon, 3), radius)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        res = await _overpass_kind(f, lat, lon, radius)
        keep = True
    except Exception:  # the others know the same places, but not their opening hours, so do not cache this
        keep = False
        try:
            res = await _photon_near(f, lat, lon, radius)
        except Exception:
            res = [c for c in await _nominatim(f[0].split('=')[1].replace('_', ' '), lat, lon, True, radius / 1000) if c['kind'] in f]
    res.sort(key=lambda c: _km((lat, lon), (c['lat'], c['lon'])))
    if keep:
        _cache[key] = (time.time(), res)
    return res


def _pos(e):
    c = e.get('center', {})
    return e.get('lat', c.get('lat')), e.get('lon', c.get('lon'))


def _osm(e):
    tg, (la, lo) = e.get('tags', {}), _pos(e)
    return {'lat': la, 'lon': lo, 'name': tg.get('name:en') or tg.get('name') or tg.get('brand') or '',
            'addr': tg.get('addr:street') or tg.get('addr:suburb') or '', 'oh': tg.get('opening_hours'),
            'ph': tg.get('phone') or tg.get('contact:phone') or '', 'road': 'highway' in tg and 'bus_stop' != tg['highway'],
            'kind': _kind(tg), 'alts': [n for k in ('name', 'alt_name', 'short_name', 'old_name', 'official_name', 'brand', 'operator', 'cuisine')
                                        for n in tg.get(k, '').split(';') if n],
            'text': ' '.join(tg.get(k, '') for k in ('addr:housename', 'addr:street', 'addr:suburb'))}


def _kind(tg):
    if tg.get('railway') == 'station' and tg.get('station') in ('subway', 'light_rail', 'monorail'):
        return 'railway=subway'
    return next((f'{k}={tg[k]}' for k in ('shop', 'amenity', 'railway', 'leisure', 'tourism', 'aeroway', 'public_transport',
                                          'office', 'historic', 'building', 'highway', 'place') if k in tg), '')


async def search(f, cat, lat, lon, radius):
    """Nearest places of a kind ("buy medicines"). Looks farther out if there are none close by."""
    for r in (radius, radius * 4):
        seen, res = set(), []
        for c in await by_category(f, lat, lon, r):
            if cat == 'Railway station' and c['kind'] == 'railway=subway':
                continue
            k = (c['name'], round(c['lat'], 3), round(c['lon'], 3))
            if k not in seen:
                seen.add(k)
                res.append({k: c[k] for k in ('lat', 'lon', 'addr', 'oh', 'ph')} | {'name': c['name'] or f'{cat} (unnamed)'})
        if res:
            break
    return res[:10]


async def osrm_table(pts, mode):
    """Minutes matrix from the free OSRM demo servers, or None if unavailable."""
    if len(pts) > 100:
        return None
    prof = 'routed-car' if mode == 'car' else 'routed-foot'
    coords = ';'.join(f'{lon},{lat}' for lat, lon in pts)
    try:
        async with httpx.AsyncClient(timeout=6, headers=UA) as c:
            j = (await c.get(f'https://routing.openstreetmap.de/{prof}/table/v1/driving/{coords}',
                             params={'annotations': 'duration'})).json()
        if j.get('code') != 'Ok':
            return None
        return [[None if x is None else math.ceil(x / 60) for x in row] for row in j['durations']]
    except Exception:
        return None


# ---------- sources for named places; finder.py scores what they return ----------
STOP = {'the', 'of', 'in', 'at', 'near', 'to', 'and', 'for', 'my', 'go', 'want', 'i', 'is'}


ORDINAL = re.compile(r'\b(\d+)(?:st|nd|rd|th)\b')
NUMBER = {w: str(i) for i, w in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen '
                                          'fifteen sixteen seventeen eighteen nineteen twenty'.split())}


def norm(s):
    return re.sub(r'[^\w ]|_', ' ', (s or '').lower().replace("'", '').replace('\u2019', '').replace('.', ''))


def toks(q):
    s = ORDINAL.sub(r'\1', norm(q))  # "12th tower" = "tower 12"
    s = re.sub(r'(?<=[^\W\d])(?=\d)|(?<=\d)(?=[^\W\d])', ' ', s)  # "T12" = "T 12"
    return [str(int(w)) if w.isdecimal() else NUMBER.get(w, w) for w in s.split() if w not in STOP]


async def _overpass_named(ts, lat, lon, radius):
    alt = '|'.join(t for t in ts if len(t) >= 3 and not t.isdigit())
    nums = [t for t in ts if t.isdigit()]
    if nums and not alt:  # "tower 12": everything close by with that number in its name
        alt, radius = f'(^|[^0-9]){nums[0]}([^0-9]|$)', min(radius, 3000)
    if not alt:
        return []
    near = f'(around:{int(radius)},{lat},{lon})'
    ql = (f'[out:json][timeout:15];(nwr["name"~"{alt}",i][!"highway"]{near};'
          f'nwr["alt_name"~"{alt}",i][!"highway"]{near};nwr["short_name"~"{alt}",i][!"highway"]{near};);out center tags 400;')
    return await _overpass(ql)


def _box(lat, lon, km):
    dy = km / 111
    dx = dy / max(0.2, math.cos(math.radians(lat)))
    return lon - dx, lat - dy, lon + dx, lat + dy


async def _nominatim(q, lat, lon, nearby_only, km=25):
    w, s, e, n = _box(lat, lon, km)
    async with _lock:  # policy: at most one request per second
        wait = _last[0] + 1.1 - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        _last[0] = time.time()
        async with httpx.AsyncClient(timeout=8, headers=UA) as c:
            r = await c.get(NOMINATIM, params={'format': 'jsonv2', 'limit': 40 if km < 25 else 10, 'q': q, 'accept-language': 'en',
                                               'viewbox': f'{w},{n},{e},{s}', 'bounded': int(nearby_only)})
    r.raise_for_status()
    out = []
    for x in r.json():
        dn = x.get('display_name', '')
        out.append({'lat': float(x['lat']), 'lon': float(x['lon']), 'name': x.get('name') or dn.split(',')[0],
                    'addr': ','.join(dn.split(',')[1:3]).strip(), 'oh': None, 'ph': '', 'text': dn,
                    'kind': f"{x.get('category')}={x.get('type')}", 'road': x.get('category') == 'highway', 'importance': float(x.get('importance') or 0)})
    return out


async def _photon(q, lat, lon, within_km, kinds=()):
    params = {'q': q, 'lat': lat, 'lon': lon, 'limit': 40 if within_km else 15, 'lang': 'en'}
    if within_km:
        params['bbox'] = '%f,%f,%f,%f' % _box(lat, lon, within_km)
    if kinds:
        params['osm_tag'] = [k.replace('=', ':') for k in kinds]
    return await _photon_get('api/', params)


async def _photon_near(kinds, lat, lon, radius):
    """Nearest places of the given kinds."""
    return await _photon_get('reverse', {'lat': lat, 'lon': lon, 'radius': max(1, round(radius / 1000)), 'limit': 40, 'lang': 'en',
                                         'osm_tag': [k.replace('=', ':') for k in kinds]})


async def _photon_get(path, params):
    _check('photon')
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), headers=UA) as c:
            r = await c.get('https://photon.komoot.io/' + path, params=params)
    except httpx.TransportError:
        _down['photon'] = time.time() + 300
        raise
    r.raise_for_status()
    out = []
    for f in r.json().get('features', []):
        p, (lo, la) = f.get('properties', {}), f['geometry']['coordinates']
        out.append({'lat': la, 'lon': lo, 'name': p.get('name') or ('' if path == 'reverse' else p.get('street') or 'Place'), 'oh': None, 'ph': '',
                    'addr': ', '.join(x for x in (p.get('street'), p.get('district') or p.get('city')) if x),
                    'text': ' '.join(str(p.get(k, '')) for k in ('street', 'locality', 'district', 'city', 'state')),
                    'kind': f"{p.get('osm_key')}={p.get('osm_value')}",
                    'road': p.get('osm_key') == 'highway' and p.get('osm_value') != 'bus_stop'})
    return out
