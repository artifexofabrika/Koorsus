"""bot/changeover.py ? Changeover capture and per-step timing.

Whole-file rewrite 2026-11-14. The file had been patched five times in one
day and the two-job path of h_changeover_start had been orphaned into
cont_changeover_confirm by an anchor that matched the wrong region. This
is the clean version.

Agreed 2026-11-07: modular rewrite. Changeover is one concern.
Agreed 2026-11-14: yes/no confirmation for single-job suggestions.
Steps captured per station; aggregate actual is operator-stated wall
clock, never the sum of steps (steps overlap in packaging).

Commands:
    changeover job WO-A to WO-B     (start, two jobs)
    changeover WO-A                 (suggest next, yes/no)
    end changeover                  (begin the duration prompt)
    <N>                             (total minutes)
    <N>                             (each step, in order)
"""
import json
from datetime import datetime

from . import db
from parsers import parse_all_job_numbers, parse_float

VARIANCE_THRESHOLD = 5.0


def _resolve_job(conn, job_no):
    r = conn.execute("SELECT * FROM jobs WHERE job_number=?", (job_no,)).fetchone()
    return dict(r) if r else None


def _log_bom_changes(conn, co_id, from_sku, to_sku):
    """Insert a co_event_changes row for every component whose value differs."""
    from_bom = {r['component_type_id']: r['component_value']
                for r in conn.execute(
                    "SELECT component_type_id, component_value FROM sku_bom WHERE sku_id=?",
                    (from_sku,)).fetchall()}
    to_bom = {r['component_type_id']: r['component_value']
              for r in conn.execute(
                  "SELECT component_type_id, component_value FROM sku_bom WHERE sku_id=?",
                  (to_sku,)).fetchall()}
    # A69, agreed 2026-11-29. This walked the source BOM only, so a component
    # that has to be ADDED during the changeover -- on the new SKU and not on
    # the old one -- produced no row at all. The one change the operator most
    # needs telling about was the one the record could not hold.
    # The union of both sides now, with NULL where a side has nothing; the
    # changeover page already renders a missing side as '-'.
    for ct_id in sorted(set(from_bom) | set(to_bom)):
        from_val = from_bom.get(ct_id)
        to_val = to_bom.get(ct_id)
        if to_val != from_val:
            conn.execute(
                "INSERT INTO co_event_changes (event_id, component_type_id, from_value, to_value) "
                "VALUES (?,?,?,?)",
                (co_id, ct_id, from_val, to_val))
    conn.commit()


def _start_changeover(conn, s, fj, tj, user):
    """Create the co_event, log BOM changes, transition line, save session."""
    proc = conn.execute(
        "SELECT * FROM co_procedures_v2 WHERE line_id=? AND from_sku_id=? AND to_sku_id=?",
        (fj['line_id'], fj['sku_id'], tj['sku_id'])).fetchone()
    proc_id = proc['id'] if proc else None
    now = datetime.now()

    cur = conn.execute(
        "INSERT INTO co_events (procedure_id, line_id, started_at, from_job_number, "
        "to_job_number, from_job_id, to_job_id, source) VALUES (?,?,?,?,?,?,?,?)",
        (proc_id, fj['line_id'], now.isoformat(), fj['job_number'],
         tj['job_number'], fj['id'], tj['id'], 'telegram'))
    conn.commit()
    co_id = cur.lastrowid

    _log_bom_changes(conn, co_id, fj['sku_id'], tj['sku_id'])
    db.transition_line(conn, fj['line_id'], 'changeover', co_event_id=co_id,
                       user_id=user['id'] if user else None)

    s.set('active_changeover_id', co_id)
    s.set('active_job_id', None)
    s.set('pending_job_id', None)
    s.set('pending_target_job_id', tj['id'])
    s.set('line_id', fj['line_id'])
    s.set('state', 'idle')
    s.save()

    t = now.strftime('%H:%M')
    if proc:
        return (f"Changeover started at {t}: {fj['job_number']} -> "
                f"{tj['job_number']}. Say 'end changeover' when done.")
    return (f"Changeover started at {t}: {fj['job_number']} -> "
            f"{tj['job_number']}. No procedure on file ? will record actual time only.")


def h_changeover_start(conn, s, text, user):
    jobs = parse_all_job_numbers(text)

    # Two jobs named: start immediately.
    if len(jobs) >= 2:
        fj = _resolve_job(conn, jobs[0])
        if not fj:
            return f"No job found for '{jobs[0]}'."
        tj = _resolve_job(conn, jobs[1])
        if not tj:
            return f"No job found for '{jobs[1]}'."
        return _start_changeover(conn, s, fj, tj, user)

    # One job named: suggest the next scheduled on the same line, yes/no.
    if len(jobs) == 1:
        fj = _resolve_job(conn, jobs[0])
        if not fj:
            return f"No job found for '{jobs[0]}'."
        nxt = conn.execute(
            "SELECT id, job_number FROM jobs WHERE line_id=? "
            "AND status IN ('scheduled','running') "
            "AND id != ? ORDER BY scheduled_start LIMIT 1",
            (fj['line_id'], fj['id'])).fetchone()
        if not nxt:
            return ("No next job scheduled on Line " + str(fj['line_id'])
                    + ". Say 'changeover " + jobs[0] + " to <target job>'.")
        s.set('state', 'awaiting_changeover_confirm')
        s.set('pending_text', json.dumps({
            'from_job': jobs[0],
            'to_job': nxt['job_number'],
            'line_id': fj['line_id'],
        }))
        s.set('pending_job_id', fj['id'])
        s.set('pending_target_job_id', nxt['id'])
        s.save()
        return ("Next scheduled on Line " + str(fj['line_id']) + " is "
                + nxt['job_number'] + ". Change over from " + jobs[0]
                + " to " + nxt['job_number'] + "? Yes or no.")

    # No job named.
    return ("Changeover needs two jobs. Say: 'changeover <from job> to <to job>'.")


def cont_changeover_confirm(conn, s, text, user):
    low = (text or '').strip().lower()
    from_id = s.get('pending_job_id')
    to_id = s.get('pending_target_job_id')
    from_job = None
    to_job = None
    if from_id and to_id:
        fr = conn.execute("SELECT job_number FROM jobs WHERE id=?", (from_id,)).fetchone()
        tr = conn.execute("SELECT job_number FROM jobs WHERE id=?", (to_id,)).fetchone()
        if fr and tr:
            from_job = fr['job_number']
            to_job = tr['job_number']
    if not from_job or not to_job:
        try:
            p = json.loads(s.get('pending_text') or '')
            from_job = from_job or p.get('from_job')
            to_job = to_job or p.get('to_job')
        except Exception:
            pass
    s.set('state', 'idle')
    s.set('pending_text', None)
    s.set('pending_job_id', None)
    s.set('pending_target_job_id', None)
    s.save()
    if not from_job or not to_job:
        return ("I lost track of the changeover. Say 'changeover <from> to <to>' to restart.")
    if low in ('yes', 'y', 'yeah', 'yep', 'sure', 'ok', 'okay', 'confirm', 'go',
               'yup', 'do it', 'proceed', 'affirmative', 'correct', 'right', 'roger'):
        result = h_changeover_start(conn, s, 'changeover ' + from_job + ' to ' + to_job, user)
        if not result or not str(result).strip():
            return ("Changeover from " + from_job + " to " + to_job
                    + " attempted. Say 'status line' to verify.")
        return result
    if low in ('no', 'n', 'nope', 'cancel', 'stop', 'never', 'abort', 'negative', 'skip'):
        return ("Changeover cancelled. Line state unchanged. "
                "Say 'changeover <from> to <to>' to try a different job.")
    return ("Say yes to change over from " + from_job + " to " + to_job
            + ", or no to cancel.")


def h_end_changeover(conn, s, text, user):
    if not s.get('active_changeover_id'):
        return "No active changeover. Start one first."
    s.set('state', 'awaiting_co_minutes')
    s.save()
    return "Total minutes for the changeover?"


def cont_co_minutes(conn, s, text, user):
    mins = parse_float(text)
    if mins is None:
        return "Just a number, please. Total minutes?"
    s.set('co_total_min', float(mins))
    ev = conn.execute("SELECT * FROM co_events WHERE id=?",
                      (s.get('active_changeover_id'),)).fetchone()
    if not ev or not ev['procedure_id']:
        return finish_co(conn, s)
    s.set('pending_step_idx', 0)
    s.set('state', 'awaiting_co_step')
    s.save()
    return ask_next_co_step(conn, s)


def ask_next_co_step(conn, s):
    ev = conn.execute("SELECT * FROM co_events WHERE id=?",
                      (s.get('active_changeover_id'),)).fetchone()
    if not ev:
        s.clear()
        return "Changeover lost. Start over."
    steps = conn.execute(
        "SELECT id, step_name, station FROM co_steps_v2 WHERE procedure_id=? ORDER BY seq",
        (ev['procedure_id'],)).fetchall()
    idx = s.get('pending_step_idx') or 0
    if idx >= len(steps):
        return finish_co(conn, s)
    st = dict(steps[idx])
    return f"Minutes for {st['step_name']} ({st['station']})? [{idx+1}/{len(steps)}]"


def cont_co_step(conn, s, text, user):
    mins = parse_float(text)
    if mins is None:
        return "Just a number, please. Minutes for this step?"
    ev_id = s.get('active_changeover_id')
    ev = conn.execute("SELECT * FROM co_events WHERE id=?", (ev_id,)).fetchone()
    if not ev:
        s.clear()
        return "Changeover lost. Start over."
    steps = conn.execute(
        "SELECT id FROM co_steps_v2 WHERE procedure_id=? ORDER BY seq",
        (ev['procedure_id'],)).fetchall()
    idx = s.get('pending_step_idx') or 0
    if idx < len(steps):
        conn.execute(
            "INSERT INTO co_event_steps (event_id, step_id, actual_min) VALUES (?,?,?)",
            (ev_id, steps[idx]['id'], mins))
        conn.commit()
    s.set('pending_step_idx', idx + 1)
    s.save()
    return ask_next_co_step(conn, s)


def finish_co(conn, s):
    ev_id = s.get('active_changeover_id')
    wall_clock = s.get('co_total_min')
    if wall_clock is None:
        wall_clock = conn.execute(
            "SELECT SUM(actual_min) FROM co_event_steps WHERE event_id=?",
            (ev_id,)).fetchone()[0] or 0.0
    now = datetime.now()
    conn.execute(
        "UPDATE co_events SET aggregate_actual_min=?, ended_at=? WHERE id=?",
        (wall_clock, now.isoformat(), ev_id))
    conn.commit()

    ev = conn.execute(
        "SELECT e.*, p.aggregate_standard_min FROM co_events e "
        "LEFT JOIN co_procedures_v2 p ON p.id=e.procedure_id WHERE e.id=?",
        (ev_id,)).fetchone()
    std = ev['aggregate_standard_min'] if ev else None
    steps = conn.execute(
        "SELECT st.step_name, st.standard_min, es.actual_min "
        "FROM co_event_steps es JOIN co_steps_v2 st ON st.id=es.step_id "
        "WHERE es.event_id=?", (ev_id,)).fetchall()
    deltas = [(r['step_name'], r['actual_min'] - r['standard_min'])
              for r in steps if r['standard_min'] is not None and r['actual_min'] is not None]
    best = min(deltas, key=lambda x: x[1]) if deltas else None
    worst = max(deltas, key=lambda x: x[1]) if deltas else None

    s.set('pending_step_idx', None)
    s.set('co_total_min', None)
    s.set('active_changeover_id', None)
    s.set('state', 'idle')
    s.save()

    if std is None:
        msg = f"Changeover saved. Actual: {wall_clock:.0f} min. No standard on file."
    else:
        var = wall_clock - std
        flag = 'FLAG' if var > VARIANCE_THRESHOLD else 'OK'
        msg = f"Changeover saved. Total {wall_clock:.0f}m vs {std:.0f}m std ({var:+.0f}m) [{flag}]."
        if best and worst and best[0] != worst[0] and (best[1] < 0 or worst[1] > 0):
            msg += f" Best: {best[0]} {best[1]:+.0f}m. Worst: {worst[0]} {worst[1]:+.0f}m."

    line_id = ev['line_id'] if ev else (s.get('line_id') or 1)
    target_job_id = ev['to_job_id'] if ev else None
    # Agreed 2026-11-14: changeover ends when the new job starts. Transition
    # the line to production on the target job, not to idle. Otherwise the
    # spine shows idle, reconcile_session clears active_job_id, and the next
    # 'record H1' has nothing to resolve against.
    if target_job_id:
        tj = conn.execute("SELECT job_number FROM jobs WHERE id=?", (target_job_id,)).fetchone()
        if tj:
            conn.execute("UPDATE jobs SET status='running' WHERE id=?", (target_job_id,))
            conn.commit()
            db.transition_line(conn, line_id, 'production', job_id=target_job_id, user_id=None)
            s.set('active_job_id', target_job_id)
            s.set('line_id', line_id)
            s.set('shift_hour', 1)
            s.save()
            msg += f"\nLine {line_id} now in production on {tj['job_number']}. Log with 'record H1' when ready."
        else:
            db.transition_line(conn, line_id, 'idle', user_id=None)
    else:
        db.transition_line(conn, line_id, 'idle', user_id=None)
    return msg
