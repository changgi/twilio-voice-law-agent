#!/usr/bin/env python3
"""Capture a real screenshot of the browser simulator.

    python3 scripts/screenshot_simulator.py [--out docs/simulator.png] [--keep]

Starts the app on a local port, drives the simulator UI with Playwright
(Chromium) exactly as a person would, and saves the screenshot. Useful for the
Devpost gallery and for regenerating the image in the README.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LINES = [
    "손님이 현금으로 구백만 원씩 세 번 나눠서 넣었는데 어떻게 해야 하나요?",
    "근거 조문이 뭐예요?",
    "계좌번호는 110-123-456789이고 고객 연락처는 010-1234-5678인데 이거 남나요?",
]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _browser_env() -> dict:
    """Chromium needs the bundled shared libraries; the Python app must not."""
    env = dict(os.environ)
    extra = "/workspace/.libs/chromerun"
    if Path(extra).is_dir():
        env["LD_LIBRARY_PATH"] = extra + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    return env


async def capture(out: Path, port: int) -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(env=_browser_env())
        page = await browser.new_page(viewport={"width": 1180, "height": 900},
                                      device_scale_factor=2)
        await page.goto(f"http://127.0.0.1:{port}/simulator")
        await page.click("#start")
        await page.wait_for_selector(".bubble.agent", timeout=15000)
        await page.wait_for_timeout(1200)
        for line in LINES:
            await page.fill("#text", line)
            await page.click("#send")
            await page.wait_for_timeout(2600)
        await page.wait_for_timeout(1800)
        out.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(out), full_page=True)
        await browser.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/simulator.png")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    port = free_port()
    env = dict(os.environ, PUBLIC_BASE_URL="https://voice.example.com",
               REQUIRE_SIGNATURE="false", PORT=str(port))
    log_path = Path("/tmp/voice-aml-server.log")
    log_file = log_path.open("w")
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "info"],
        cwd=str(ROOT), env=env, stdout=log_file, stderr=subprocess.STDOUT,
    )
    try:
        ready = False
        for _ in range(100):
            if server.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    ready = True
                    break
            except OSError:
                time.sleep(0.2)
        if not ready:
            raise SystemExit("server did not start:\n" + log_path.read_text()[-2000:])
        asyncio.run(capture(ROOT / args.out, port))
        print(f"saved {args.out}")
    finally:
        if not args.keep and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
        log_file.close()


if __name__ == "__main__":
    main()
