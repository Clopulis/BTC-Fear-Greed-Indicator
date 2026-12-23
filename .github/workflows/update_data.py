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
POLL = 10
AUDIT_DAYS = 30
POLL_SECONDS = max(60, min(int(os.getenv('BTC_POLL_SECONDS') or 8 * 60), 5 * 3600))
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
    # Fetch both official sources independently. A missing value on one side
    # must not erase a valid observation from the other side.
    btc_task = pool.submit(coinbase_opens, first, target)
    fg_task = pool.submit(fear_greed, max(3, (target-first).days+2))
    btc, fg = btc_task.result(), fg_task.result()
    days = {first + dt.timedelta(days=i) for i in range((target-first).days+1)}
    return {
        'btc': {day: value for day, value in btc.items() if day in days},
        'fg': {day: value for day, value in fg.items() if day in days},
    }


def stable_snapshot(previous, current):
    # Require independent repeat agreement for each source. A source that is
    # absent or unstable remains null; it is never paired with another date.
    btc = {day: value for day, value in current['btc'].items()
           if previous['btc'].get(day) == value}
    fg = {day: value for day, value in current['fg'].items()
          if previous['fg'].get(day) == value}
    pairs = {day: (btc[day], fg[day]) for day in btc.keys() & fg.keys()}
    return btc, fg, pairs


def publish(original, match, old, first, target, verified,
            verified_btc=None, verified_fg=None, scheduled=False):
    expected = {first + dt.timedelta(days=i) for i in range((target-first).days+1)}
    old_len = len(old['c'])
    if len(old['g']) != old_len:
        raise RuntimeError('BTC and Fear & Greed arrays have different lengths')
    if verified_btc is None:
        verified_btc = {d: pair[0] for d, pair in verified.items()}
    if verified_fg is None:
        verified_fg = {d: pair[1] for d, pair in verified.items()}

    target_complete = target in verified
    if not scheduled:
        required = {target} | {d for d in expected if (d-START).days >= old_len}
        if not required <= set(verified) <= expected:
            raise RuntimeError('Refusing manual publication without all required same-date pairs')

    dates = [START + dt.timedelta(days=i) for i in range((target-START).days+1)]
    new = dict(old)
    if scheduled:
        new['c'] = list(old['c'])
        new['g'] = list(old['g'])
        # Keep already-published history untouched. Newly elapsed dates are
        # finalized independently; a missing source is stored as JSON null.
        last_to_append = target if target_complete else target - dt.timedelta(days=1)
        last_index = (last_to_append - START).days
        for i in range(old_len, last_index + 1):
            day = START + dt.timedelta(days=i)
            btc_value = verified_btc.get(day)
            fg_value = verified_fg.get(day)
            new['c'].append(float(btc_value) if btc_value is not None else None)
            new['g'].append(fg_value if fg_value is not None else None)
        # If a previous version left today's row partial, allow only today's
        # row to become complete after both official readings are verified.
        target_index = (target - START).days
        if target_complete and target_index < old_len and not complete(old, target):
            new['c'][target_index] = float(verified_btc[target])
            new['g'][target_index] = verified_fg[target]
    else:
        # Preserve the existing manual 30-day correction audit. It can backfill
        # a formerly missing historical F&G value, but only from a verified pair.
        new['c'] = [float(verified[d][0]) if d in verified else
                    old['c'][i] if i < len(old['c']) else None
                    for i, d in enumerate(dates)]
        new['g'] = [verified[d][1] if d in verified else
                    old['g'][i] if i < len(old['g']) else None
                    for i, d in enumerate(dates)]

    if len(new['c']) != len(new['g']):
        raise RuntimeError('Refusing publication with misaligned daily arrays')
    if target_complete and not complete(new, target):
        raise RuntimeError('Refusing incomplete daily publication')

    waiting = not target_complete
    status_value = '{"waiting":true}' if waiting else '{"waiting":false}'
    status_match = re.search(r'(?m)(<script id="btc-update-status" type="application/json">).*?(</script>)', original)
    if not status_match:
        raise RuntimeError('Missing status marker')
    current_status = status_match.group(0)
    last_stored = START + dt.timedelta(days=len(new['c'])-1)
    coverage_value = (f'<div class="sub">Updated through {last_stored.isoformat()} (UTC daily opens). '
                      'BTC/USD: Coinbase Exchange 1-day candles (UTC), open. '
                      'Fear &amp; Greed: Alternative.me dated historical API. '
                      'Missing sentiment dates remain unavailable. '
                      'Signals recalculated in the browser from these inputs.</div>')
    coverage_match = re.search(r'<div class="sub">Updated through .*?</div>', original)
    if not coverage_match:
        raise RuntimeError('Missing coverage marker')

    arrays_changed = new['c'] != old['c'] or new['g'] != old['g']
    status_changed = status_value not in current_status
    coverage_changed = coverage_value != coverage_match.group(0)
    if not arrays_changed and not status_changed and not coverage_changed:
        print(f'{target}: no new stable observations; still waiting for a complete same-date pair', flush=True)
        return False

    for i, day in enumerate(dates):
        if i >= len(new['c']):
            break
        old_pair = (old['c'][i] if i < old_len else None,
                    old['g'][i] if i < old_len else None)
        new_pair = (new['c'][i], new['g'][i])
        if old_pair != new_pair:
            if scheduled and i >= old_len and day < target:
                print(f'{day}: finalized independently; BTC open {"available" if new_pair[0] is not None else "missing"}, '
                      f'F&G {"available" if new_pair[1] is not None else "missing"}', flush=True)
            else:
                print(f'{day}: {old_pair} -> verified {new_pair}', flush=True)

    new['s'] = []; new['thr'] = []; new['rej'] = []
    updated = original[:match.start()] + 'const D=' + json.dumps(new, separators=(',',':'), allow_nan=False) + ';' + original[match.end():]
    updated, n = re.subn(r'(<script id="btc-update-status" type="application/json">).*?(</script>)',
                         lambda m: m.group(1)+status_value+m.group(2), updated, count=1)
    if n != 1:
        raise RuntimeError('Missing status marker')
    updated, n = re.subn(r'<div class="sub">Updated through .*?</div>', coverage_value, updated, count=1)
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
    if waiting:
        print(f'{target}: prior dates finalized; current date remains incomplete and will retry', flush=True)
    else:
        print(f'Both verified daily observations written locally through {target}', flush=True)
    return True


def set_pending(value):
    # Tells the workflow whether another check is still needed (new day not yet published).
    path = os.getenv('GITHUB_OUTPUT')
    if path:
        with open(path, 'a') as out:
            out.write(f'pending={"true" if value else "false"}\n')


def still_early():
    # Keep re-checking only during the first 8 hours of the UTC day.
    return dt.datetime.now(UTC).hour < 8


def refresh(target):
    original, match, old = load_dashboard()
    if len(old['c']) != len(old['g']):
        raise RuntimeError('BTC and Fear & Greed arrays have different lengths')
    if max(len(old['c']), len(old['g'])) > (target-START).days+1:
        raise RuntimeError('Dashboard contains a later date; refusing to truncate existing data')
    scheduled = os.getenv('GITHUB_EVENT_NAME') == 'schedule' or os.getenv('BTC_CHAIN') == 'true'
    # Routine scheduled checks begin at the first date not yet stored. Manual
    # refreshes retain the existing optional historical correction audit.
    first = min(target, START + dt.timedelta(days=len(old['c'])))
    if not scheduled:
        first = max(START, min(first, target - dt.timedelta(days=AUDIT_DAYS-1)))
        while first > START and not complete(old, first-dt.timedelta(days=1)):
            first -= dt.timedelta(days=1)
    # A pre-midnight scheduled run can already be ready at 00:00 UTC.
    wait = (midnight(target) - dt.datetime.now(UTC)).total_seconds()
    if wait > 0:
        print(f'Waiting until {midnight(target).isoformat()} for new UTC date', flush=True)
        time.sleep(wait)
    # Once today's complete pair is published, later scheduled runs skip data
    # requests; the existing notification sender still retains its own retry logic.
    if scheduled and complete(old, target) and '{"waiting":false}' in original:
        print(f'{target}: current UTC pair already published; proceeding to notification check', flush=True)
        set_pending(False)
        return
    deadline = time.monotonic() + POLL_SECONDS
    required = {target} | {first + dt.timedelta(days=i) for i in range((target-first).days+1)
                           if (first + dt.timedelta(days=i)-START).days >= len(old['c'])}
    previous = None
    stable_btc = {}; stable_fg = {}; stable_pairs = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        while time.monotonic() < deadline:
            if dt.datetime.now(UTC).date() != target:
                print(f'{target}: UTC date changed; no publication; next run checks current date', flush=True)
                set_pending(still_early())
                return
            tick = time.monotonic()
            try:
                current = snapshot(first, target, pool)
                if previous is not None:
                    stable_btc, stable_fg, stable_pairs = stable_snapshot(previous, current)
                    if target in stable_pairs and (scheduled or required <= stable_pairs.keys()):
                        if dt.datetime.now(UTC).date() != target:
                            print(f'{target}: UTC date changed during verification; no publication', flush=True)
                            set_pending(still_early())
                            return
                        publish(original, match, old, first, target, stable_pairs,
                                stable_btc, stable_fg, scheduled=scheduled)
                        set_pending(False)
                        return
                    if target not in stable_pairs:
                        print(f'{target}: waiting for independently verified Coinbase open and same-date Alternative.me reading', flush=True)
                    else:
                        missing = sorted(required - stable_pairs.keys())
                        print(f'{target}: waiting for required manual-audit pairs: {missing}', flush=True)
                else:
                    print(f'{target}: first independent source snapshot received; awaiting repeat verification', flush=True)
                previous = current
            except Exception as exc:
                previous = None
                stable_btc = {}; stable_fg = {}; stable_pairs = {}
                print(f'{target}: verification failed; no publication: {exc}', flush=True)
            time.sleep(max(0, min(POLL-(time.monotonic()-tick), deadline-time.monotonic())))

    if scheduled:
        # The current date is not appended unless its complete pair was verified.
        # Any elapsed dates before it are retained with nulls for unavailable sources.
        if previous is not None:
            publish(original, match, old, first, target, stable_pairs,
                    stable_btc, stable_fg, scheduled=True)
        print(f'{target}: no complete current-day pair yet; starting another check', flush=True)
        set_pending(still_early())
        return
    raise RuntimeError('Matched verified daily data unavailable; HTML left unchanged; next scheduled run retries')


def main():
    now = dt.datetime.now(UTC)
    # Only the designated warm-up run waits for midnight. No run refreshes two
    # dates before returning its artifact; other scheduled/manual runs check today.
    target = now.date()
    # Any scheduled run that starts after 21:00 UTC (GitHub often starts them late) is a midnight run:
    # it waits for 00:00 UTC, then keeps checking until the new day's data is published.
    if (os.getenv('GITHUB_EVENT_NAME') == 'schedule' or os.getenv('BTC_CHAIN') == 'true') and now.hour >= 21:
        global POLL_SECONDS
        target += dt.timedelta(days=1)
        POLL_SECONDS = max(POLL_SECONDS, 2 * 3600)
    refresh(target)


if __name__ == '__main__':
    main()
