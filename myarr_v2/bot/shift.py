"""bot/shift.py — Shift reconciliation (start shift / end shift).

Agreed 2026-11-07: production-based accounting, no tolerance threshold,
prompt once at shift end for residual explanation, save to
shift_reconciliations. Wall-clock time is used only for ordering events,
never for duration.

RESIDUAL MATH
  usable_min       = shift length - lunch (from line_events if present)
  production_time  = (actual - scrap) / rate * 60   (rate in units/hour)
  scrap_time       = scrap / rate * 60
  downtime_min     = sum of downtime_events + unplanned maintenance
  residual_min     = usable - production_time - scrap_time - downtime

If |residual| < 0.5, treat as balanced. Otherwise prompt once.

A01, agreed 2026-11-23. A run whose SKU has no rate on its line is not scored
at an invented 600.0. If any run in the window is unrated then production_time,
scrap_time and residual_min are unknown: they are reported as an em dash naming
the SKU and the line, and no reason is asked, because there is no number to
explain. Actual, scrap, good and FTQ still report, because none of them needs a
rate.
"""
import json
from datetime import datetime, timedelta

from . import db


# A65, agreed 2026-11-29. These were hardcoded 7/15/23 while the settings table
# carried shift_1_start through shift_3_end the whole time. app.py was taught to
# read them on 2026-11-20 (A07) and this file was not, so a plant that changed its
# shift times watched the web pages follow and the bot not.
#
# The codes are bare digits because that is what hourly_runs.shift already holds:
# all 6,323 rows in the home dataset are '1', '2' or '3'. The bot wrote 'S1',
# which no shift report can read -- line_report falls back to shift 1 for any
# non-digit -- so a bot-logged hour would have been filed under shift one
# whatever time it happened. There is no 'S1' row in the data at all.
SHIFTS = {
    '1': ('07:00', '15:00'),
    '2': ('15:00', '23:00'),
    '3': ('23:00', '07:00'),
}
RESIDUAL_EPSILON = 0.5


def _hm(value):
    """'07:00', '7:0' or 7 -> '07:00'. None when it cannot be read."""
    if value is None:
        return None
    text = str(value).strip()
    if ':' not in text:
        text = text + ':00'
    hh, _, mm = text.partition(':')
    try:
        return '%02d:%02d' % (int(hh), int(mm or 0))
    except ValueError:
        return None


def _shift_bounds(conn=None):
    """Start and end per shift code: settings first, the defaults as fallback."""
    bounds = {}
    for code, (default_start, default_end) in SHIFTS.items():
        start = end = None
        if conn is not None:
            start = _hm(db.setting(conn, 'shift_%s_start' % code, None))
            end = _hm(db.setting(conn, 'shift_%s_end' % code, None))
        bounds[code] = (start or default_start, end or default_end)
    return bounds


def _normalise_code(value):
    """'3', 'S3', 's3' -> '3'. None when it is not a shift code."""
    text = str(value or '').strip().upper()
    if text.startswith('S'):
        text = text[1:]
    return text if text in SHIFTS else None


def current_shift_code(now=None, conn=None):
    now = now or datetime.now()
    hhmm = now.strftime('%H:%M')
    for code, (start, end) in sorted(_shift_bounds(conn).items()):
        if start <= end:
            if start <= hhmm < end:
                return code
        else:
            if hhmm >= start or hhmm < end:
                return code
    return '1'


def shift_window(shift_code, day, conn=None):
    d = datetime.fromisoformat(day + 'T00:00:00')
    start_s, end_s = _shift_bounds(conn).get(
        _normalise_code(shift_code) or '1', ('07:00', '15:00'))
    sh, sm = [int(x) for x in start_s.split(':')]
    eh, em = [int(x) for x in end_s.split(':')]
    start = d.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end = d.replace(hour=eh, minute=em, second=0, microsecond=0)
    if end <= start:
        end += timedelta(days=1)
    return start, end


def _format_minutes(m):
    if m is None:
        return '—'
    neg = m < 0
    m = abs(m)
    h = int(m // 60)
    r = int(round(m % 60))
    # A84, found by the walk-through test. 479.96 minutes rendered as "7h 60m"
    # because the remainder rounded up to 60 and nothing carried it. A shift
    # reconciliation that reads 7h 60m is a number a manager stops trusting,
    # and the arithmetic behind it was right all along.
    if r >= 60:
        h += 1
        r = 0
    if h == 0:
        s = f"{r} min"
    elif r == 0:
        s = f"{h}h"
    else:
        s = f"{h}h {r}m"
    return f"-{s}" if neg else s


def compute_reconciliation(conn, line_id, shift_code, day):
    start, end = shift_window(shift_code, day, conn)

    runs = conn.execute("""
        SELECT r.units_filled, r.scrap_units, r.duration_min, j.sku_id
        FROM hourly_runs r
        JOIN jobs j ON r.job_id = j.id
        WHERE r.line_id=?
          AND r.recorded_at >= ? AND r.recorded_at < ?
          AND (r.superseded IS NULL OR r.superseded=0)
    """, (line_id, start.isoformat(), end.isoformat())).fetchall()

    # Agreed 2026-11-13: score each run at its own rate.
    # The old code took the first run's rate for the entire shift.
    # Agreed 2026-11-23: an unrated run is skipped, not scored at 600.0.
    actual = 0
    scrap = 0
    production_time = 0.0
    scrap_time = 0.0
    weighted_rate_sum = 0.0
    weighted_min = 0.0
    distinct_rates = set()
    unrated_min = 0.0
    unrated_skus = []
    for r in runs:
        units = r['units_filled'] or 0
        s_ = r['scrap_units'] or 0
        actual += units
        scrap += s_
        dur = r['duration_min'] or 60
        run_rate = db.ideal_rate(conn, line_id, r['sku_id'])
        if not run_rate:
            unrated_min += dur
            label = db.sku_label(conn, r['sku_id'])
            if label not in unrated_skus:
                unrated_skus.append(label)
            continue
        production_time += ((units - s_) / run_rate) * 60.0
        scrap_time += (s_ / run_rate) * 60.0
        weighted_rate_sum += dur * run_rate
        weighted_min += dur
        distinct_rates.add(run_rate)
    rate_missing = None
    if unrated_skus:
        # One unrated run makes the production-time total unknown for the whole
        # window: scoring the rest and calling the difference a residual would
        # charge the unrated hours to nothing and report it as fact.
        rate = None
        production_time = None
        scrap_time = None
        rate_missing = (
            "no rate on Line %d for %s (%d of %d recorded minutes unrated)"
            % (line_id, ', '.join(unrated_skus), int(unrated_min),
               int(unrated_min + weighted_min)))
    else:
        rate = (weighted_rate_sum / weighted_min) if weighted_min else None
    rate_mixed = len(distinct_rates) > 1

    good = actual - scrap

    dt = conn.execute("""
        SELECT SUM(d.minutes) AS m FROM downtime_events d
        JOIN hourly_runs r ON d.run_id = r.id
        WHERE r.line_id=? AND r.recorded_at >= ? AND r.recorded_at < ?
    """, (line_id, start.isoformat(), end.isoformat())).fetchone()
    dt_events = (dt['m'] or 0) if dt else 0

    mt = conn.execute("""
        SELECT SUM(aggregate_actual_min) AS m FROM maintenance_events
        WHERE line_id=? AND started_at >= ? AND started_at < ?
          AND category='unplanned'
    """, (line_id, start.isoformat(), end.isoformat())).fetchone()
    dt_maint = (mt['m'] or 0) if mt else 0
    downtime = dt_events + dt_maint

    lunch = 0.0
    for le in conn.execute("""
        SELECT started_at, ended_at FROM line_events
        WHERE line_id=? AND state='lunch'
          AND started_at >= ? AND started_at < ?
          AND ended_at IS NOT NULL
    """, (line_id, start.isoformat(), end.isoformat())).fetchall():
        try:
            lunch += (datetime.fromisoformat(le['ended_at'])
                      - datetime.fromisoformat(le['started_at'])
                      ).total_seconds() / 60.0
        except Exception:
            pass

    shift_len = (end - start).total_seconds() / 60.0
    usable = shift_len - lunch

    # production_time and scrap_time are computed per run above, and are None
    # when any run in the window had no rate (A01).
    if production_time is None:
        residual = None
    else:
        residual = usable - production_time - scrap_time - downtime
    ftq_pct = (good / actual * 100.0) if actual else 0.0

    return {
        'line_id': line_id, 'shift_date': day, 'shift_code': shift_code,
        'usable_min': usable, 'actual_units': actual, 'scrap_units': scrap,
        'good_units': good, 'downtime_min': downtime,
        'production_time_min': production_time, 'scrap_time_min': scrap_time,
        'residual_min': residual, 'rate': rate, 'rate_mixed': rate_mixed,
        'rate_missing': rate_missing,
        'ftq_pct': ftq_pct,
        'run_count': len(runs),
    }


def _save(conn, rec, explanation):
    conn.execute("""
        INSERT INTO shift_reconciliations
        (line_id, shift_date, shift_code, usable_min, actual_units, scrap_units,
         downtime_min, production_time_min, scrap_time_min, residual_min,
         explanation, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        rec['line_id'], rec['shift_date'], rec['shift_code'], rec['usable_min'],
        rec['actual_units'], rec['scrap_units'], rec['downtime_min'],
        rec['production_time_min'], rec['scrap_time_min'], rec['residual_min'],
        explanation, datetime.now().isoformat()))
    conn.commit()


def _report(rec, line_name):
    lines = [
        f"Line {rec['line_id']} ({line_name}) — S{rec['shift_code']} reconciliation",
        "",
        f"Usable:      {_format_minutes(rec['usable_min'])}",
        f"Actual:      {rec['actual_units']:,} units",
        f"Scrap:       {rec['scrap_units']:,} units",
        f"Good:        {rec['good_units']:,} units (FTQ {rec['ftq_pct']:.1f}%)",
        "",
        f"Production:  {_format_minutes(rec['production_time_min'])}",
        f"Downtime:    {_format_minutes(rec['downtime_min'])}",
    ]
    if rec.get('rate_missing'):
        lines.append(f"Residual:    — {rec['rate_missing']}.")
        lines.append("             Production time and the residual are not computed.")
    elif abs(rec['residual_min']) < RESIDUAL_EPSILON:
        lines.append("Residual:    balanced")
    else:
        lines.append(f"Residual:    {rec['residual_min']:+.1f} min unaccounted")
    return "\n".join(lines)


def h_start_shift(conn, s, text, user):
    line_id = db.derive_line(conn, None, s, user)
    shift_code = current_shift_code(conn=conn)
    s.set('shift', shift_code)
    s.set('shift_hour', 1)
    s.set('line_id', line_id)
    s.save()
    line = conn.execute("SELECT name FROM lines WHERE id=?", (line_id,)).fetchone()
    name = line['name'] if line else f"Line {line_id}"
    return f"Shift {shift_code} started on Line {line_id} ({name}). Hour counter reset to 1."


def h_end_shift(conn, s, text, user, now=None):
    line_id = db.derive_line(conn, None, s, user)
    now = now or datetime.now()
    shift_code = _normalise_code(s.get('shift')) or current_shift_code(now=now, conn=conn)
    day = now.strftime('%Y-%m-%d')
    # A66, agreed 2026-11-29. Ending the night shift at 00:30 used today's date,
    # so the window was tonight's 23:00 to tomorrow's 07:00 -- entirely in the
    # future. The query found nothing and reported "No production logged" for a
    # shift that had just been worked. If this shift's window has not started yet
    # today, the one being closed began yesterday.
    start, _end = shift_window(shift_code, day, conn)
    if start > now:
        day = (now - timedelta(days=1)).strftime('%Y-%m-%d')

    rec = compute_reconciliation(conn, line_id, shift_code, day)
    if rec['run_count'] == 0:
        return f"No production logged for Line {line_id} on {shift_code} today."

    line = conn.execute("SELECT name FROM lines WHERE id=?", (line_id,)).fetchone()
    name = line['name'] if line else f"Line {line_id}"
    report = _report(rec, name)

    if rec['residual_min'] is None:
        # A01, agreed 2026-11-23: with no rate there is no residual to explain,
        # so there is no question to ask. The shift closes and the record says
        # why the number is absent. Asking "you are unaccounted for ... minutes"
        # about a number that does not exist is the failure this fixes.
        _save(conn, rec, 'Residual not computed: ' + rec['rate_missing'] + '.')
        s.set('shift', None)
        s.set('shift_hour', 1)
        s.save()
        return report + "\n\nShift closed. The residual is not recorded: " \
            + rec['rate_missing'] + "."

    if abs(rec['residual_min']) < RESIDUAL_EPSILON:
        _save(conn, rec, 'Balanced.')
        s.set('shift', None)
        s.set('shift_hour', 1)
        s.save()
        return report + "\n\nShift closed. Balanced."

    s.set('state', 'awaiting_shift_reason')
    s.set('pending_text', json.dumps({'rec': rec, 'line_name': name}))
    s.save()
    return report + f"\n\nYou are unaccounted for {rec['residual_min']:+.1f} minutes. What happened?"


def cont_shift_reason(conn, s, text, user):
    reason = (text or '').strip()
    if not reason:
        return "Please provide a reason, or say 'unknown'."
    try:
        payload = json.loads(s.get('pending_text') or '{}')
        rec = payload.get('rec', {})
        line_name = payload.get('line_name', '')
    except Exception:
        return "Session lost. Please run 'end shift' again."
    if not rec:
        return "Session lost. Please run 'end shift' again."

    _save(conn, rec, reason)
    report = _report(rec, line_name)
    s.set('state', 'idle')
    s.set('pending_text', None)
    s.set('shift', None)
    s.set('shift_hour', 1)
    s.save()
    return report + f"\n\nReason recorded: {reason}\n\nShift closed."
