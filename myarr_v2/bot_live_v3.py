"""Live Telegram loop using bot_v3 dispatch."""
import time, sys, os, requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from myarra_settings import TELEGRAM_BOT_TOKEN, check_llm
from bot.db import get_conn, ensure_schema, get_user_by_tg, Session
from bot.dispatch import dispatch

TOKEN = TELEGRAM_BOT_TOKEN
API = f"https://api.telegram.org/bot{TOKEN}"

def send(chat_id, text):
    if not text: return
    for i in range(0, len(text), 4000):
        try:
            requests.post(f"{API}/sendMessage",
                          json={"chat_id": chat_id, "text": text[i:i+4000]},
                          timeout=15)
        except Exception as e:
            print(f"send error: {e}", file=sys.stderr)

def _extract(update):
    """(chat_id, text) for a plain text message, or (None, None)."""
    msg = update.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    text = (msg.get("text") or "").strip()
    if not chat_id or not text:
        return None, None
    return chat_id, text


def handle_update(conn, update, send):
    """One Telegram update, from raw JSON to the reply that goes back out.

    Split out of main() on 2026-11-29 so the wire can be tested without
    Telegram. Everything here -- the authorisation lookup, the session, the
    dispatch, the reply -- is what stands between an operator's message and a
    record, and none of it could be exercised while it lived inside the polling
    loop. The loop below is the only part that needs the network.

    Returns the reply text, or None when the update carried nothing to answer.
    """
    chat_id, text = _extract(update)
    if chat_id is None:
        return None
    user = get_user_by_tg(conn, chat_id)
    if not user:
        reply = f"Unauthorized. Your Telegram ID is {chat_id}."
        send(chat_id, reply)
        return reply
    sess = Session(conn, chat_id)
    try:
        reply = dispatch(conn, sess, text, user)
    except Exception as e:
        # The exception text goes to the log, not to the operator: it names
        # internals and it is not a sentence anyone can act on. It does not
        # claim nothing was saved, because a partial write is possible and
        # telling him otherwise is how a lost hour becomes an untraceable one.
        print(f"dispatch error for {chat_id}: {e}", file=sys.stderr)
        reply = ("Internal error. That command did not finish. "
                 "Say 'status line' before trying it again.")
    send(chat_id, reply)
    return reply


def main():
    ok, detail = check_llm()
    print("LLM check: " + ("OK - " if ok else "FAIL - ") + detail, flush=True)
    conn = get_conn(); ensure_schema(conn)
    me = requests.get(f"{API}/getMe", timeout=10).json()
    print(f"bot_live_v3: polling as @{me['result']['username']}", flush=True)
    offset = None
    while True:
        try:
            params = {"timeout": 25}
            if offset: params["offset"] = offset
            r = requests.get(f"{API}/getUpdates", params=params, timeout=35)
            data = r.json()
            if not data.get("ok"):
                print(f"getUpdates not ok: {data}", file=sys.stderr); time.sleep(5); continue
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                handle_update(conn, update, send)
        except KeyboardInterrupt: break
        except Exception as e:
            print(f"loop error: {e}", file=sys.stderr); time.sleep(5)
    conn.close()

if __name__ == "__main__":
    main()
