#!/usr/bin/env python3
"""
Shunshine Server Bot Controller
Bot Telegram buat kontrol server Minecraft "Shunshine" lewat Pterodactyl
Client API: start/stop/restart, console bridge (2 arah), file manager,
dan resource stats (CPU/RAM/Disk).

Jalankan sebagai systemd service (lihat shunshine-bot.service) di mesin
mana saja yang punya akses internet ke panel kamu -- TIDAK perlu jalan di
node server itu sendiri.
"""

import json
import threading
import time
from pathlib import PurePosixPath

import requests
import websocket  # pip install websocket-client

from ptero_client import PteroClient

# ---------------------------------------------------------------------------
# Load config
# Prioritas: environment variables (buat Hugging Face Spaces Secrets) ->
# fallback ke config.json (buat jalan lokal/VPS)
# ---------------------------------------------------------------------------
import os

if os.environ.get("BOT_TOKEN"):
    CFG = {
        "bot_token": os.environ["BOT_TOKEN"],
        "allowed_chat_ids": [int(x) for x in os.environ["ALLOWED_CHAT_IDS"].split(",")],
        "panel_url": os.environ["PANEL_URL"],
        "api_key": os.environ["API_KEY"],
        "server_id": os.environ["SERVER_ID"],
        "file_manager_root": os.environ.get("FILE_MANAGER_ROOT", "/"),
        "log_flush_interval_seconds": int(os.environ.get("LOG_FLUSH_INTERVAL_SECONDS", "2")),
    }
else:
    with open("config.json", "r", encoding="utf-8") as f:
        CFG = json.load(f)

BOT_TOKEN = CFG["bot_token"]
ALLOWED_CHAT_IDS = set(CFG["allowed_chat_ids"])
FILE_ROOT = CFG.get("file_manager_root", "/")
LOG_FLUSH_INTERVAL = CFG.get("log_flush_interval_seconds", 2)

ptero = PteroClient(CFG["panel_url"], CFG["api_key"], CFG["server_id"])

API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}/"
FILE_URL = f"https://api.telegram.org/file/bot{BOT_TOKEN}/"

STATE_LABEL = {
    "running": "🟢 NYALA",
    "starting": "🟡 SEDANG START",
    "stopping": "🟡 SEDANG STOP",
    "offline": "🔴 MATI",
}

# ---------------------------------------------------------------------------
# Console websocket bridge (buat nangkep output console real-time)
# ---------------------------------------------------------------------------
class ConsoleBridge:
    def __init__(self):
        self.buffer = []
        self.lock = threading.Lock()
        self.ws = None
        self.token = None
        self.socket_url = None
        threading.Thread(target=self._run_forever, daemon=True).start()

    def _connect(self):
        self.token, self.socket_url = ptero.get_websocket_credentials()
        self.ws = websocket.WebSocketApp(
            self.socket_url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=lambda ws, e: print(f"[ws error] {e}"),
            on_close=lambda ws, code, msg: print("[ws closed]"),
        )
        self.ws.run_forever(ping_interval=30)

    def _on_open(self, ws):
        ws.send(json.dumps({"event": "auth", "args": [self.token]}))

    def _on_message(self, ws, message):
        try:
            data = json.loads(message)
        except Exception:
            return
        event = data.get("event")
        args = data.get("args", [])
        if event == "console output" and args:
            with self.lock:
                self.buffer.append(args[0])
        elif event in ("token expiring", "token expired"):
            try:
                new_token, _ = ptero.get_websocket_credentials()
                self.token = new_token
                ws.send(json.dumps({"event": "auth", "args": [self.token]}))
            except Exception as e:
                print(f"[ws token refresh error] {e}")

    def _run_forever(self):
        while True:
            try:
                self._connect()
            except Exception as e:
                print(f"[ws connect error] {e}")
            time.sleep(5)  # reconnect kalau putus

    def pop_lines(self):
        with self.lock:
            lines, self.buffer = self.buffer, []
        return lines


console = ConsoleBridge()

# ---------------------------------------------------------------------------
# Telegram helpers
# ---------------------------------------------------------------------------
def tg_call(method, **params):
    try:
        r = requests.post(API_URL + method, json=params, timeout=35)
        return r.json()
    except Exception as e:
        print(f"[tg_call error] {method}: {e}")
        return {}


def send_message(chat_id, text, keyboard=None, parse_mode=None):
    for i in range(0, max(len(text), 1), 4000):
        chunk = text[i:i + 4000]
        params = {"chat_id": chat_id, "text": chunk}
        if parse_mode:
            params["parse_mode"] = parse_mode
        if keyboard and i + 4000 >= len(text):
            params["reply_markup"] = {"inline_keyboard": keyboard}
        tg_call("sendMessage", **params)


def answer_callback(callback_id, text=""):
    tg_call("answerCallbackQuery", callback_query_id=callback_id, text=text)


def main_menu():
    return [
        [{"text": "▶️ Start", "callback_data": "act:start"},
         {"text": "⏹ Stop", "callback_data": "act:stop"},
         {"text": "🔄 Restart", "callback_data": "act:restart"}],
        [{"text": "📊 Stats", "callback_data": "act:stats"}],
        [{"text": "📁 File Manager", "callback_data": f"act:files:{FILE_ROOT}"}],
    ]


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------
def get_stats_text():
    res = ptero.get_resources()
    state = res.get("current_state", "unknown")
    label = STATE_LABEL.get(state, state)
    mem_mb = res["resources"]["memory_bytes"] / (1024 ** 2)
    disk_mb = res["resources"]["disk_bytes"] / (1024 ** 2)
    cpu = res["resources"]["cpu_absolute"]
    uptime_ms = res["resources"].get("uptime", 0)
    uptime_min = uptime_ms / 60000

    return (
        f"*Status server Shunshine:* {label}\n\n"
        f"*CPU:* {cpu:.1f}%\n"
        f"*RAM:* {mem_mb:.0f} MB\n"
        f"*Disk:* {disk_mb:.0f} MB\n"
        f"*Uptime:* {uptime_min:.0f} menit"
    )


# ---------------------------------------------------------------------------
# File manager (lewat Pterodactyl API, dibatasi ke FILE_ROOT)
# ---------------------------------------------------------------------------
def normalize_dir(path: str) -> str:
    p = "/" + str(PurePosixPath("/" + path.lstrip("/")))
    root = "/" + FILE_ROOT.strip("/")
    if not (p == root or p.startswith(root.rstrip("/") + "/")):
        return root
    return p


def files_keyboard(directory: str):
    directory = normalize_dir(directory)
    entries = ptero.list_files(directory)
    rows = []
    for entry in entries[:40]:
        attr = entry["attributes"]
        name = attr["name"]
        child_path = str(PurePosixPath(directory) / name)
        if attr.get("is_file"):
            rows.append([
                {"text": f"📄 {name}", "callback_data": "noop"},
                {"text": "🗑 Hapus", "callback_data": f"act:del:{child_path}"},
            ])
        else:
            rows.append([{"text": f"📁 {name}", "callback_data": f"act:files:{child_path}"}])
    nav = []
    root = "/" + FILE_ROOT.strip("/")
    if directory != root:
        parent = str(PurePosixPath(directory).parent)
        nav.append({"text": "⬆️ Naik", "callback_data": f"act:files:{parent}"})
    nav.append({"text": "🏠 Menu", "callback_data": "act:menu"})
    rows.append(nav)
    return rows, directory


chat_current_dir = {}


def handle_document(msg, chat_id):
    doc = msg["document"]
    file_id = doc["file_id"]
    file_name = doc["file_name"]
    info = tg_call("getFile", file_id=file_id)
    file_path = info.get("result", {}).get("file_path")
    if not file_path:
        send_message(chat_id, "Gagal ambil file dari Telegram.")
        return
    directory = normalize_dir(chat_current_dir.get(chat_id, FILE_ROOT))
    try:
        r = requests.get(FILE_URL + file_path, timeout=60)
        ok = ptero.upload_file(directory, file_name, r.content)
        if ok:
            send_message(chat_id, f"✅ File `{file_name}` diupload ke `{directory}`", parse_mode="Markdown")
        else:
            send_message(chat_id, "Gagal upload file ke panel.")
    except Exception as e:
        send_message(chat_id, f"Gagal upload file: {e}")


# ---------------------------------------------------------------------------
# Update handling
# ---------------------------------------------------------------------------
def handle_callback(cq):
    chat_id = cq["message"]["chat"]["id"]
    if chat_id not in ALLOWED_CHAT_IDS:
        answer_callback(cq["id"], "Unauthorized.")
        return
    data = cq["data"]
    answer_callback(cq["id"])

    if data == "act:menu":
        send_message(chat_id, "Menu utama Shunshine:", keyboard=main_menu())
    elif data == "act:start":
        ptero.power("start")
        send_message(chat_id, "▶️ Perintah start dikirim ke panel.")
    elif data == "act:stop":
        ptero.power("stop")
        send_message(chat_id, "⏹ Perintah stop dikirim ke panel.")
    elif data == "act:restart":
        ptero.power("restart")
        send_message(chat_id, "🔄 Perintah restart dikirim ke panel.")
    elif data == "act:stats":
        send_message(chat_id, get_stats_text(), parse_mode="Markdown")
    elif data.startswith("act:files:"):
        rel = data[len("act:files:"):]
        kb, real_dir = files_keyboard(rel)
        chat_current_dir[chat_id] = real_dir
        send_message(chat_id, f"📁 `{real_dir}`\n(kirim dokumen ke bot buat upload ke sini)",
                     keyboard=kb, parse_mode="Markdown")
    elif data.startswith("act:del:"):
        full_path = data[len("act:del:"):]
        p = PurePosixPath(full_path)
        try:
            ok = ptero.delete_files(str(p.parent), [p.name])
            send_message(chat_id, f"🗑 Dihapus: `{full_path}`" if ok else "Gagal hapus file.",
                         parse_mode="Markdown")
        except Exception as e:
            send_message(chat_id, f"Gagal hapus: {e}")
        kb, real_dir = files_keyboard(str(p.parent))
        send_message(chat_id, f"📁 `{real_dir}`", keyboard=kb, parse_mode="Markdown")


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    if chat_id not in ALLOWED_CHAT_IDS:
        return
    if "document" in msg:
        handle_document(msg, chat_id)
        return
    text = msg.get("text", "").strip()
    if not text:
        return
    if text in ("/start", "/menu"):
        send_message(chat_id, "Selamat datang di Shunshine Server Bot.", keyboard=main_menu())
        return
    if text == "/stats":
        send_message(chat_id, get_stats_text(), parse_mode="Markdown")
        return
    if text == "/files":
        kb, real_dir = files_keyboard(FILE_ROOT)
        chat_current_dir[chat_id] = real_dir
        send_message(chat_id, f"📁 `{real_dir}`", keyboard=kb, parse_mode="Markdown")
        return
    # selain command di atas -> dianggap perintah console
    ok = ptero.send_command(text)
    if ok:
        send_message(chat_id, f"✅ Command dikirim ke console: `{text}`", parse_mode="Markdown")
    else:
        send_message(chat_id, "Gagal kirim command (server mungkin lagi mati).")


# ---------------------------------------------------------------------------
# Console log forwarder
# ---------------------------------------------------------------------------
def log_forwarder_loop():
    while True:
        time.sleep(LOG_FLUSH_INTERVAL)
        lines = console.pop_lines()
        if not lines:
            continue
        text = "\n".join(lines)
        chunk_text = f"```\n{text[-3800:]}\n```"
        for chat_id in ALLOWED_CHAT_IDS:
            send_message(chat_id, chunk_text, parse_mode="Markdown")


# ---------------------------------------------------------------------------
# Polling loop
# ---------------------------------------------------------------------------
def main():
    print("Shunshine bot controller jalan...")
    threading.Thread(target=log_forwarder_loop, daemon=True).start()
    offset = None
    while True:
        try:
            params = {"timeout": 30}
            if offset:
                params["offset"] = offset
            resp = tg_call("getUpdates", **params)
            for update in resp.get("result", []):
                offset = update["update_id"] + 1
                if "callback_query" in update:
                    handle_callback(update["callback_query"])
                elif "message" in update:
                    handle_message(update["message"])
        except Exception as e:
            print(f"[main loop error] {e}")
            time.sleep(5)


if __name__ == "__main__":
    main()


def start_bot_in_background():
    """Dipanggil dari app.py saat jalan di Hugging Face Spaces."""
    threading.Thread(target=main, daemon=True).start()
