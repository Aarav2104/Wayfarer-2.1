"""The place index: complete, instant, nearest first, and not fooled by badly placed listings. No network."""
import asyncio, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from fastapi.testclient import TestClient
from app import finder, localindex, main, nlp, places

HERE = (12.97, 77.59)


def row(name, km, cat='fast_food_restaurant', brand=None, cf=.95, code='560001', east=0, addr=''):
    return (f'{name}{km}{east}{code}', name, brand, cat, cf, addr, 'Bengaluru', None, HERE[0] + km / 111.2, HERE[1] + east / 108.4, code)


@pytest.fixture
def index(monkeypatch, tmp_path):
    monkeypatch.setenv('WAYFARER_PLACES', str(tmp_path / 'p.db'))
    localindex.store([
        row("McDonald's", 8.5, brand="McDonald's"), row("McDonald's", 1.4, brand="McDonald's"), row("McDonald's", .6, brand="McDonald's"),
        row('MAC Cosmetics', .5, 'personal_care_and_beauty_store'), row("Domino's Pizza | Magadi Road", 2, 'restaurant'),
        row('Apollo Pharmacy', .9, 'pharmacy_and_drug_store'), row('Green Apple Medicals', .3, 'pharmacy_and_drug_store'),
        row('HDFC Bank', .7, 'bank_or_credit_union'), row('HDFC Bank ATM', .2, 'atm'), row('Shree Lakshmi Stores', .4, 'shopping'),
        row('Hotel Near Cubbon Park', .1, 'hotel')], *HERE)
    finder._cache.clear(); main.HITS.clear()
    async def none(*a, **k): return []
    for n in ('_photon', '_nominatim', '_overpass', '_photon_near'):
        monkeypatch.setattr(places, n, none)
    return lambda q: names(q)


def names(q):
    t = nlp.parse_rules(q)[0]
    return [(c['name'], c['km']) for c in asyncio.run(finder.suggest(t['place'], *HERE, t['f']))]


@pytest.mark.parametrize('typed', ['mcd', 'mac d', 'Magdi', 'mugdi', 'mcdon', 'can you find macd for me'])
def test_suggests_every_mcdonalds_nearest_first(index, typed):
    got = [km for n, km in index(typed) if n == "McDonald's"]
    assert got[:2] == [.6, 1.4] and index(typed)[0][0] == "McDonald's"


def test_unfinished_words_and_typos(index):
    assert {n for n, _ in index('mac')} >= {"McDonald's", 'MAC Cosmetics'}
    assert index('apolo pharmacy')[0][0] == 'Apollo Pharmacy'
    assert index('lakshmi st')[0][0] == 'Shree Lakshmi Stores'
    assert index('domin')[0][0] == "Domino's Pizza"


def test_kind_of_place(index):
    assert [n for n, _ in index('buy medicines')] == ['Green Apple Medicals', 'Apollo Pharmacy']


def test_search_uses_the_nearest_branch_never_the_far_one(index):
    r = asyncio.run(finder.find("McDonald's", None, None, *HERE, 4000))
    assert r['sure'] and r['branches'] == 1 and abs(r['cands'][0]['lat'] - HERE[0] - .6 / 111.2) < 1e-6
    assert asyncio.run(finder.find('HDFC bank', None, ['amenity=bank'], *HERE, 4000))['cands'][0]['name'] == 'HDFC Bank'


def test_misheard_word_offers_several_branches(index):
    r = asyncio.run(finder.find('Mugdi', None, None, *HERE, 4000))
    assert not r['sure'] and [c['name'] for c in r['cands'][:2]] == ["McDonald's"] * 2 and "McDonald's?" in r['note']


def test_shop_put_in_the_wrong_part_of_town_is_dropped():
    there = [row(f'Shop {i}', 9 + i / 100, code='560037') for i in range(25)]
    wrong, right = row('Apollo Pharmacy', 0, code='560037'), row('Apollo Pharmacy', 9.1, code='560037')
    kept = localindex.well_placed(there + [wrong, right])
    assert right in kept and wrong not in kept


def test_listings_dumped_on_the_city_centre_are_dropped_but_a_mall_is_kept():
    dump = [row(f'Lost {i}', 1, code=f'5600{i % 7:02}') for i in range(20)] + [row("McDonald's", 1, code='')]
    mall = [row(f'Mall shop {i}', 3, code='560050') for i in range(20)]
    assert localindex.well_placed(dump + mall) == mall


def test_suggest_endpoint_handles_a_list_of_errands(index):
    with TestClient(main.app) as c:
        r = c.post('/api/suggest', json={'q': 'bank before 2 pm, mac d', 'lat': HERE[0], 'lon': HERE[1]}).json()
        assert r['head'] == 'bank before 2 pm' and r['items'][0]['name'] == "McDonald's"
        assert c.post('/api/suggest', json={'q': 'mac d', 'lat': 28.6, 'lon': 77.2}).json() == {'items': []}


def use_extra(monkeypatch, tmp_path, *items):
    f = tmp_path / 'extra.json'
    f.write_text(json.dumps([{'address': 'Checked by hand', 'lon': HERE[1], **x} for x in items]))
    monkeypatch.setattr(localindex, 'EXTRA', f)
    localindex._synced.clear()


def test_checked_places_fill_gaps_in_the_open_data(index, monkeypatch, tmp_path):
    use_extra(monkeypatch, tmp_path, {'name': "McDonald's", 'brand': "McDonald's", 'category': 'fast_food_restaurant', 'lat': HERE[0] - .2 / 111.2})
    for typed in ('mcd', 'magdi', 'can you find MACD for me'):
        assert index(typed)[:2] == [("McDonald's", .2), ("McDonald's", .6)]


def test_a_corrected_checked_place_replaces_the_old_one(index, monkeypatch, tmp_path):
    for lat in (12.98, 12.99):
        use_extra(monkeypatch, tmp_path, {'name': 'Zed Bakery', 'category': 'bakery', 'lat': lat})
        assert [round(c['lat'], 3) for c in localindex.search('zed bakery', *HERE)] == [lat]


def test_a_shop_in_both_lists_is_shown_once(index, monkeypatch, tmp_path):
    use_extra(monkeypatch, tmp_path, {'name': 'HDFC Bank', 'category': 'bank_or_credit_union', 'lat': HERE[0] + .72 / 111.2})
    assert [n for n, _ in index('hdfc bank')].count('HDFC Bank') == 1


def test_real_shops_at_the_edge_of_a_wide_postcode_are_kept():
    def at(name, km, code, addr, east=0):
        return row(name, km, code=code, addr=addr, east=east)
    town = [at(f'Town {i}', i / 10, '560049', 'Virgonagar Post') for i in range(40)]
    edge = [at(f'Edge {i}', 12 + i / 10, '560049', 'City Mall, Lakeside') for i in range(6)]
    other = [at(f'Far {i}', -14 + i / 10, '560051', 'Vasanth Nagar') for i in range(30)]
    mistyped = at('KFC', 12.2, '560051', 'Mill Cross, Lakeside', .5)
    misplaced = at('Pizza Hut', 12.3, '560051', 'Vasanth Nagar', .7)
    kept = {r[1] for r in localindex.well_placed(town + edge + other + [mistyped, misplaced])}
    assert 'KFC' in kept and 'Edge 3' in kept and 'Pizza Hut' not in kept


def test_an_index_saved_under_older_rules_is_loaded_again(index):
    assert localindex.ready(*HERE)
    with localindex.closing(localindex._conn()) as c, c:
        c.execute('pragma user_version=1')
    localindex._synced.clear()
    assert not localindex.ready(*HERE) and not localindex.search('hdfc bank', *HERE)


def test_uncertain_listings_are_labelled_and_never_beat_confirmed_ones(index):
    localindex.store([row("Girja's Kitchen", 1, 'restaurant', cf=.3, addr='Phase 1 Road'), row('HDFC Bank', .1, 'bank_or_credit_union', cf=.25)], *HERE)
    got = asyncio.run(finder.suggest("girja's kitchen", *HERE))
    assert got[0]['name'] == "Girja's Kitchen" and got[0]['addr'].startswith('Unconfirmed listing · Phase 1 Road')
    assert asyncio.run(finder.suggest('hdfc bank', *HERE))[0]['km'] == .7
    localindex.store([row('Lakme Salon', 9, 'hair_salon'), row('Lakme Salon for Him and Her in Mill Cross', .5, 'hair_salon', cf=.3),
                      row('Lokum', 4, 'restaurant')], *HERE)
    got = asyncio.run(finder.suggest('lakme salon', *HERE))
    assert [c['km'] for c in got] == [.5, 9] and got[0]['addr'].startswith('Unconfirmed')
    r = asyncio.run(finder.find("Girja's Kitchen", None, None, *HERE, 4000))
    assert not r['sure'] and 'not sure' in r['note']


def test_a_fetched_file_is_indexed_in_batches(index, tmp_path, monkeypatch):
    monkeypatch.setattr(localindex, '_expendable', lambda: None)
    f = str(tmp_path / 'r.db')
    with localindex.closing(localindex.sqlite3.connect(f)) as c, c:
        c.execute('create table r(id, name, brand, cat, cf, addr, loc, ph, lat, lon, code)')
        c.executemany('insert into r values(?,?,?,?,?,?,?,?,?,?,?)', [row(f'Corner Shop {chr(97 + n % 26)}{chr(97 + n // 26 % 26)}', n / 1000) for n in range(5200)])
    assert localindex._index(f, *HERE) == 5200
    assert localindex.search('corner shop ab', *HERE)[0]['name'] == 'Corner Shop ab'


def test_a_small_area_is_still_checked_against_the_wider_one(index, monkeypatch):
    monkeypatch.setattr(localindex, 'HALF', .08)
    centre = [row(f'Centre {i}', i / 20, code='560002', addr='Church Street') for i in range(40)]
    suburb = [row(f'Suburb {i}', 13 + i / 20, code='560066', addr='Whitefield') for i in range(40)]
    localindex.store(centre + suburb + [row('Dosa Corner', 1, code='560066', addr='Whitefield')], *HERE)
    assert not localindex.search('dosa corner', *HERE)  # it belongs to the suburb
    assert localindex.search('centre 5', *HERE) and not localindex.search('suburb 5', *HERE)  # the suburb itself is not saved
