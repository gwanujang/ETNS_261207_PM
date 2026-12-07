"""로컬 실행: python run.py  →  http://127.0.0.1:5000"""
import os

from app import create_app

app = create_app({"START_SCHEDULER": os.environ.get("NO_SCHEDULER") != "1"})

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False, use_reloader=False)
