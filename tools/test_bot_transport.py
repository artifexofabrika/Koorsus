"""tools/test_bot_transport.py — the wire between a Telegram message and a record.

The walk-through test drives bot.dispatch directly. This one starts one step
earlier: raw update JSON, the authorisation lookup, the session, the dispatch and
the reply that goes back out -- everything bot_live_v3.py does per message.

What it cannot cover is Telegram's own HTTP, and it does not pretend to.

    EXIT=0 when every case behaves, EXIT=1 with the failures named.
"""
import os
import shutil
import sqlite3
import sys
import tempfile

SOURCE = os.environ.get("MYARRA_SOURCE_DB", "/mnt/lake/myarra.db")
COPY = os.path.join(tempfile.gettempdir(), "transport_%d.db" % os.getpid())
shutil.copyfile(SOURCE, COPY)
os.environ["MYARRA_DB"] = COPY

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "myarr_v2"))

import bot_live_v3 as live

conn = live.get_conn()
live.ensure_schema(conn)

sent = []


def fake_send(chat_id, text):
    sent.append((chat_id, text))


def update(chat_id, text):
    return {"update_id": 1, "message": {"chat": {"id": chat_id}, "text": text}}


failures = []

# A chat that is not in the users table.
sent.clear()
live.handle_update(conn, update(999000111, "status line 1"), fake_send)
print("unknown chat  -> %r" % (sent[0][1] if sent else None,))
if not sent or "Unauthorized" not in sent[0][1]:
    failures.append("an unknown Telegram id was not refused")
if sent and "999000111" not in sent[0][1]:
    failures.append("the refusal does not tell the operator their own id")

# An update with no text at all -- a photo, a sticker, a join.
sent.clear()
result = live.handle_update(conn, {"update_id": 2, "message": {"chat": {"id": 999000111}}}, fake_send)
print("no text       -> sent %d, returned %r" % (len(sent), result))
if sent or result is not None:
    failures.append("a message with no text produced a reply")

# A real user, asking a real question through the real path.
user = conn.execute("SELECT telegram_id, line_id, name FROM users "
                    "WHERE telegram_id IS NOT NULL AND active=1 LIMIT 1").fetchone()
chat = int(user["telegram_id"])
sent.clear()
reply = live.handle_update(conn, update(chat, "status line 1"), fake_send)
print("known chat    -> %r" % (str(reply).replace("\n", " | ")[:100],))
if not sent or not reply:
    failures.append("a known operator's message produced no reply")
if reply and "Internal error" in str(reply):
    failures.append("a plain status question raised an internal error")

# A command that writes, to prove dispatch is reached and the session is real.
sent.clear()
conn.execute("DELETE FROM bot_sessions WHERE chat_id=?", (str(chat),))
conn.commit()
reply = live.handle_update(conn, update(chat, "start shift"), fake_send)
row = conn.execute("SELECT shift FROM bot_sessions WHERE chat_id=?", (str(chat),)).fetchone()
print("start shift   -> %r, session shift=%r"
      % (str(reply).replace("\n", " | ")[:80], row["shift"] if row else None))
if not sent or "Shift" not in str(reply):
    failures.append("'start shift' did not produce a shift reply")
if not row or str(row["shift"]) not in ("1", "2", "3"):
    failures.append("the session did not record a numeric shift code")

# The exception path: the operator gets a sentence, the log gets the detail.
original = live.dispatch
live.dispatch = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("SECRET-INTERNALS"))
sent.clear()
reply = live.handle_update(conn, update(chat, "status line 1"), fake_send)
live.dispatch = original
print("dispatch fails-> %r" % (str(reply),))
if "SECRET-INTERNALS" in str(reply):
    failures.append("the exception text was shown to the operator")
if "did not finish" not in str(reply):
    failures.append("the failure reply is not the plain sentence it should be")
if "nothing was saved" in str(reply).lower():
    failures.append("the failure reply claims nothing was saved, which it cannot know")

conn.close()
os.unlink(COPY)

print()
if failures:
    print("FAIL:")
    for f in failures:
        print("  * " + f)
    sys.exit(1)
print("PASS: raw update -> authorisation -> session -> dispatch -> reply, from end to end")
