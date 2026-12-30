"""SQLite memory: how long you really spend per kind of stop. Plain averaging, shrunk toward
the default until there are enough observations. No hidden model.
Kept per device (a random id made by the browser), so nobody can change another visitor's estimates."""
import os, sqlite3, time
from contextlib import closing
from .nlp import BY_NAME


def _conn():
    c = sqlite3.connect(os.getenv('WAYFARER_DB', 'wayfarer.db'))
    c.execute('create table if not exists visits(uid text, cat text, minutes integer, ts integer)')
    c.execute('create index if not exists visits_uid on visits(uid, cat, ts)')
    return c


def record(uid, cat, minutes, keep_days=180):
    if not uid or cat not in BY_NAME or not 1 <= minutes <= 180:
        return
    now = int(time.time())
    with closing(_conn()) as c, c:
        c.execute('insert into visits values(?,?,?,?)', (uid, cat, int(minutes), now))
        c.execute('delete from visits where ts < ?', (now - keep_days * 86400,))


def estimate(uid, cat, default, prior=3, window=20):
    if not uid:
        return default
    with closing(_conn()) as c:
        rows = [r[0] for r in c.execute('select minutes from visits where uid=? and cat=? order by ts desc limit ?', (uid, cat, window))]
    if not rows:
        return default
    return max(1, round((sum(rows) + prior * default) / (len(rows) + prior)))
