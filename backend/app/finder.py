"""Find the place a person named. Several free sources are asked at once, then every candidate is scored
the same way: how well the words match (typos and initials allowed), then how near it is.
`sure` is False when the best match is doubtful, so the app can ask instead of guessing."""
import asyncio, math, time
from difflib import SequenceMatcher
from . import places
from .aliases import expand, sounds_like

LOCAL_KM, FAR_KM = 25, 400
# Words that say what kind of place it is, not which one. They count less than the name itself.
GENERIC = set('''bank atm pharmacy medical medicals medicine medicines chemist hospital clinic doctor store stores shop
supermarket grocery groceries market post office petrol fuel pump bakery sweets railway train metro bus station stop stand
airport park garden restaurant cafe coffee hotel temple mosque masjid church mall gym police school college university
library cinema theatre salon road street st main cross nearest near branch junction central terminus
tower block gate building wing phase sector hostel apartment apartments flat floor house villa t b place food'''.split())
ROAD = {'road', 'street', 'rd', 'marg', 'cross', 'main', 'lane', 'highway', 'flyover'}
SAME = [{'st', 'saint'}, {'station', 'junction', 'jn', 'terminus', 'stn'}, {'mosque', 'masjid'}, {'centre', 'center'}, {'railway', 'train'},
        {'tower', 't'}, {'block', 'blk', 'b'}, {'building', 'bldg'}]
NUMBERED_KM = 2  # "tower 12" means the one around here, not one in another part of the city
_cache = {}


def distinctive(ts):
    return [t for t in ts if t not in GENERIC]


def numbered(ts):
    """Tower 12, Block B 4, Gate 3: a number and otherwise only words for a kind of building."""
    return any(t.isdigit() for t in ts) and not [t for t in distinctive(ts) if not t.isdigit()]


def _sim(a, b):
    if a == b:
        return 1.0
    if a.isdigit() or b.isdigit():
        return 0.0
    if any(a in g and b in g for g in SAME):
        return 0.95
    if len(a) >= 4 and b.startswith(a) or len(b) >= 4 and a.startswith(b):
        return 0.9
    if min(len(a), len(b)) >= 4:
        r = SequenceMatcher(None, a, b).ratio()
        if r >= 0.8:
            return r * 0.95
    return 0.0


def match(ts, name, text='', kind=''):
    """(share of the wanted words found, share of the place's name that was wanted), both 0 to 1."""
    nw, tw, kw = places.toks(name), places.toks(text), places.toks(kind.replace('=', ' ').replace('_', ' '))
    if not ts or not nw:
        return 0.0, 0.0
    if any(t.isdigit() and t not in nw and t not in tw for t in ts):
        return 0.0, 0.0  # tower 14 is never an answer to tower 12
    initials = ''.join(w[0] for w in nw)
    got = total = 0.0
    used = set()
    for t in ts:
        w = 0.35 if t in GENERIC and distinctive(ts) else 1.0
        s, i = max((_sim(t, x), -i) for i, x in enumerate(nw))
        if s:
            used.add(-i)
        elif len(t) >= 3 and initials.startswith(t):  # SBI, CMC
            s = 0.95
            used.update(range(len(t)))
        else:
            # What kind of place it is (from its map tag) is good evidence; a word found only in the address is weak.
            s = max(0.9 * max((_sim(t, x) for x in kw), default=0.0) if t in GENERIC else 0.0,
                    0.5 * max((_sim(t, x) for x in tw), default=0.0))
        got, total = got + w * s, total + w
    joined, wanted = ''.join(nw), ''.join(ts)
    recall = 1.0 if len(wanted) >= 5 and wanted in joined and not any(c.isdigit() for c in wanted) else got / total  # "chinna swamy" = "chinnaswamy"
    return recall, len(used) / len(nw)


def _best_match(ts, c):
    """The place may be known by several names (old name, short name, brand)."""
    return max(match(ts, n, c.get('text', ''), c.get('kind', '')) for n in [c['name'], *c.get('alts', ())])


def rank(ts, cands, origin, near=False, filters=None, area=()):
    """Score, merge duplicates of the same place, best first. Drops anything that does not match the name."""
    wants_road = bool(ROAD & set(ts))
    out = []
    for c in cands:
        rec, prec = _best_match(ts, c)
        d = places._km(origin, (c['lat'], c['lon']))
        if rec < 0.5 or d > FAR_KM:
            continue
        sc = 0.8 * rec + 0.2 * prec - (0.14 if near else 0.08) * math.log2(1 + d) + 0.1 * c.get('importance', 0)
        kind = c.get('kind', '')
        if c.get('road') and not wants_road:
            sc -= 0.3
        if kind == 'amenity=atm' and 'atm' not in ts or kind.endswith(('=parking', '=bicycle_rental', '=motorcycle_parking')):
            sc -= 0.25  # not the place itself
        elif filters and kind not in filters:
            sc -= 0.1
        if area:
            sc += 0.4 * match(area, c['name'], c.get('text', ''))[0]
        out.append({**c, 'match': round(rec, 2), 'cover': prec, 'km': round(d, 2), 'score': sc})
    res = []
    for c in sorted(out, key=lambda c: -c['score']):
        key = places.toks(c['name'])
        twin = next((r for r in res if places.toks(r['name']) == key
                     and places._km((r['lat'], r['lon']), (c['lat'], c['lon'])) < 0.3), None)
        if twin:  # the same place from another source: fill in what is missing
            for k in ('oh', 'ph', 'addr', 'kind'):
                twin[k] = twin.get(k) or c.get(k)
        else:
            res.append(c)
    return res


def is_sure(res, limit=LOCAL_KM):
    # `cover` guards against a short query matching a long, different name (SBH and SBH Mutual Fund Office).
    if not res or res[0]['match'] < 0.8 or res[0]['cover'] < 0.4 or res[0]['km'] > limit:
        return False
    if res[0]['match'] >= 0.95 and res[0]['cover'] >= 0.99:  # exactly the name they gave
        return True
    first = places.toks(res[0]['name'])
    # Part of the same grounds with a longer name (a blood bank in the hospital) is not a real alternative.
    rivals = [r for r in res[1:] if places.toks(r['name']) != first and not (r['cover'] < res[0]['cover']
              and places._km((r['lat'], r['lon']), (res[0]['lat'], res[0]['lon'])) < 0.5)]
    return not rivals or res[0]['score'] - rivals[0]['score'] > 0.04


async def _gather(jobs, seconds=9, enough=None, must=0):
    """Ask all sources at once. The first `must` jobs are always waited for, because they know what is nearest.
    After 4 seconds, stop waiting for the others if `enough` says we can answer already."""
    began = time.time()
    tasks = [asyncio.ensure_future(j) for j in jobs]

    def results():
        return [c for t in tasks if t.done() and not t.cancelled() and not t.exception() for c in t.result()]
    await asyncio.wait(tasks, timeout=min(4, seconds))
    if must:
        await asyncio.wait(tasks[:must], timeout=max(0, seconds - (time.time() - began)))
    late = [t for t in tasks if not t.done()]
    if late and not (enough and enough(results())):
        await asyncio.wait(late, timeout=max(0, seconds - (time.time() - began)))
    found, failed = results(), all(not t.done() or t.exception() for t in tasks)
    # True if none of the sources that look close by has answered (the first job is the wide search)
    partial = must > 1 and all(not t.done() or t.exception() for t in tasks[1:must])
    late = [t for t in tasks if not t.done()]
    for t in late:
        t.cancel()
    await asyncio.gather(*late, return_exceptions=True)
    return found, failed, partial


async def _area(area, lat, lon):
    """Centre of a named area or road near the user, or None."""
    ts = places.toks(area)
    def good(cands):  # a road or area of that name beats a shop that has the name in it
        return [c for c in rank(ts, [{**c, 'road': False} for c in cands], (lat, lon)) if match(ts, c['name'])[0] >= 0.8]
    cands, *_ = await _gather([places._photon(area, lat, lon, LOCAL_KM), places._nominatim(area, lat, lon, True)], 6, good)
    res = good(cands)
    return (res[0]['lat'], res[0]['lon']) if res else None


NEAR_KINDS = ['amenity=restaurant', 'amenity=fast_food', 'amenity=cafe', 'shop=supermarket', 'shop=mall', 'shop=clothes', 'shop=electronics']


async def _alike(heard, lat, lon):
    """Places that sound like a word that matched nothing: the nearest one of each name, best guess first."""
    try:
        around = await asyncio.wait_for(places.by_category(NEAR_KINDS, lat, lon, 3000), 5)
    except Exception:
        around = []
    out = []
    for name in sounds_like(heard, {c['name'] for c in around}):
        here = [c for c in around if c['name'] == name]
        if not here:
            got, *_ = await _gather([places._nominatim(name, lat, lon, True, 10), places._photon(name, lat, lon, 10)], 5)
            here = [c for c in rank(places.toks(name), got, (lat, lon), True) if c['match'] >= 0.8]
        best = min(here, key=lambda c: places._km((lat, lon), (c['lat'], c['lon'])), default=None)
        if best:
            out.append({**best, 'match': 0.7, 'km': round(places._km((lat, lon), (best['lat'], best['lon'])), 2), 'alike': name})
    return out


async def find(place, area, filters, lat, lon, radius, near=False, hints=None):
    """Returns {cands, sure, note}. `hints` is an optional async function giving other spellings of the query."""
    key = (place, area, tuple(filters or ()), round(lat, 3), round(lon, 3), radius, near)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    typed = f'{place}, {area}' if area else place
    place = expand(place)
    if numbered(places.toks(place)):  # "T12" and "12th tower" are written "Tower 12" on maps
        ws = ['tower' if w == 't' else w for w in places.toks(place)]
        place = ' '.join([w for w in ws if not w.isdigit()] + [w for w in ws if w.isdigit()])
    centre = await _area(area, lat, lon) if area else None
    query = place if centre or not area else f'{place} {area}'
    ts, (la, lo) = places.toks(place), centre or (lat, lon)
    unplaced = places.toks(area) if area and not centre else ()  # area not on the map: look for it in addresses
    full = f'{place}, {area}' if area else place
    jobs = [places._photon(query, la, lo, LOCAL_KM), places._photon(place, la, lo, 5),
            places._nominatim(place, la, lo, True, NUMBERED_KM if numbered(ts) else 5)]
    if filters:
        jobs.append(places._photon(place, la, lo, 5, filters))
    limit = NUMBERED_KM if numbered(ts) and not area else LOCAL_KM
    if limit == NUMBERED_KM:
        near = True
        jobs.append(places._photon(place, la, lo, NUMBERED_KM))
    must = len(jobs)
    jobs += [places._nominatim(full, lat, lon, True), places._overpass_named(distinctive(ts) or ts, la, lo, 5000 if centre else 15000)]
    if filters:
        jobs.append(places.by_category(filters, la, lo, radius))
    alike = []
    cands, failed, partial = await _gather(jobs, must=must, enough=lambda cs: is_sure(rank(ts, cs, (la, lo), near, filters, unplaced), limit))
    res = rank(ts, cands, (la, lo), near, filters, unplaced)
    if not res or res[0]['match'] < 0.8:  # nothing convincing nearby: other spellings, then farther away
        extra = [places._nominatim(full, lat, lon, False), places._photon(query, lat, lon, None)]
        extra += [places._photon(h, la, lo, LOCAL_KM) for h in (await hints(full) if hints else [])]
        # The word may have been misheard or misspelled, so look for names that sound like it at the same time.
        heard = ' '.join(distinctive(ts))
        guess = asyncio.ensure_future(_alike(heard, la, lo)) if heard and not numbered(ts) else None
        more, failed2, _ = await _gather(extra)
        failed = failed and failed2
        res = rank(ts, cands + more, (la, lo), near, filters, unplaced)
        good = [r for r in res if r['match'] >= 0.8]
        res = good or [r for r in res if r['km'] <= LOCAL_KM]
        if guess:
            try:
                alike = await asyncio.wait_for(guess, 10)
            except Exception:
                alike = []
    if res and res[0]['match'] >= 0.8 and res[0]['km'] <= limit:
        alike = []
    if failed and not alike:
        raise RuntimeError('all place sources failed')
    in_address = res and all(max((_sim(t, w) for w in places.toks(res[0].get('text', ''))), default=0) >= 0.9 for t in unplaced)
    sure = bool(is_sure(res, limit) and in_address and not alike)
    note = None
    # Without the source that knows what is nearest, a shop some way off may not be the closest branch.
    doubt = partial and sure and res[0]['km'] > 1 and res[0].get('kind', '').startswith(('shop=', 'amenity='))
    sure = sure and not doubt
    if alike:
        names = {places.norm(c['name']) for c in alike}
        res = alike + [r for r in res if places.norm(r['name']) not in names]
        note = f'I could not find “{typed}” near you. Are you talking about ' + ' or '.join(c['alike'] for c in alike) + '?'
    elif not res:
        note = f'Could not find “{typed}”. Check the spelling, add the area or city, or use “Set on map”.'
    elif res[0]['km'] > LOCAL_KM:
        note = f'Nothing called “{typed}” was found nearby. The closest match is {round(res[0]["km"])} km away.'
    elif res[0]['km'] > limit:
        note = f'No “{typed}” is marked on the map close to you. The nearest is {res[0]["km"]:.1f} km away. If you meant the one here, use “Set on map”.'
    elif doubt:
        note = f'Map search is only partly working right now, so there may be a closer “{typed}” than these.'
    elif not in_address:
        note = f'“{area}” was not found on the map, so please check which one you meant.'
    elif not sure:
        note = f'No exact match for “{typed}”. Did you mean one of these?' if res[0]['match'] < 0.8 else f'Several places match “{typed}”.'
    # Same-name branches (a chain) come first, so the planner may pick whichever fits the route.
    branches = 1
    if sure:
        first = places.toks(res[0]['name'])
        # Only shops and services have branches; a park and the metro stop named after it are different places.
        # Stay close to what was asked: "near me" and a named area leave the planner little freedom.
        reach = 0 if unplaced else 1.5 if centre else max(1 if near else 2.5, res[0]['km'] * 1.5)
        chain = res[0].get('kind', '').startswith(('shop=', 'amenity='))
        same = [r for r in res if r is res[0] or chain and places.toks(r['name']) == first and r['match'] >= 0.8
                and r.get('kind') == res[0]['kind'] and r['km'] <= reach][:8]
        res = same + [r for r in res if r not in same]
        branches = len(same)
    out = {'sure': sure, 'note': note, 'branches': branches, 'cands': [
        {k: c.get(k) for k in ('lat', 'lon', 'name', 'addr', 'oh', 'ph', 'match')} for c in res[:10]]}
    if not partial:
        _cache[key] = (time.time(), out)
    return out
