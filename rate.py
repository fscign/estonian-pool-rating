"""Fargo-style rack-based ratings with 2-year half-life, placed on the FargoRate scale with a set of reference ratings."""
import sqlite3, numpy as np, datetime, json, sys, collections

DB = 'ee_pool.sqlite'
HALF_LIFE_Y = 2.0
import os
PRIOR_RACKS = 3.0
CORE_PR = float(os.environ.get('PR', 0.2))   # prior used while solving everyone together (Baltic test 22 Nov 2026)
         # virtual racks won and lost vs an average newcomer
NEWCOMER = 450           # anchored-scale rating that the prior pulls towards
TODAY = datetime.date.today()
K = np.log(2) / 100      # 100 points = 2:1 rack odds

db = sqlite3.connect(DB)
pl = db.execute('SELECT id, last_name, first_name, shown, country FROM players').fetchall()
pids = [p[0] for p in pl]; idx = {p: i for i, p in enumerate(pids)}; N = len(pids)
M = db.execute('SELECT date, player_a, player_b, score_a, score_b, game FROM matches ORDER BY date').fetchall()
dates = np.array([datetime.date.fromisoformat(m[0]).toordinal() for m in M])
A = np.array([idx[m[1]] for m in M]); B = np.array([idx[m[2]] for m in M])
WA = np.array([m[3] for m in M], float); WB = np.array([m[4] for m in M], float)
# 14.1 (straight pool): points / 14 = racks, decimals kept (decided 2 Nov 2026)
S141 = np.array([m[5] == '14.1' for m in M]); WA[S141] /= 14; WB[S141] /= 14
# racks played (shown on the site, 200 = established) count rack games only, not 14.1
NR = np.where(S141, 0.0, WA + WB)

# Baltic calculation (22 Nov 2026): Latvians, Estonians and Lithuanians each have their own newcomer group; the Latvian group is
# the solver's fixed point (any fixed point would do: the level is set afterwards by the FargoRate reference players)
BALTIC = ('LAT', 'EST', 'LIT')
LV = np.array([p[4] == 'LAT' for p in pl])
SH = np.array([bool(p[3]) for p in pl])   # shown (Estonian) players
# history line-up uses all Baltic players, not only this site's shown ones, so the Latvian and Estonian sites have the same
# monthly history (ratings at the time of a match) and not only the same current rating (22 Dec 2026)
BREF = np.array([p[4] in BALTIC for p in pl])
_cc_ = np.array([p[4] for p in pl])
HGROUPS = {'LAT': _cc_ == 'LAT', 'EST': _cc_ == 'EST', 'LIT': _cc_ == 'LIT', 'other': ~BREF}   # history line-up groups (22 Dec 2026)
# Newcomer pull per country (22 Nov 2026): every other country has its own group average, so weak Latvian club players are not
# pulled towards the average of all foreigners (EPBF / Matchroom pros, Finns ...), which lifted the whole Latvian pool by about 60.
_n = collections.Counter(p[4] or '?' for p in pl if p[4] not in BALTIC)
_cc = {}
GRP = np.array([0 if p[4] == 'LAT' else _cc.setdefault('S-' + p[4], len(_cc) + 1) if p[4] in BALTIC else _cc.setdefault((p[4] or '?') if _n[p[4] or '?'] >= 100 else 'other', len(_cc) + 1) for p in pl])   # small countries share one group
NG = len(_cc) + 1
# FargoRate for players not established here (Aleksandrs 27 Nov 2026, test): a player with fewer than 200 racks here whose
# FargoRate is established (robustness 200+) is pulled towards it, as if he had played min(robustness, 500) extra racks at
# exactly that level. The pull fades as his own racks here grow (none left at 200 racks), so there is no jump.
# Names are matched exactly (fargo/results.json from fargo/lookup.py); a name with several established FargoRate profiles is skipped.
FARGO_BLEND = os.environ.get('FARGO_BLEND', '1') == '1'   # on since 28 Nov 2026 (Aleksandrs); FARGO_BLEND=0 switches it off
FT = np.zeros(N); WF = np.zeros(N)
if FARGO_BLEND:
    import unicodedata as _ud, re as _re
    def _nn(x):
        x = _ud.normalize('NFKD', x or ''); x = ''.join(c for c in x if not _ud.combining(c)).lower()
        return ' '.join(sorted(_re.sub(r'[^a-z ]', ' ', x.replace('ø', 'o').replace('ł', 'l')).split()))
    _fr = {}
    for nm, v in json.load(open('fargo/results.json', encoding='utf-8')).items():
        if isinstance(v, list): _fr.setdefault(_nn(nm), []).extend(x for x in v if x[1] >= 200)
    _racks_all = np.bincount(A, NR, N) + np.bincount(B, NR, N)
    for i, p in enumerate(pl):
        c = _fr.get(_nn(f"{p[2]} {p[1]}"))
        if not c or len({x[2] for x in c}) != 1 or _racks_all[i] >= 200: continue
        FT[i] = c[0][0]; WF[i] = min(c[0][1], 500) * (1 - _racks_all[i] / 200)
    print('FargoRate pull for', int((WF > 0).sum()), 'players not established here')
OFFS = [0.0]   # anchored minus solver scale, updated after each solve
# Latvian newcomer point (Aleksandrs 21 Dec 2026): with the FargoRate pull the level is fixed by FargoRate, so the Latvian group
# no longer has to be the fixed point at 0. Its average now follows its own players like every other country; before, Latvian
# newcomers were pulled towards about 0 on the final scale (a 20-rack Latvian could show a rating below 0).
FLOAT_LV = FARGO_BLEND and WF.sum() > 0

# Newcomer prior: a player is pulled (3 virtual racks won and lost) towards the average of his own group.
# Latvians and foreign players get separate group averages, so strong foreign BPL players do not lift the
# point that Latvian club players are pulled towards. The Latvian group average stays at 0 on the solver scale.
def solve(upto_ord, r0=None, prior_mu=0.0, iters=400, mu_f=None):
    sel = dates <= upto_ord
    a, b, wa, wb = A[sel], B[sel], WA[sel], WB[sel]
    age = (upto_ord - dates[sel]) / 365.25
    w = 0.5 ** (age / HALF_LIFE_Y)
    r = np.zeros(N) if r0 is None else r0.copy()
    active = np.zeros(N, bool); active[a] = True; active[b] = True
    mu_g = np.zeros(NG) if mu_f is None else np.array(mu_f, float).copy()
    n = wa + wb
    fl = FLOAT_LV and int((WF[active] > 0).sum()) >= 20   # early months with few FargoRate players keep the Latvian group as the fixed point
    solve.fl = fl
    for _ in range(iters):
        p = 1 / (1 + np.exp(-K * (r[a] - r[b])))           # P(a wins a rack)
        ga = w * (wa - n * p); h = w * n * p * (1 - p) * K
        g = np.bincount(a, ga, N) - np.bincount(b, ga, N)
        H = np.bincount(a, h, N) + np.bincount(b, h, N)
        mu = mu_g[GRP] if fl else np.where(LV, prior_mu, mu_g[GRP])
        pp = 1 / (1 + np.exp(-K * (r - mu)))
        gp = CORE_PR - 2 * CORE_PR * pp; hp = 2 * CORE_PR * pp * (1 - pp) * K
        g += gp; H += hp
        if FARGO_BLEND:
            pf = 1 / (1 + np.exp(-K * (r - (FT - OFFS[0])))); g += WF - 2 * WF * pf; H += 2 * WF * pf * (1 - pf) * K
        step = np.clip(g / H, -60, 60)
        step[~active] = 0
        r += step
        # the overall level is pinned only by the weak prior, so move everyone together towards it as well
        pp = 1 / (1 + np.exp(-K * (r - mu)))
        gp = CORE_PR - 2 * CORE_PR * pp; hp = 2 * CORE_PR * pp * (1 - pp) * K
        al, af = active & LV, active & ~LV
        if FARGO_BLEND:   # FargoRate pulls fix an absolute level too, so the common shift has to respect them (else it fights them)
            pf = 1 / (1 + np.exp(-K * (r - (FT - OFFS[0])))); gf = WF - 2 * WF * pf; hf = 2 * WF * pf * (1 - pf) * K
            shift = float(np.clip(gf[active].sum() / hf[active].sum(), -60, 60)) if fl else float(np.clip((gp[al].sum() + gf[active].sum()) / (hp[al].sum() + hf[active].sum()), -60, 60)) if al.any() else 0.0
        else:
            shift = float(np.clip(gp[al].sum() / hp[al].sum(), -60, 60)) if al.any() else 0.0
        r[active] += shift
        # each foreign country's average follows its own active players
        gq = active if fl else af   # with FLOAT_LV the Latvian group (0) follows its players too
        sg = np.bincount(GRP[gq], -gp[gq], NG); sh = np.bincount(GRP[gq], hp[gq], NG)
        dmg = np.where(sh > 0, np.clip(sg / np.where(sh > 0, sh, 1), -60, 60), 0.0)
        if not fl: dmg[0] = 0.0
        mu_g += dmg; dmf = float(np.abs(dmg).max())
        if np.abs(step).max() < 0.005 and abs(shift) < 0.005 and dmf < 0.02: break
    nr = NR[sel]
    racks = np.bincount(a, nr, N) + np.bincount(b, nr, N)   # rack games only (no 14.1)
    eff = np.bincount(a, w * n, N) + np.bincount(b, w * n, N)
    solve.mu_f = mu_g
    return r, active, racks, eff


# Newcomer pull without squeezing everyone else (Baltic test 22 Nov 2026): everyone is first solved together with only a very weak
# pull (CORE_PR), so weak occasional players are no longer lifted towards the group average, which used to narrow the whole scale
# (strong players beat weak ones more often than the ratings said). Then each player's own shown rating gets the normal pull
# (PRIOR_RACKS) with his opponents held at their solved ratings, so a newcomer's number stays steady without moving anyone else.
def refit(rc, upto_ord, prior_mu=0.0, iters=60):
    sel = dates <= upto_ord
    a, b, wa, wb = A[sel], B[sel], WA[sel], WB[sel]
    w = 0.5 ** (((upto_ord - dates[sel]) / 365.25) / HALF_LIFE_Y); n = wa + wb
    mu = solve.mu_f[GRP] if solve.fl else np.where(LV, prior_mu, solve.mu_f[GRP])
    r = rc.copy(); ra_o, rb_o = rc[b], rc[a]
    for _ in range(iters):
        pa = 1 / (1 + np.exp(-K * (r[a] - ra_o))); pb = 1 / (1 + np.exp(-K * (r[b] - rb_o)))
        g = np.bincount(a, w * (wa - n * pa), N) + np.bincount(b, w * (wb - n * pb), N)
        H = np.bincount(a, w * n * pa * (1 - pa) * K, N) + np.bincount(b, w * n * pb * (1 - pb) * K, N)
        pp = 1 / (1 + np.exp(-K * (r - mu)))
        g += PRIOR_RACKS - 2 * PRIOR_RACKS * pp; H += 2 * PRIOR_RACKS * pp * (1 - pp) * K
        if FARGO_BLEND:
            pf = 1 / (1 + np.exp(-K * (r - (FT - OFFS[0])))); g += WF - 2 * WF * pf; H += 2 * WF * pf * (1 - pf) * K
        st = np.clip(g / H, -60, 60); r += st
        if np.abs(st).max() < 0.01: break
    return r

# Determine offset (unanchored -> anchored) with prior mean consistent with NEWCOMER
today = TODAY.toordinal(); offset = 0.0; r = None
# The prior only fixes where the scale sits; anchoring then shifts the whole scale, so solve once with prior at 0.
r_core, active, racks, eff = solve(today, None, prior_mu=0.0, iters=3000)
r = refit(r_core, today)
# Level (Baltic test 22 Nov 2026, Aleksandrs): every player with FargoRate robustness 1,000+ and 300+ racks here in the last 2 years,
# any country and level (fargo/reference.json); the whole scale is shifted so that their median difference to FargoRate is 0
# (fargo/reference.json: source profile id, name and FargoRate of each; found through player_profiles, so merges do not lose them)
_prof = {s_: p_ for s_, p_ in db.execute('SELECT source_id, player_id FROM player_profiles')}
QF = []
for q in json.load(open('fargo/reference.json', encoding='utf-8'))['players']:
    pid = _prof.get(str(q['id']), q['id'])
    if pid in idx and active[idx[pid]]: QF.append((idx[pid], q['fargo']))
offset = float(np.median([f - r[i] for i, f in QF]))
if FARGO_BLEND:   # the FargoRate pull needs the anchored scale: solve again with it (twice, so the level settles)
    for _ in range(2):
        OFFS[0] = offset
        r_core, active, racks, eff = solve(today, r_core, prior_mu=0.0, iters=3000, mu_f=solve.mu_f)
        r = refit(r_core, today)
        offset = float(np.median([f - r[i] for i, f in QF]))
    OFFS[0] = offset
print('reference players', len(QF))
print('newcomer pull point on the anchored scale:', round(offset))
final = r + offset
print('offset', round(offset, 1), 'Latvian newcomer point', round((solve.mu_f[0] if solve.fl else 0) + offset), 'newcomer points by country', {k: round(solve.mu_f[v] + offset) for k, v in _cc.items() if k in ('S-EST', 'S-LIT', 'FIN', 'SWE', 'NOR', 'DEN', 'GER', 'POL')})
print('reference check (FargoRate, ours):', [(pl[i][1], f, round(final[i])) for i, f in QF if f >= 700])

# current ratings table
nmatch = np.bincount(A, None, N) + np.bincount(B, None, N)
lastp = {}
for m in M: lastp[m[1]] = m[0]; lastp[m[2]] = m[0]
order = sorted([i for i in range(N) if active[i]], key=lambda i: (not pl[i][3], -final[i]))
db.execute('DELETE FROM ratings'); db.execute('DELETE FROM rating_history')
rank = 0
for i in order:
    rank += 1 if pl[i][3] else 0
    db.execute('INSERT INTO ratings VALUES(?,?,?,?,?,?,?)', (pids[i], round(float(final[i]), 1), int(racks[i]), round(float(eff[i]), 1),
               int(nmatch[i]), lastp[pids[i]], rank if pl[i][3] else None))

# monthly history (month-end reconstructions)
# The scale is pinned to the average Latvian player, and many new (mostly weaker) players joined over the years,
# so without a correction everyone drifts upwards over time (even players who stopped playing).
# Each month is therefore shifted so that players who have not played since that month keep, on average (median),
# the rating they have today: a player's history only moves because of his own results and his opponents'.
last_ord = np.full(N, -1); nm_cnt = np.zeros(N, int)
for k in range(len(M)):
    last_ord[A[k]] = max(last_ord[A[k]], dates[k]); last_ord[B[k]] = max(last_ord[B[k]], dates[k])
snap = []
# a player's history starts once he has 100 racks within 2 years; before that the rating is mostly the newcomer starting level
MIN_RACKS = 100
started = np.zeros(N, bool)
y, mth = 2011, 12; rr = None; rc = None; mf = None
while (y, mth) <= (TODAY.year, TODAY.month):
    nm = datetime.date(y + (mth == 12), mth % 12 + 1, 1)
    end = min(nm - datetime.timedelta(days=1), TODAY)
    rc, act, _, _ = solve(end.toordinal(), rc, prior_mu=0.0, iters=800, mu_f=mf)   # warm start: months that settle need far fewer (27 Nov 2026)
    rr = refit(rc, end.toordinal())
    mf = solve.mu_f
    sel = dates <= end.toordinal(); recent = sel & (dates > end.toordinal() - 730)
    rec = np.zeros(N, bool); rec[A[recent]] = True; rec[B[recent]] = True
    nr = NR[recent]   # history starts after 100 racks of rack games
    started |= (np.bincount(A[recent], nr, N) + np.bincount(B[recent], nr, N)) >= MIN_RACKS
    rec &= started
    cnt = np.bincount(A[sel], None, N) + np.bincount(B[sel], None, N)
    # history line-up per country group (22 Dec 2026): Latvians are lined up on Latvian players who stopped playing, Estonians on
    # Estonians, Lithuanians on Lithuanians, everyone else on all Baltic players. The same on both sites (it does not depend on who
    # is shown), and each country keeps the history it had on its own site before the joint calculation.
    corrs = {}; nrefs = {}
    for g, gm in HGROUPS.items():
        ref = gm & (last_ord <= end.toordinal()) & (cnt >= 20) & (last_ord >= 0)
        corrs[g] = float(np.median(r[ref] - rr[ref])) if ref.sum() >= 15 else None; nrefs[g] = int(ref.sum())
    snap.append((f'{y}-{mth:02d}', rr.copy(), rec, corrs, nrefs))
    y, mth = (y + 1, 1) if mth == 12 else (y, mth + 1)
def _mend(mon):
    yy, mm = int(mon[:4]), int(mon[5:])
    return (datetime.date(yy + (mm == 12), mm % 12 + 1, 1) - datetime.timedelta(days=1)).toordinal()
def line_up(g, gm):
    """the month-by-month correction for one group (the steps below were written for one group and are unchanged)"""
    S = [(m_, r_, rec_ & gm, c_[g], n_[g]) for (m_, r_, rec_, c_, n_) in snap]
    known = [k for k, s_ in enumerate(S) if s_[3] is not None]
    if not known: return [0.0] * len(S)
    # remove one-month jumps in the correction: a month above (or below) BOTH neighbours by more than 3 points
    _raw = {k: S[k][3] for k in known}
    for n, k in enumerate(known):
        if n == 0 or n == len(known) - 1: continue
        a, b, c = _raw[known[n - 1]], _raw[k], _raw[known[n + 1]]
        if (b - a) * (b - c) > 0 and abs(b - (a + c) / 2) > 3: S[k] = S[k][:3] + ((a + c) / 2,) + S[k][4:]
    # months with too few reference players: chain them to the neighbouring month (players in both months keep their rating, median)
    def _chain(k, j):
        both = S[k][2] & S[j][2]
        if both.sum() < 5: return S[j][3]
        return S[j][3] + float(np.median(S[j][1][both] - S[k][1][both]))
    for k in range(known[0] - 1, -1, -1): S[k] = S[k][:3] + (_chain(k, k + 1),) + S[k][4:]
    for k in range(known[-1] + 1, len(S)):
        if S[k][3] is None: S[k] = S[k][:3] + (_chain(k, k - 1),) + S[k][4:]
    # the current month is today's rating itself
    S[-1] = (S[-1][0], r.copy(), S[-1][2], 0.0, S[-1][4])
    for k in range(len(S)):
        if S[k][3] is None: S[k] = S[k][:3] + (S[min(known, key=lambda q: abs(q - k))][3],) + S[k][4:]
    _ref_corr = [x[3] for x in S]
    # line every month up with the next one, from today backwards: players who did not play in the next month keep their rating (median)
    for k in range(len(S) - 2, -1, -1):
        m0, r0, rec0, c0, n0 = S[k]; m1, r1, rec1, c1, n1 = S[k + 1]
        lo, hi = _mend(m0), min(_mend(m1), TODAY.toordinal())
        played = np.zeros(N, bool); w = (dates > lo) & (dates <= hi); played[A[w]] = True; played[B[w]] = True
        idle = rec0 & rec1 & ~played
        if idle.sum() >= 8:
            c0 = float(np.median((r1[idle] + c1) - r0[idle]))
        S[k] = (m0, r0, rec0, c0, n0)
    # keep the long-term level of the reference-player correction (difference smoothed over 2 years, median)
    _diff = [a - x[3] for a, x in zip(_ref_corr, S)]
    out = []
    for k in range(len(S) - 1):
        w = _diff[max(0, k - 12):k + 13]
        out.append(S[k][3] + float(np.median(w)))
    out.append(0.0)
    return out
CORR = {g: line_up(g, gm) for g, gm in HGROUPS.items()}
# the current month is today's rating itself, so charts and year cards end at the number shown in the ranking
snap[-1] = (snap[-1][0], r.copy()) + snap[-1][2:]
HIST_FROM = '2012-03'   # before this there are too few players to line the months up
rows = 0
for k, (mon, rrm, rec, corrs, nrefs) in enumerate(snap):
    if mon < HIST_FROM: continue
    for g, gm in HGROUPS.items():
        corr = CORR[g][k]
        for i in np.where(rec & gm)[0]:
            db.execute('INSERT INTO rating_history VALUES(?,?,?)', (pids[i], mon, round(float(rrm[i] + corr + offset))))
            rows += 1
    if mon.endswith('-12') or k == len(snap) - 1: print('history', mon, 'drift correction', {g: round(CORR[g][k], 1) for g in HGROUPS}, 'reference players', nrefs)
_off = db.execute('SELECT COUNT(*) FROM rating_history h JOIN ratings t ON t.player_id=h.player_id WHERE h.month=? AND ABS(h.rating-t.rating)>1.01', (snap[-1][0],)).fetchone()[0]
if _off: raise SystemExit(f'history check failed: {_off} players whose current month differs from their rating')   # stops the update, the old data stays live
db.commit()
print('history rows', rows)
for row in db.execute('SELECT r.rank, p.first_name||" "||p.last_name, r.rating, r.racks, r.last_played FROM ratings r JOIN players p ON p.id=r.player_id WHERE r.last_played>=date("now","-1 year") AND r.racks>=150 ORDER BY r.rating DESC LIMIT 30'):
    print(row)
