"""tools/test_walk_job.py — one job, walked end to end, with the figures asserted.

This is the gate. Every other test proves one claim about one function; this one
proves that a job can be started, worked, interrupted for lunch, ended with a
variance reason and reconciled, and that the numbers at the end are the numbers
that were put in.

It drives the same entry points a person does: bot.dispatch for the messages and
Flask's test client for the floor form the tablet posts.

It never touches the live database. It copies /mnt/lake/myarra.db to a temporary
file first and points MYARRA_DB at the copy, so it is safe to run on the
appliance at any time.

    /home/jeeves/jeeves-env/bin/python3 tools/test_walk_job.py
    EXIT=0 the walk completes and every figure matches
    EXIT=1 it does not, and the failures are named
"""
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime

SOURCE = os.environ.get("MYARRA_SOURCE_DB", "/mnt/lake/myarra.db")
COPY = os.path.join(tempfile.gettempdir(), "walk_%d.db" % os.getpid())
shutil.copyfile(SOURCE, COPY)
os.environ["MYARRA_DB"] = COPY

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "myarr_v2"))

from bot import db as bdb
from bot.dispatch import dispatch

import app as A

JOB = "WO-2026-90001"
TODAY = datetime.now().strftime("%Y-%m-%d")

conn = bdb.connect()

# ---------------------------------------------------------------- fixture
seed_job = conn.execute("SELECT line_id, sku_id FROM jobs "
                        "WHERE status='completed' ORDER BY id LIMIT 1").fetchone()
line_id, sku_id = seed_job["line_id"], seed_job["sku_id"]

conn.execute("DELETE FROM jobs WHERE job_number=?", (JOB,))
conn.execute("DELETE FROM line_events WHERE line_id=? AND ended_at IS NULL", (line_id,))
conn.execute("DELETE FROM bot_sessions WHERE chat_id='walk'")
conn.execute("INSERT OR REPLACE INTO line_sku_rates (line_id, sku_id, ideal_rate) "
             "VALUES (?,?,9000)", (line_id, sku_id))
conn.execute("""INSERT INTO jobs (job_number, sku_id, line_id, target_quantity,
                                  scheduled_start, scheduled_end, status)
                VALUES (?,?,?,?,?,?, 'scheduled')""",
             (JOB, sku_id, line_id, 18000, TODAY + "T07:00:00", TODAY + "T15:00:00"))
conn.commit()

user = {"id": 1, "line_id": line_id, "name": "Walk Test"}
s = bdb.Session(conn, "walk")
client = A.app.test_client()
failures = []
shift_reply = [""]


def say(text, label):
    reply = dispatch(conn, s, text, user)
    print("\n[%s] >> %s" % (label, text))
    print("      %s" % str(reply).replace("\n", " | ")[:170])
    return reply


def status_of_job():
    return conn.execute("SELECT status, actual_start, actual_end, "
                        "completion_variance_reason, completion_flagged "
                        "FROM jobs WHERE job_number=?", (JOB,)).fetchone()


def open_event():
    return conn.execute("SELECT state, job_id FROM line_events WHERE line_id=? "
                        "AND ended_at IS NULL", (line_id,)).fetchone()


def hours():
    return conn.execute("SELECT period, units_filled, scrap_units, duration_min "
                        "FROM hourly_runs WHERE job_id="
                        "(SELECT id FROM jobs WHERE job_number=?) ORDER BY period",
                        (JOB,)).fetchall()


print("walking %s on Line %s, against a copy at %s" % (JOB, line_id, COPY))

# 1. start, and answer the minutes question
say("start %s" % JOB, "start")
mid = status_of_job()
print("      after start, before minutes: status=%s open event=%r"
      % (mid["status"], open_event()))
say("0", "minutes into hour")
if status_of_job()["status"] != "running":
    failures.append("job is not running after start")
ev = open_event()
if not ev or ev["state"] != "production":
    failures.append("line is not in production after start")

# 2. two hours; the second carries a downtime clause in the prompt's own style
say("running %s hour 1, 9000 units, 10 scrap" % JOB, "hour 1")
say("running %s hour 2, 8000 units, 5 scrap, 2 min filler jam" % JOB, "hour 2")

rows = hours()
print("\n      hours: %s" % [(r["period"], r["units_filled"], r["scrap_units"],
                              r["duration_min"]) for r in rows])
if len(rows) != 2:
    failures.append("expected 2 hours, found %d" % len(rows))
else:
    if (rows[0]["units_filled"], rows[0]["scrap_units"]) != (9000, 10):
        failures.append("hour 1 recorded %d/%d, expected 9000/10"
                        % (rows[0]["units_filled"], rows[0]["scrap_units"]))
    if (rows[1]["units_filled"], rows[1]["scrap_units"]) != (8000, 5):
        failures.append("hour 2 recorded %d/%d, expected 8000/5"
                        % (rows[1]["units_filled"], rows[1]["scrap_units"]))
    for r in rows:
        if r["duration_min"] != 60:
            failures.append("%s duration is %s, expected 60"
                            % (r["period"], r["duration_min"]))

dt = conn.execute("SELECT station, minutes FROM downtime_events WHERE run_id="
                  "(SELECT id FROM hourly_runs WHERE job_id="
                  " (SELECT id FROM jobs WHERE job_number=?) AND period='H2')",
                  (JOB,)).fetchone()
print("      downtime on H2: %s" % (dict(dt) if dt else None))
if not dt or dt["minutes"] != 2.0 or dt["station"] != "Filler":
    failures.append("the 2 min filler jam was not recorded as downtime")

# 3. the floor's lunch switch, posted exactly as the tablet posts it
form = {"action": "toggle", "state": "lunch", "line_id": str(line_id), "operator_id": ""}
client.post("/floor", data=form, follow_redirects=True)
if (open_event() or {})["state"] != "lunch":
    failures.append("the lunch switch did not put the line in lunch")
print("\n      lunch pressed  -> %r" % ((open_event() or {})["state"],))
client.post("/floor", data=form, follow_redirects=True)
print("      lunch released -> %r" % ((open_event() or {})["state"],))
if (open_event() or {})["state"] != "production":
    failures.append("pressing the switch again did not return the line to production")

# 4. end: gate, reason, minutes
reply = say("end %s" % JOB, "end")
if "reason" not in str(reply).lower():
    failures.append("the variance gate did not ask for a reason")
say("seamer belt slipped, ran slow after lunch", "reason")
say("0", "minutes so far")
st = status_of_job()
print("\n      job: status=%s flagged=%s" % (st["status"], st["completion_flagged"]))
if st["status"] != "completed":
    failures.append("job is %s after closing, expected completed" % st["status"])
if not st["actual_end"]:
    failures.append("actual_end was not set")
if not st["completion_variance_reason"]:
    failures.append("the variance reason was not stored")
ev = open_event()
if ev and ev["state"] == "production":
    failures.append("the line is still in production after the job closed")

# 5. shift close
shift_reply[0] = str(say("end shift", "end shift"))
if s.get("state") == "awaiting_shift_reason":
    shift_reply[0] = str(say("unknown", "shift reason"))

if "7h 60m" in shift_reply[0] or "60m" in shift_reply[0].split("Usable:")[-1][:12]:
    failures.append("the shift report prints a 60-minute remainder instead of carrying it")

# 6. the totals, and the pages that show them
tot = conn.execute("SELECT SUM(units_filled) u, SUM(scrap_units) s, SUM(duration_min) m "
                   "FROM hourly_runs WHERE job_id="
                   "(SELECT id FROM jobs WHERE job_number=?)", (JOB,)).fetchone()
print("\n      totals: %s units, %s scrap, %s min" % (tot["u"], tot["s"], tot["m"]))
if (tot["u"], tot["s"], tot["m"]) != (17000, 15, 120):
    failures.append("totals are %s/%s/%s, expected 17000/15/120"
                    % (tot["u"], tot["s"], tot["m"]))

page = client.get("/job/%s" % JOB)
html = page.get_data(as_text=True)
print("      /job -> %d, shows 17,000: %s" % (page.status_code, "17,000" in html))
if page.status_code != 200:
    failures.append("job page returned %d" % page.status_code)
if "17,000" not in html:
    failures.append("job page does not show the units that were logged")

recon = client.get("/reconciliation?days=7")
print("      /reconciliation -> %d" % recon.status_code)
if recon.status_code != 200:
    failures.append("reconciliation page returned %d" % recon.status_code)

conn.close()
os.unlink(COPY)

print("\n" + "=" * 70)
if failures:
    print("FAIL — the walk breaks at:")
    for f in failures:
        print("  * " + f)
    sys.exit(1)
print("PASS — start, two hours, a downtime clause, a lunch switch, a gated close,")
print("       a shift reconciliation, and every figure matching on the way through.")
