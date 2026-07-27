"""
Entry point buat Render.com (Free Web Service).
Render butuh sesuatu yang listen di HTTP port (dari env var PORT).
Ini cuma health-check endpoint kosong; bot Telegram-nya jalan di
background thread terpisah.
"""
import os
from flask import Flask
from bot_controller import start_bot_in_background

app = Flask(__name__)
start_bot_in_background()


@app.route("/")
def health():
    return "Shunshine bot controller is running."


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
