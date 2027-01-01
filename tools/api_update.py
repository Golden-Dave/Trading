#!/usr/bin/env python3
"""Hodinová aktualizace manuálního obchodování přes oficiální API Myfxbooku (běží na GitHubu).

Použití:  MYFXBOOK_EMAIL=... MYFXBOOK_PASSWORD=... python3 tools/api_update.py [id účtu] [cílový.csv]
          (výchozí: účet 12372159 -> data/manual.csv)

API vrací jen posledních cca 40 obchodů účtu, proto se nové obchody přidávají k těm uloženým
(stejně jako u tools/collect.js) a nic se nemaže. Křivka růstu se bere z denních výnosů účtu
a tools/enrich.py z ní dopočítá sloupec Pct. API funguje jen pro vlastní účty přihlášeného
uživatele – cizí účet (robot 12034345) přes něj číst nejde.
Do logu se nevypisují zůstatky ani přihlašovací údaje (log je veřejný).
"""
import os, sys, json, csv, tempfile, urllib.request, urllib.parse
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import merge_trades, enrich  # noqa: E402

BASE = 'https://www.myfxbook.com/api/'
UA = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) trading-panel-updater'}


def call(path, raw_session=None, **params):
    q = urllib.parse.urlencode(params)
    if raw_session is not None:  # session se předává tak, jak přišla (bez dalšího kódování)
        q = 'session=' + raw_session + ('&' + q if q else '')
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE + path + '?' + q, headers=UA), timeout=60) as r:
            j = json.loads(r.read().decode('utf-8', 'replace'))
    except Exception as e:  # URL se nikdy nevypisuje – obsahuje přihlašovací údaje
        sys.exit(f'Požadavek {path} selhal: {type(e).__name__}')
    if j.get('error'):
        sys.exit(f'{path}: {j.get("message")}')
    return j


def stamp(s):  # "11/13/2026 11:38" -> "2611131138"
    d, t = s.strip().split(' ')
    m, dd, y = d.split('/')
    hh, mi = t.split(':')[:2]
    return y[2:] + m.zfill(2) + dd.zfill(2) + hh.zfill(2) + mi.zfill(2)


def main(acc='12372159', target=None):
    target = target or os.path.join(HERE, '..', 'data', 'manual.csv')
    email, pw = os.environ.get('MYFXBOOK_EMAIL', '').strip(), os.environ.get('MYFXBOOK_PASSWORD', '').strip()
    if not email or not pw:
        sys.exit('Chybí MYFXBOOK_EMAIL nebo MYFXBOOK_PASSWORD (Settings → Secrets and variables → Actions).')
    s = call('login.json', email=email, password=pw)['session']
    try:
        hist = call('get-history.json', s, id=acc).get('history') or []
        gain = call('get-daily-gain.json', s, id=acc, start='2000-01-01', end='2099-12-31').get('dailyGain') or []
        daily = call('get-data-daily.json', s, id=acc, start='2000-01-01', end='2099-12-31').get('dataDaily') or []
        # diagnostika: kdy Myfxbook účet naposledy aktualizoval (jen čas, žádné zůstatky – log je veřejný)
        try:
            a = next((a for a in call('get-my-accounts.json', s).get('accounts') or [] if str(a.get('id')) == str(acc)), None)
            print(f'Poslední aktualizace účtu na Myfxbooku: {a.get("lastUpdateDate") or "neuvedeno"}.' if a
                  else '::warning::Účet mezi účty přihlášeného uživatele na Myfxbooku nenalezen.')
        except SystemExit as e:
            print(f'Čas poslední aktualizace účtu se nepodařilo zjistit ({e}).')
    finally:
        try:
            call('logout.json', s)
        except SystemExit:
            pass

    # SKIP_BEFORE (čas serveru brokera, "RRRR-MM-DD HH:MM"): obchody zavřené dřív se nepřidají
    # (správce nechal vynechat dny, kdy bylo stahování pozastavené)
    sb = os.environ.get('SKIP_BEFORE', '').strip()
    cut = sb[2:4] + sb[5:7] + sb[8:10] + sb[11:13] + sb[14:16] if sb else ''
    lines, skipped = [], 0
    for x in hist:
        if cut and stamp(x['closeTime']) < cut:
            skipped += 1
            continue
        sz = x.get('sizing') or {}
        sym = ''.join(ch for ch in str(x.get('symbol') or '').upper() if ch.isalnum() or ch in '._-')
        if not sym or x.get('action') not in ('Buy', 'Sell') or (sym == 'XAUUSD' and sz.get('type') != 'lots'):
            continue
        try:
            lots = round(float(sz.get('value') or 0) * 100) if sz.get('type') == 'lots' else 0
            pips = round(float(x.get('pips') or 0) * 10)
        except (TypeError, ValueError):
            lots, pips = 0, 0
        # jiný symbol než XAUUSD nese symbol v šestém poli; jeho % dopočítá enrich.py z křivky růstu
        try:  # cena otevření – aplikace z ní počítá marži pozice
            op = f"{float(x.get('openPrice')):.2f}" if x.get('openPrice') not in (None, '') else ''
        except (TypeError, ValueError):
            op = ''
        lines.append('|'.join([stamp(x['openTime']), stamp(x['closeTime']), x['action'][0].lower(), str(lots), str(pips),
                               sym if sym != 'XAUUSD' else '', op]))
    if skipped:
        print(f'Vynecháno {skipped} obchodů zavřených před {sb} (SKIP_BEFORE).')
    tmp = tempfile.mkdtemp()
    if lines:
        body = '\n'.join(lines)
        tf = os.path.join(tmp, 'trades.txt')
        with open(tf, 'w', encoding='utf-8') as f:
            f.write(f'PAGES 1 COUNT {len(lines)} SUM {merge_trades.h36(body)}\n{body}')
        merge_trades.main(tf, target)
    else:
        print('API nevrátilo žádné obchody.')

    pts = []
    for row in gain:
        for y in (row if isinstance(row, list) else [row]):
            m, dd, yy = y['date'].split('/')
            pts.append(f'{yy}-{m.zfill(2)}-{dd.zfill(2)}|{y["value"]}')
    pts.sort()
    if pts and os.path.exists(target):
        body = '\n'.join(pts)
        gf = os.path.join(tmp, 'growth.txt')
        with open(gf, 'w', encoding='utf-8') as f:
            f.write(f'GROWTH {len(pts)} SUM {merge_trades.h36(body)}\n{body}')
        dp, db = {}, {}
        for row in daily:
            for y in (row if isinstance(row, list) else [row]):
                try:
                    m, dd, yy = y['date'].split('/')
                    k = f'{yy}-{m.zfill(2)}-{dd.zfill(2)}'
                    dp[k] = float(y['profit'])
                    if y.get('balance') not in (None, ''):
                        db[k] = float(y['balance'])  # zůstatek na konci dne (i s vklady a výběry) – do logu se nevypisuje
                except (KeyError, TypeError, ValueError):
                    pass
        print(f'Denní zisk z přehledu účtu: {len(dp)} dní, zůstatek účtu: {len(db)} dní.')
        enrich.main(gf, target, dp, db)

    # kontrola úplnosti: součet lotů za den v souboru proti dennímu přehledu účtu
    have = defaultdict(float)
    if os.path.exists(target):
        for r in csv.DictReader(open(target, encoding='utf-8')):
            have[r['Close Date'][:10]] += float(r['Lots'])
    gaps = []
    for row in daily:
        for y in (row if isinstance(row, list) else [row]):
            m, dd, yy = y['date'].split('/')
            d = f'{yy}-{m.zfill(2)}-{dd.zfill(2)}'
            if sb and d < sb[:10]:
                continue  # vynechané dny se nekontrolují
            if abs(have.get(d, 0) - float(y.get('lots') or 0)) > 0.005:
                gaps.append(f'{d} (v souboru {have.get(d, 0):.2f} lotu, na účtu {float(y.get("lots") or 0):.2f})')
    if gaps:
        print('::warning::V souboru chybí obchody za dny: ' + '; '.join(gaps) + '. Doplní je výpis CSV nahraný do složky imports/.')
    else:
        print('Kontrola úplnosti v pořádku – denní součty lotů souhlasí s účtem.')
    # záznam pro aplikaci: Správa účtů ukáže správci dny, kde v souboru chybí obchody
    # (bez času kontroly, aby se soubor měnil jen při změně mezer)
    gfile = target[:-4] + '-gaps.json'
    with open(gfile, 'w', encoding='utf-8') as f:
        json.dump({'account': str(acc), 'gaps': [g.split(' ')[0] for g in gaps]}, f)
        f.write('\n')


if __name__ == '__main__':
    main(*sys.argv[1:3])
