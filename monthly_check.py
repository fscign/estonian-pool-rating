"""Monthly data check for the Estonian Pool Rating (same as the Latvian one, spec claude/monthly-check-spec.md; Estonian version 30 Nov 2026).

Reads ee_pool.sqlite (built by build_db.py + rate.py) and writes monthly_report.md.
It only REPORTS. Nothing is merged or excluded here; decisions go into build_db.py as usual.

"Last month" = the previous calendar month (UTC). Override for tests: MONTH=2026-10 python3 monthly_check.py
Optional monthly_ignore.json: {"pairs": [[id1, id2], ...], "tournaments": [id, ...], "players": [id, ...]}
"""
import collections, datetime, json, math, os, re, sqlite3, unicodedata

SITE = os.environ.get('SITE', 'https://estonian-pool-rating.pages.dev/')
DB = sqlite3.connect('ee_pool.sqlite')
q = lambda s, *a: DB.execute(s, a).fetchall()

# ---------------- period ----------------
if os.environ.get('MONTH'):
    M = os.environ['MONTH']
else:
    t = datetime.date.today().replace(day=1) - datetime.timedelta(days=1)
    M = t.strftime('%Y-%m')
y, m = map(int, M.split('-'))
M0 = f'{y}-{m:02d}-01'
M1 = (datetime.date(y + (m == 12), m % 12 + 1, 1)).isoformat()          # first day of the next month
PREV = (datetime.date(y, m, 1) - datetime.timedelta(days=1)).strftime('%Y-%m')
MONTHS_LV = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
MONTH_NAME = f'{MONTHS_LV[m - 1]} {y}'

ign = {'pairs': [], 'tournaments': [], 'players': []}
if os.path.exists('monthly_ignore.json'):
    ign.update(json.load(open('monthly_ignore.json', encoding='utf-8')))
IGN_PAIRS = {frozenset(map(int, p)) for p in ign.get('pairs', [])}
IGN_T = {int(x) for x in ign.get('tournaments', [])}
IGN_P = {int(x) for x in ign.get('players', [])}

# ---------------- data ----------------
P = {r[0]: dict(id=r[0], first=r[1] or '', last=r[2] or '', country=r[3] or '', sex=r[4] or '', shown=r[5])
     for r in q('select id, first_name, last_name, country, sex, shown from players')}
for pid, rating, racks, matches in q('select player_id, rating, racks, matches from ratings'):
    if pid in P: P[pid].update(rating=rating, racks=racks or 0, matches=matches or 0)
SRC = collections.defaultdict(set)
for src, pid in q('select source, player_id from player_profiles'):
    SRC[pid].add({'tournamentservice': 'TS', 'cuescore': 'CueScore', 'epbf': 'EPBF', 'wnt': 'Matchroom', 'pbs': 'PBS', 'digitalpool': 'DigitalPool'}.get(src, src))

T = {r[0]: dict(id=r[0], source=r[1], name=r[2] or '', date=r[3] or '', city=r[4] or '', game=r[5] or '', disc=r[6] or '', excl=r[7], url=r[8] or '')
     for r in q('select id, source, name, date, city, game, discipline_raw, excluded_reason, url from tournaments')}
MS = [dict(id=r[0], tid=r[1], date=r[2], race=r[3] or 0, a=r[4], b=r[5], sa=r[6], sb=r[7], game=r[8] or '', stage=r[9] or '')
      for r in q('select id, tournament_id, date, race_to, player_a, player_b, score_a, score_b, game, stage from matches')]
BY_T = collections.defaultdict(list)
for x in MS: BY_T[x['tid']].append(x)
HIST = collections.defaultdict(dict)
for pid, mo, r in q('select player_id, month, rating from rating_history'): HIST[pid][mo] = r

LAT = {k for k, p in P.items() if p['country'] == 'EST' and p['shown']}   # Estonian players (name kept from the Latvian version)
name = lambda k: f"{P[k]['first']} {P[k]['last']}".strip()
plink = lambda k: f'{SITE}#p{k}'
def turl(t):
    if t['url']: return t['url']
    if t['source'] == 'tournamentservice': return f"https://tournamentservice.net/tournament.php?t_id={t['id']}"
    return f"https://cuescore.com/tournament/x/{t['id']}"
def fmt_date(d): return f'{d[8:10]}.{d[5:7]}.{d[0:4]}' if d and len(d) >= 10 else (d or '?')

# ---------------- name folding ----------------
def fold(s):
    s = unicodedata.normalize('NFD', (s or '').lower())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r'[^a-z ]', ' ', s)
    for a, b in (('sh', 's'), ('ch', 'c'), ('zh', 'z'), ('ij', 'i'), ('y', 'j')):
        s = s.replace(a, b)
    s = re.sub(r'(.)\1+', r'\1', s)
    return ' '.join(s.split())

def lev(a, b, cap=3):
    if abs(len(a) - len(b)) > cap: return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap: return cap + 1
        prev = cur
    return prev[-1]

# pairs already decided "not the same" (technical-notes.md); checked on folded names
# pairs Aleksandrs already decided are different people: overrides.json 'not_same' (profile ids -> player ids)
PROF = collections.defaultdict(set)
for sid, pid in q('select source_id, player_id from player_profiles'): PROF[str(sid)].add(pid)
try: OVR = json.load(open('overrides.json', encoding='utf-8'))
except Exception: OVR = {}
for x in OVR.get('not_same', []):
    ids = [p for i in x.get('ids', []) for p in PROF.get(str(i), ())]
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)): IGN_PAIRS.add(frozenset((ids[i], ids[j])))
def decided_not_same(n1, n2): return False

# ---------------- per-player activity ----------------
FIRST, LAST, VENUES, TOURS = {}, {}, collections.defaultdict(set), collections.defaultdict(set)
PLAYED = set()
for x in MS:
    for k in (x['a'], x['b']):
        FIRST[k] = min(FIRST.get(k, x['date']), x['date']); LAST[k] = max(LAST.get(k, x['date']), x['date'])
        TOURS[k].add(x['tid'])
        v = T.get(x['tid'], {}).get('city', '')
        v = v.strip(' |')
        if v: VENUES[k].add(v)
    PLAYED.add(frozenset((x['a'], x['b'])))
def days(a, b): return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days

# =====================================================================================
# 1. possible duplicate players (whole database, Estonian profiles only)
# =====================================================================================
dups = []
lat = sorted(k for k in LAT if k in FIRST and k not in IGN_P)
F = {k: (fold(P[k]['first']), fold(P[k]['last'])) for k in lat}
for i, k1 in enumerate(lat):
    f1, l1 = F[k1]
    for k2 in lat[i + 1:]:
        f2, l2 = F[k2]
        full1, full2 = f'{f1} {l1}', f'{f2} {l2}'
        if l1[:3] != l2[:3] and f1[:2] != f2[:2]: continue        # quick skip
        same_last = l1 == l2
        # first names must be alike (one letter apart, or one is the start of the other, e.g. Kris / Kristaps)
        dfirst = lev(f1, f2, 3)
        sim_first = dfirst <= 1 or (min(len(f1), len(f2)) >= 3 and (f1.startswith(f2) or f2.startswith(f1)))
        dlast = lev(l1, l2, 3)
        if not (sim_first and (dlast <= 1 or (dlast == 2 and min(len(l1), len(l2)) >= 8))): continue
        dfull = lev(full1, full2, 4)
        if frozenset((k1, k2)) in PLAYED or frozenset((k1, k2)) in IGN_PAIRS: continue
        if decided_not_same(full1, full2): continue
        # overlap of active periods
        ov = days(max(FIRST[k1], FIRST[k2]), min(LAST[k1], LAST[k2]))
        span = max(1, min(days(FIRST[k1], LAST[k1]), days(FIRST[k2], LAST[k2])))
        apart = ov <= 0 or ov <= 0.1 * span or ov <= 60
        shared_v = VENUES[k1] & VENUES[k2]
        if not (apart or shared_v): continue
        score = (4 - dfull) * 2 + (2 if same_last else 0) + (3 if apart else 0) + min(len(shared_v), 3) * 0.5
        small = min(P[k1].get('racks', 0), P[k2].get('racks', 0))
        if small < 200: score += 1
        if SRC[k1] != SRC[k2]: score += 1                       # one TS and one CueScore profile is the typical case
        dups.append((score, k1, k2, ov, shared_v))
dups.sort(key=lambda r: -r[0])
DUPS_TOTAL = len(dups); dups = dups[:25]

# =====================================================================================
# 2. questionable tournaments added last month (event dates in the month)
# =====================================================================================
def rkey(x): return tuple(sorted([(x['a'], x['sa']), (x['b'], x['sb'])]))
RK = {tid: {rkey(x) for x in L} for tid, L in BY_T.items()}
counted = {tid for tid, t in T.items() if not t['excl'] and tid in BY_T}
HAS_EE = {x['tid'] for x in MS if x['a'] in LAT or x['b'] in LAT}
month_t = sorted((tid for tid in counted if M0 <= T[tid]['date'] < M1 and tid not in IGN_T and tid in HAS_EE), key=lambda t: (T[t]['date'], T[t]['name']))

GAME_RX = [('8-ball', r'(?<!\d)8[\s-]*(ball|bumb|pall|palli|kamuol)|pool\s*8(?!\d)|pul(a|s)[\s-]*8(?!\d)|astuon|aštuon'),
           ('9-ball', r'(?<!\d)9[\s-]*(ball|bumb|pall|palli|kamuol)|pool\s*9(?!\d)|pul(a|s)[\s-]*9(?!\d)|devyn'),
           ('10-ball', r'(?<!\d)10[\s-]*(ball|bumb|pall|palli|kamuol)|pool\s*10(?!\d)|pul(a|s)[\s-]*10(?!\d)|dešimt|desimt'),
           ('14.1', r'14[\.\+]1|straight')]
NAME_FLAG = r'komand|\bteam|võistkon|meeskon|paaris|paarid|\bpaar\b|pāru|pāri\b|\bpari\b|handikap|handicap|\bhc\b|\bfora\b|\bmix|8/9|9/10'

def p_rack(ra, rb): return 1 / (1 + 2 ** ((rb - ra) / 100))
def rat_before(k, date):
    h = HIST.get(k, {}); mo = (datetime.date.fromisoformat(date[:10]).replace(day=1) - datetime.timedelta(days=1)).strftime('%Y-%m')
    ks = [x for x in h if x <= mo]
    return h[max(ks)] if ks else (P.get(k, {}).get('rating') or 450)
tour_items = []; rule_items = []
for tid in month_t:
    t = T[tid]; L = BY_T[tid]; why = []
    # near-duplicate of another event
    mine = RK[tid]
    for o in counted:
        if o == tid: continue
        ovl = len(mine & RK[o])
        if not ovl: continue
        sm = min(len(mine), len(RK[o]))
        if ovl >= 4 and 0.3 <= ovl / sm:
                why.append(f"{ovl} of {len(mine)} results also in \"{T[o]['name']}\" ({fmt_date(T[o]['date'])}, {turl(T[o])})")
    # name
    hit = re.search(NAME_FLAG, t['name'].lower())
    if hit: why.append(f'name suggests team / pairs / handicap / mixed ("{hit.group(0)}")')
    # scores against the race
    if t['game'] != '14.1':
        # races can differ by stage (groups to 3, play-off to 4): the race of a stage = its most common winning score
        st = collections.defaultdict(collections.Counter)
        for x in L: st[x['stage']][max(x['sa'], x['sb'])] += 1
        races = {k: c.most_common(1)[0][0] for k, c in st.items() if sum(c.values()) >= 2}
        ok_any = set(races.values()) | {x['race'] for x in L if x['race']}
        def fits(x):
            w, l = max(x['sa'], x['sb']), min(x['sa'], x['sb'])
            if t['source'] == 'digitalpool' and x['race']: return w == x['race'] and l < w   # DigitalPool keeps each match's own race
            r = races.get(x['stage'])
            return (w == r and l < r) if r else (w in ok_any and l < w)
        bad = [x for x in L if not fits(x)]
        if bad:
            ex = bad[0]
            why.append(f"{len(bad)} score(s) do not fit the race, e.g. {ex['sa']}:{ex['sb']} ({ex['stage'] or 'stage ?'}, race to {races.get(ex['stage'], ex['race'])})")
        shut = [x for x in L if min(x['sa'], x['sb']) == 0]
        # expected shutouts from the players' ratings (month before); flag only clearly more than expected
        ex = vr = 0.0
        for x in L:
            if not x['race']: continue
            pa = p_rack(rat_before(x['a'], t['date']), rat_before(x['b'], t['date']))
            ps = pa ** x['race'] + (1 - pa) ** x['race']; ex += ps; vr += ps * (1 - ps)
        if len(L) >= 5 and len(shut) > 0.2 * len(L) and len(shut) > ex + 3 * math.sqrt(vr) + 1:
            why.append(f'{len(shut)} of {len(L)} matches are shutouts, about {round(ex)} expected from the ratings (possible no-shows)')
    # unclear game
    if t['game'] == 'pool':
        why.append('game not stated (counted as "pool")')
    else:
        said = {g for g, rx in GAME_RX if re.search(rx, t['name'].lower())}
        if said and t['game'] not in said:
            why.append(f"name says {', '.join(sorted(said))} but counted as {t['game']} (discipline: {t['disc'] or '?'})")
    # abroad / name rule
    cm = re.search(r'\((\w{3})\)$', t['city'])
    # Finland, Sweden, Denmark, Norway and the Baltics are collected on purpose; list only club events from other countries
    if cm and cm.group(1) not in ('EST', 'FIN', 'SWE', 'DEN', 'NOR', 'LAT', 'LIT') and t['source'] in ('cuescore', 'tournamentservice'):
        rule_items.append((t, len(L), cm.group(1)))      # club event abroad with Estonian players: list to confirm
    if len(L) < 4 and t['source'] in ('cuescore', 'tournamentservice'): why.append(f'very small event ({len(L)} matches)')
    if why: tour_items.append((t, len(L), why))

# =====================================================================================
# 3. unusual rating moves (Estonians with 200+ racks, more than 40 points month on month)
# =====================================================================================
moves = []
for k in LAT:
    h = HIST.get(k, {})
    if P[k].get('racks', 0) < 200 or M not in h or PREV not in h: continue
    d = h[M] - h[PREV]
    if abs(d) <= 40: continue
    contrib = collections.Counter()
    for x in MS:
        if not (M0 <= x['date'] < M1) or k not in (x['a'], x['b']): continue
        me = x['a'] == k; o = x['b'] if me else x['a']
        w, l = (x['sa'], x['sb']) if me else (x['sb'], x['sa'])
        if x['game'] == '14.1': w, l = w / 14, l / 14
        ra = HIST[k].get(PREV, P[k].get('rating', 500)); rb = HIST.get(o, {}).get(PREV, P.get(o, {}).get('rating', 500))
        contrib[x['tid']] += w - p_rack(ra, rb) * (w + l)
    top = sorted(contrib.items(), key=lambda kv: -abs(kv[1]))[:3]
    moves.append((d, k, h[PREV], h[M], top))
moves.sort(key=lambda r: -abs(r[0]))

# =====================================================================================
# 4. new foreign players with Estonian-looking names (first match last month)
# =====================================================================================
LV_LETTERS = set('õ')   # õ is only Estonian (ä, ö, ü are also German and Finnish)
LV_FIRST = {fold(x) for x in '''Jaan Jüri Tõnu Toomas Mart Margus Priit Rein Raivo Tarmo Urmas Peeter Andres Ants Arvo Aivar Indrek Kristjan
 Kaarel Karl Kalev Kristo Lauri Madis Mihkel Märt Ott Rasmus Siim Sten Taavi Tanel Tõnis Urmo Veiko Villu Margo Meelis Rainer Raido Erki Ergo Hendrik
 Kadri Kaja Katrin Kertu Liis Maarja Mari Merike Piret Pille Reet Riina Sirje Triin Tiina Ülle Kristiina Helen Kätlin Annika'''.split()}
LV_FOLD_NAMES = {fold(name(k)) for k in LAT}
foreign = []
for k, p in P.items():
    if p['country'] == 'EST' or k not in FIRST or not (M0 <= FIRST[k] < M1) or k in IGN_P: continue
    full = name(k); f = fold(full); last = (p['last'] or '').lower(); first = fold(p['first'])
    why = []
    if set(full.lower()) & LV_LETTERS: why.append('Estonian letter õ')
    if first in LV_FIRST: why.append('Estonian first name')
    close = [n for n in LV_FOLD_NAMES if lev(f, n, 2) <= 1]
    if close: why.append('name close to an Estonian player')
    if p['country'] in ('', '?'): why.append('no country on the profile')
    if why:
        ev = sorted({T[x['tid']]['name'] for x in MS if k in (x['a'], x['b']) and M0 <= x['date'] < M1})[:3]
        foreign.append((k, full, p['country'] or '?', why, ev))

# =====================================================================================
# report
# =====================================================================================
out = [f'# Monthly data check: {MONTH_NAME}', '',
       f'{len(dups)} possible duplicate players' + (f' (top 25 of {DUPS_TOTAL})' if DUPS_TOTAL > 25 else '')
       + f', {len(tour_items)} tournaments to look at (+ {len(rule_items)} club events abroad to confirm), {len(moves)} unusual rating moves, {len(foreign)} new foreign players with Estonian-looking names.', '',
       'This check only reports. Tick what you have looked at; make merges and exclusions in the admin panel or tell Claude. '
       'Answered pairs and tournaments can go into monthly_ignore.json so they are not reported again.', '']

out += ['## 1. Possible duplicate players', '']
if not dups: out += ['Nothing to check', '']
for s, k1, k2, ov, sv in dups:
    def side(k):
        p = P[k]; return (f"{name(k)} (id {k}, {'/'.join(sorted(SRC[k])) or '?'}, {fmt_date(FIRST[k])} to {fmt_date(LAST[k])}, "
                          f"{p.get('racks', 0)} racks, rating {round(p.get('rating') or 0)}) {plink(k)}")
    note = 'never active at the same time' if ov <= 0 else f'active at the same time for {ov} days'
    if sv: note += f", both played at {', '.join(sorted(sv)[:2])}"
    out += [f'- [ ] {side(k1)}', f'  and {side(k2)}', f'  ({note}; they never played each other)']
out += ['']

out += ['## 2. Tournaments of the month to look at', '']
if not tour_items: out += ['Nothing to check', '']
for t, n, why in tour_items:
    out += [f"- [ ] {fmt_date(t['date'])} {t['name']} ({t['game']}, {n} matches) {turl(t)}"] + [f'  - {w}' for w in why]
out += ['']

out += ['### Club events abroad with Estonian players (CueScore / Tournament Service), please confirm', '']
if not rule_items: out += ['Nothing to check', '']
for t, n, cc in rule_items:
    out += [f"- [ ] {fmt_date(t['date'])} {cc} {t['name']} ({t['game']}, {n} matches) {turl(t)}"]
out += ['']

out += ['## 3. Unusual rating moves (more than 40 points in the month)', '']
if not moves: out += ['Nothing to check', '']
for d, k, a, b, top in moves:
    parts = [f"{T[tid]['name']} ({'+' if v >= 0 else ''}{v:.1f} racks against expectation)" for tid, v in top]
    out += [f'- [ ] {name(k)}: {round(a)} -> {round(b)} ({"+" if d > 0 else ""}{round(d)}) {plink(k)}',
            f"  mostly from: {'; '.join(parts) if parts else 'no matches this month (re-judged older results)'}"]
out += ['']

out += ['## 4. New foreign players with Estonian-looking names', '']
if not foreign: out += ['Nothing to check', '']
for k, full, cc, why, ev in foreign:
    out += [f"- [ ] {full} (id {k}, country {cc}): {', '.join(why)}. Played: {'; '.join(ev)}"]
out += ['', f'Built {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M} UTC from the committed data.']

txt = '\n'.join(out).replace('—', ',').replace('–', '-')
open('monthly_report.md', 'w', encoding='utf-8').write(txt + '\n')
open('monthly_title.txt', 'w', encoding='utf-8').write(f'Monthly data check: {MONTH_NAME}')
print(txt[:600])
