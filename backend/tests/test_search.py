"""Finding the place a person named: reading the sentence, ranking, and asking when unsure. No network."""
import asyncio, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from app import finder, nlp, places

HERE = (12.97, 77.59)


def P(name, km, kind='shop=yes', **k):
    return {'lat': HERE[0] + km / 111.2, 'lon': HERE[1], 'name': name, 'addr': '', 'oh': None, 'ph': '', 'kind': kind, **k}


@pytest.fixture
def find(monkeypatch):
    def run(near, place, area=None, filters=None, far=(), by_kind=()):
        finder._cache.clear()
        async def photon(q, la, lo, km, kinds=()): return list(near) if km else list(far)
        async def nomi(q, la, lo, bounded, km=25): return list(near) if bounded else list(far)
        async def named(*a): return []
        async def kinds(*a): return list(by_kind)
        for n, f in (('_photon', photon), ('_nominatim', nomi), ('_overpass_named', named), ('by_category', kinds)):
            monkeypatch.setattr(places, n, f)
        return asyncio.run(finder.find(place, area, filters, *HERE, 4000))
    return run


@pytest.mark.parametrize('text,place,area,near', [
    ('I just want to go to Starbucks near me', 'Starbucks', None, True),
    ('uh, take me to the nearest HDFC Bank', 'HDFC Bank', None, True),
    ('I want to go to Cubbon Park', 'Cubbon Park', None, False),
    ('buy medicines from Apollo Pharmacy', 'Apollo Pharmacy', None, False),
    ('Apollo Pharmacy in Indiranagar', 'Apollo Pharmacy', 'Indiranagar', False),
    ('State Bank of India on St Marks Road', 'State Bank of India', 'St Marks Road', False),
    ('buy medicines', None, None, False),
    ('go to the nearest pharmacy', None, None, True),
    ('go to the railway station', None, None, False),
])
def test_reads_the_place_out_of_a_sentence(text, place, area, near):
    u = nlp.understand(text)
    assert (u['place'], u['area'], u['near']) == (place, area, near)


def test_named_bank_beats_a_nearer_bank_and_its_atm(find):
    r = find([P('Yes Bank', .1, 'amenity=bank'), P('HDFC Bank', .2, 'amenity=atm'), P('HDFC Bank', .6, 'amenity=bank')], 'HDFC bank', filters=['amenity=bank'])
    assert r['sure'] and r['cands'][0]['name'] == 'HDFC Bank' and r['cands'][0]['lat'] > HERE[0] + .005 and r['branches'] == 1


def test_nearest_branch_first_and_planner_may_use_any_branch(find):
    r = find([P('Starbucks', .8), P('Starbucks', .4), P('Star Bazaar', .1)], 'Starbucks')
    assert r['branches'] == 2 and r['cands'][0]['lat'] < r['cands'][1]['lat']


@pytest.mark.parametrize('typed,name', [('apolo pharmacy', 'Apollo Pharmacy'), ('chinna swamy stadium', 'Chinnaswamy Stadium'),
                                        ('CMC hospital', 'Christian Medical College Hospital'), ('st marks cathedral', "Saint Mark's Cathedral"),
                                        ('SBI', 'State Bank of India')])
def test_typos_initials_and_spelling_variants(find, typed, name):
    r = find([P('Something Else', .1), P(name, 2, 'amenity=x')], typed)
    assert r['sure'] and r['cands'][0]['name'] == name


def test_junction_is_a_railway_station_but_its_parking_is_not(find):
    r = find([P('Katpadi Station Two Wheeler parking', 1.8, 'amenity=parking'), P('Katpadi Junction', 2, 'railway=station')], 'Katpadi railway station')
    assert r['sure'] and r['cands'][0]['name'] == 'Katpadi Junction'


def test_street_named_after_a_far_place_is_not_the_place(find):
    r = find([P('White Palace Hall', 11, text='Mysore Road')], 'Mysore Palace', far=[P('Mysore Palace', 126, 'tourism=attraction')])
    assert not r['sure'] and r['cands'][0]['name'] == 'Mysore Palace' and '126 km away' in r['note']


def test_asks_when_two_different_places_match_or_the_match_is_partial(find):
    assert not find([P('Sapna Book House', 1), P('Sapna Book Mart', 1.1)], 'Sapna Book')['sure']
    assert not find([P('SBH Mutual Fund Head Office', 1)], 'SBH')['sure']


def test_unknown_place_is_not_replaced_by_something_random(find):
    r = find([P('General Store', .1)], 'Zzyx Quorple Store')
    assert r['cands'] == [] and 'Could not find' in r['note']


def test_places_of_a_kind_still_work_when_overpass_is_down(monkeypatch):
    async def down(ql): raise RuntimeError
    async def near(kinds, la, lo, r): return [P('Far Pharmacy', 2, 'shop=chemist'), P('Near Pharmacy', 1, 'amenity=pharmacy')]
    monkeypatch.setattr(places, '_overpass', down); monkeypatch.setattr(places, '_photon_near', near)
    places._cache.clear()
    assert [c['name'] for c in asyncio.run(places.search(['amenity=pharmacy'], 'Pharmacy', *HERE, 4000))] == ['Near Pharmacy', 'Far Pharmacy']


def test_planner_stays_near_when_asked_for_near_me(find):
    shops = [P('Starbucks', .4), P('Starbucks', .9), P('Starbucks', 4)]
    assert find(shops, 'Starbucks')['branches'] == 2


def test_says_so_when_a_closer_branch_may_be_missing(find, monkeypatch):
    find([], 'x')
    async def down(*a): raise RuntimeError
    async def nomi(q, la, lo, bounded, km=25):
        if km < 25: raise RuntimeError
        return [P('HDFC Bank', 4, 'amenity=bank')]
    monkeypatch.setattr(places, '_photon', down); monkeypatch.setattr(places, '_nominatim', nomi)
    finder._cache.clear()
    r = asyncio.run(finder.find('HDFC Bank', None, None, *HERE, 4000, True))
    assert not r['sure'] and 'closer' in r['note'] and r['cands']


def test_a_stuck_source_does_not_hold_up_a_clear_answer(find, monkeypatch):
    find([], 'x')
    async def stuck(*a): await asyncio.sleep(30)
    async def ok(*a): return [P('Lalbagh', 3, 'leisure=garden')]
    monkeypatch.setattr(places, '_overpass_named', stuck); monkeypatch.setattr(places, '_photon', ok)
    finder._cache.clear(); t = time.time()
    assert asyncio.run(finder.find('Lalbagh', None, None, *HERE, 4000))['sure'] and time.time() - t < 5


# ---- the way people actually talk ----
@pytest.mark.parametrize('text,place', [
    ('Mac D', "McDonald's"), ('MCD', "McDonald's"), ('mc d near me', "McDonald's"), ('MC Mac D', "McDonald's"),
    ('go to macd for a burger', "McDonald's"), ('uh like I just want to go to like Mac D', "McDonald's"),
    ('Mac D which is a restaurant for burger', "McDonald's"), ('MacBook repair', 'MacBook repair'),
    ('tower 12 location', 'tower 12'), ('go to the location of tower 12', 'tower 12'), ('where is tower 12 located', 'tower 12'),
    ('I am in tower 14 and I want to go to tower 12', 'tower 12'), ("I'm currently in 14th tower, take me to tower 12", 'tower 12'),
    ('from tower 14 to tower 12', 'tower 12'), ('go to tower 12 from tower 14', 'tower 12'), ('I want to eat a burger', 'burger'),
])
def test_spoken_phrases(text, place):
    assert [t['place'] for t in nlp.parse_rules(text)] == [place]


@pytest.mark.parametrize('typed', ['tower 12', 'T12', '12th tower', 'tower twelve', 'Tower-12'])
@pytest.mark.parametrize('name', ['Tower 12'])
def test_numbered_tower_is_exact(find, typed, name):
    r = find([P('Tower 14', .05, 'building=yes'), P('Tower 1', .06, 'building=yes'), P('Tower 120', .07), P(name, .2, 'building=yes')], typed)
    assert r['sure'] and [c['name'] for c in r['cands']] == [name]


@pytest.mark.parametrize('name', ['T-12', '12th Tower', 'Tower12', 'Green Heights Tower 12'])
def test_other_ways_a_map_writes_tower_12(find, name):
    assert find([P('Tower 14', .05), P(name, .2)], 'tower 12')['cands'][0]['name'] == name


def test_tower_far_away_is_not_assumed_to_be_yours(find):
    r = find([P('Tower 12', 9, 'building=yes')], 'tower 12')
    assert not r['sure'] and 'Set on map' in r['note']


def test_nearest_mcdonalds_for_a_nickname(find):
    r = find([P('McDowell Store', .1), P("McDonald's", 2, 'amenity=fast_food'), P("McDonald's", .5, 'amenity=fast_food')], 'mac d')
    assert r['sure'] and r['cands'][0]['name'] == "McDonald's" and r['cands'][0]['lat'] < HERE[0] + .006


def test_burger_finds_a_burger_place_by_cuisine(find):
    r = find([P("Someone's Kitchen", .1), P('Truffles', .5, 'amenity=restaurant', alts=['burger'])], 'burger')
    assert r['cands'][0]['name'] == 'Truffles'


@pytest.mark.parametrize('text,place', [
    ('can you find MACD for me', "McDonald's"), ('where can I find MCD', "McDonald's"), ('is there any macd around here', "McDonald's"),
    ('do you know where mac d is', "McDonald's"), ('direct me to a MACD restaurant', "McDonald's"),
    ("I'm looking for a restaurant called Mugdi", 'Mugdi'), ('find megdi for me please', 'megdi'),
    ('can you tell me the way to tower 12', 'tower 12'), ('get me to Cubbon Park', 'Cubbon Park'),
    ('can you find a pharmacy for me', None), ('The Body Shop', 'Body Shop'), ('Just Bake', 'Just Bake'),
])
def test_only_the_place_is_taken_from_a_request(text, place):
    assert [t['place'] for t in nlp.parse_rules(text)] == [place]


@pytest.mark.parametrize('heard,name', [('Mugdi', "McDonald's"), ('MEGDI', "McDonald's"), ('star box', 'Starbucks'), ('kef see', 'KFC'), ('burger kin', 'Burger King')])
def test_misheard_names(heard, name):
    from app.aliases import sounds_like
    assert sounds_like(heard)[0] == name


@pytest.mark.parametrize('text', ['Zzyx Quorple', 'Lalbagh', 'Cubbon', 'Mysore Palace', 'Bowring'])
def test_other_names_are_not_mistaken_for_a_brand(text):
    from app.aliases import sounds_like
    assert sounds_like(text) == []


def test_misheard_word_is_offered_as_a_suggestion_not_assumed(find):
    r = find([P("McDonald's", 2, 'amenity=fast_food'), P("McDonald's", .6, 'amenity=fast_food'), P('General Store', .1)], 'Mugdi')
    assert not r['sure'] and [c['name'] for c in r['cands']] == ["McDonald's"] and r['cands'][0]['lat'] < HERE[0] + .006
    assert "Are you talking about McDonald's?" in r['note']


def test_a_real_place_with_that_name_wins_over_a_suggestion(find):
    r = find([P('Mugdi', .5), P("McDonald's", .2, 'amenity=fast_food')], 'Mugdi')
    assert r['sure'] and r['cands'][0]['name'] == 'Mugdi'
