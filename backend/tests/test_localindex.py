"""The place index: complete, instant, nearest first, and not fooled by badly placed listings. No network."""
import asyncio, os, sys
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
