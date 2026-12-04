#!/usr/bin/env python3
"""Verify matched Coinbase UTC daily opens and Alternative.me readings before publication."""
import datetime as dt
import json
import math
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[2]
HTML = ROOT / 'index.html'
UTC = dt.timezone.utc
START = dt.date(2018, 2, 1)
POLL = 30
AUDIT_DAYS = 30
POLL_SECONDS = 110 * 60
COINBASE = 'https://api.exchange.coinbase.com/products/BTC-USD/candles?'


def fetch_json(url):
    request = urllib.request.Request(url, headers={
        'User-Agent': 'BTC-FG-Indicator/1.0', 'Accept': 'application/json',
        'Cache-Control': 'no-cache, no-store', 'Pragma': 'no-cache'})
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response, parse_float=Decimal)


def midnight(day):
    return dt.datetime.combine(day, dt.time(), UTC)


def candle_opens(start, end, granularity):
    query = urllib.parse.urlencode({'granularity': granularity,
        'start': start.isoformat(), 'end': end.isoformat()})
    rows = fetch_json(COINBASE + query)
    if not isinstance(rows, list):
        raise RuntimeError('Coinbase response was not a candle list')
    out = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            raise RuntimeError('Malformed Coinbase candle')
        ts = int(row[0]); opening = Decimal(str(row[3]))
        if ts != row[0] or ts % granularity or not opening.is_finite() or opening <= 0:
            raise RuntimeError('Invalid Coinbase candle')
        if opening != opening.quantize(Decimal('0.01')):
            raise RuntimeError('Unexpected Coinbase price precision')
        if int(start.timestamp()) <= ts < int(end.timestamp()):
            if ts in out and out[ts] != opening:
                raise RuntimeError('Conflicting Coinbase candle')
            out[ts] = opening
    return out


def coinbase_opens(first, end):
    out = {}
    current = first
    while current <= end:
        stop = min(current + dt.timedelta(days=200), end + dt.timedelta(days=1))
        for ts, opening in candle_opens(midnight(current), midnight(stop), 86400).items():
            out[dt.datetime.fromtimestamp(ts, UTC).date()] = opening
        current = stop
    return out


def verify_midnight(day, daily_open):
    start = midnight(day)
    # The minute candle is ONLY a cross-check. Never use it as the stored price.
    minute = candle_opens(start, start + dt.timedelta(minutes=1), 60)
    if minute.get(int(start.timestamp())) != daily_open:
        raise RuntimeError(f'{day}: daily opening price {daily_open} does not match verified midnight minute open {minute.get(int(start.timestamp()))}')


def fear_greed(limit):
    payload = fetch_json(f'https://api.alternative.me/fng/?limit={limit}&format=json')
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), list) or payload.get('metadata', {}).get('error'):
        raise RuntimeError('Invalid Alternative.me response')
    out = {}
    for item in payload['data']:
        ts = int(item['timestamp'])
        day = dt.datetime.fromtimestamp(ts, UTC).date()
        value = int(item['value'])
        if str(value) != str(item['value']) or not 0 <= value <= 100 or (day in out and out[day] != value):
            raise RuntimeError(f'Invalid or conflicting Fear & Greed reading: {day}')
        out[day] = value
    return out


def complete(data, day):
    i = (day - START).days
    return 0 <= i < len(data['c']) and i < len(data['g']) and data['c'][i] is not None and data['g'][i] is not None


def load_dashboard():
    original = HTML.read_text(encoding='utf-8')
    match = re.search(r'(?m)^const D=(\{[^\n]*\});$', original)
    if not match or 'id="btc-update-status"' not in original:
        raise RuntimeError('Missing dashboard data or status marker')
    old = json.loads(match.group(1))
    if old.get('start') != START.isoformat() or not all(k in old for k in ('c','g','s')):
        raise RuntimeError('Unexpected dashboard data structure')
    return original, match, old


def snapshot(first, target, pool):
    # Always refetch BOTH sources; never retain one side from an earlier poll.
    btc_task = pool.submit(coinbase_opens, first, target)
    fg_task = pool.submit(fear_greed, max(3, (target-first).days+2))
    btc, fg = btc_task.result(), fg_task.result()
    days = [first + dt.timedelta(days=i) for i in range((target-first).days+1)]
    if any(day not in btc or day not in fg for day in days):
        missing = [f'{day}: BTC={day in btc}, F&G={day in fg}' for day in days if day not in btc or day not in fg]
        raise RuntimeError('Missing matched source readings: ' + '; '.join(missing))
    return {day: (btc[day], fg[day]) for day in days}


def publish(original, match, old, first, target, verified):
    expected = {first + dt.timedelta(days=i) for i in range((target-first).days+1)}
    if set(verified) != expected:
        raise RuntimeError('Refusing partial daily publication')
    dates = [START + dt.timedelta(days=i) for i in range((target-START).days+1)]
    new = dict(old)
    for key, pos in [('c', 0), ('g', 1)]:
        new[key] = [float(verified[d][pos]) if key == 'c' and d in verified else
                    verified[d][pos] if d in verified else
                    old[key][i] if i < len(old[key]) else None for i, d in enumerate(dates)]
    if not complete(new, target):
        raise RuntimeError('Refusing incomplete daily publication')
    if new['c'] == old['c'] and new['g'] == old['g'] and '{"waiting":false}' in original:
        print(f'Already verified through {target}; no HTML changes', flush=True)
        return
    for d in sorted(verified):
        i = (d-START).days
        old_pair = (old['c'][i] if i < len(old['c']) else None, old['g'][i] if i < len(old['g']) else None)
        new_pair = (new['c'][i], new['g'][i])
        if old_pair != new_pair:
            print(f'{d}: {old_pair} -> verified {new_pair}', flush=True)
    new['s'] = []; new['thr'] = []; new['rej'] = []
    updated = original[:match.start()] + 'const D=' + json.dumps(new, separators=(',',':'), allow_nan=False) + ';' + original[match.end():]
    updated, n = re.subn(r'(<script id="btc-update-status" type="application/json">).*?(</script>)', lambda m: m.group(1)+'{"waiting":false}'+m.group(2), updated, count=1)
    if n != 1:
        raise RuntimeError('Missing status marker')
    updated, n = re.subn(r'<div class="sub">Updated through .*?</div>', f'<div class="sub">Updated through {target.isoformat()} (UTC daily opens). BTC/USD: Coinbase Exchange 1-day candles (UTC), open. Fear &amp; Greed: Alternative.me dated historical API. Missing sentiment dates remain unavailable. Signals recalculated in the browser from these inputs.</div>', updated, count=1)
    if n != 1:
        raise RuntimeError('Missing coverage marker')
    marker = '(function recalculateSignals(){'
    if original.count(marker) != 1 or updated.count(marker) != 1 or original.split(marker,1)[1].split('})();',1)[0] != updated.split(marker,1)[1].split('})();',1)[0]:
        raise RuntimeError('Signal calculation code changed unexpectedly')
    if HTML.read_text(encoding='utf-8') != original:
        raise RuntimeError('HTML changed during verification; refusing overwrite')
    # Atomic replacement: no partially written HTML file.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=HTML.parent, delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, HTML.stat().st_mode & 0o777)
        os.replace(tmp, HTML)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()
    print(f'Both verified daily observations written locally through {target}', flush=True)


def refresh(target):
    original, match, old = load_dashboard()
    if max(len(old['c']), len(old['g'])) > (target-START).days+1:
        raise RuntimeError('Dashboard contains a later date; refusing to truncate existing data')
    first = max(START, min(target - dt.timedelta(days=AUDIT_DAYS-1), START + dt.timedelta(days=min(len(old['c']), len(old['g'])))))
    while first > START and not complete(old, first-dt.timedelta(days=1)):
        first -= dt.timedelta(days=1)
    # Never verify a midnight minute candle before the minute has completed.
    not_before = midnight(target) + dt.timedelta(minutes=1)
    wait = (not_before - dt.datetime.now(UTC)).total_seconds()
    if wait > 0:
        print(f'Waiting until {not_before.isoformat()} for completed cross-check candle', flush=True)
        time.sleep(wait)
    deadline = time.monotonic() + POLL_SECONDS
    previous = None
    checked = set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        while time.monotonic() < deadline:
            tick = time.monotonic()
            try:
                current = snapshot(first, target, pool)
                if previous == current:
                    # Cross-check every date in the recent audit window, including existing rows.
                    # Reuse only independently verified (date, price) pairs within this run.
                    for day, (price, _) in current.items():
                        if (day, price) not in checked:
                            verify_midnight(day, price)
                            checked.add((day, price))
                            time.sleep(0.15)
                    # Fetch both sources again AFTER cross-checking; never publish a stale snapshot.
                    final = snapshot(first, target, pool)
                    if final == current:
                        publish(original, match, old, first, target, final)
                        return
                    current = final
                previous = current
                print(f'{target}: complete paired snapshot; awaiting independent repeat verification', flush=True)
            except Exception as exc:
                previous = None
                print(f'{target}: verification failed; no publication: {exc}', flush=True)
            time.sleep(max(0, POLL-(time.monotonic()-tick)))
    raise RuntimeError('Matched verified daily data unavailable; HTML left unchanged; next scheduled run retries')


def main():
    now = dt.datetime.now(UTC)
    # Manual runs always revalidate today's readings, even when a row already exists.
    refresh(now.date())
    # Preserve the existing scheduled near-midnight polling behavior. A manual run
    # repairs the current UTC date immediately, rather than waiting for tomorrow.
    if os.getenv('GITHUB_EVENT_NAME') == 'schedule' and now.hour >= 22:
        refresh(now.date() + dt.timedelta(days=1))


if __name__ == '__main__':
    main()
