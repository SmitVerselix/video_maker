"""Start the web app and open it in the browser:  python -m app"""

import threading
import webbrowser

import uvicorn

from app.config import get_settings


def main() -> None:
    s = get_settings()
    url = f"http://{s.host}:{s.port}"
    print(f"VOIDRUSH Video Maker → {url}  (Ctrl+C to stop)")
    threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    uvicorn.run("app.main:app", host=s.host, port=s.port, log_level="info")


if __name__ == "__main__":
    main()
