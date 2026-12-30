import base64
import io
import os
import time
from pathlib import Path
from PIL import Image, ImageDraw
from selenium import webdriver
from selenium.webdriver.chrome.options import Options

BASE_DIR = Path(__file__).resolve().parent
INDEX_HTML = BASE_DIR / "index.html"
PREVIEW_SHEET = BASE_DIR / "output" / "pythagoras_preview_sheet.png"
PREVIEW_SHEET.parent.mkdir(parents=True, exist_ok=True)

def make_driver():
    opts = Options()
    opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-gpu-sandbox")
    opts.add_argument("--allow-file-access-from-files")
    opts.add_argument("--disable-web-security")
    opts.add_argument("--use-gl=angle")
    opts.add_argument("--use-angle=swiftshader")
    opts.add_argument("--enable-webgl")
    opts.add_argument("--enable-unsafe-swiftshader")
    opts.add_argument("--ignore-gpu-blocklist")
    opts.add_argument("--window-size=1920,1080")
    opts.add_argument("--hide-scrollbars")
    opts.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    driver = webdriver.Chrome(options=opts)
    driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
        "width": 1920,
        "height": 1080,
        "deviceScaleFactor": 1,
        "mobile": False
    })
    return driver

def main():
    driver = make_driver()
    try:
        driver.get(INDEX_HTML.as_uri())
        ready = False
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            ready = driver.execute_script(
                "return window.__SCENE_READY__ === true && "
                "typeof window.renderAtTime === 'function';"
            )
            if ready:
                break
            time.sleep(0.1)

        logs = driver.get_log("browser")
        for entry in logs:
            print("BROWSER LOG:", entry["level"], entry["message"])

        if not ready:
            raise RuntimeError("Scene failed to initialize!")

        timestamps = [
            (4.5,  "S1: 4.5s Title & Triangle"),
            (12.5, "S2: 12.5s Isometric & Labels"),
            (19.0, "S3: 19.0s Square A"),
            (25.0, "S3: 25.0s All 3 Squares"),
            (27.5, "S3: 27.5s 3D Orbit"),
            (33.2, "S4: 33.2s Ortho + Cubes"),
            (39.2, "S4: 39.2s Blocks Flying"),
            (41.8, "S4: 41.8s 9+16=25 Filled"),
            (53.0, "S5: 53.0s Theorem Reveal"),
        ]

        thumbs = []
        t0 = time.perf_counter()
        for ts, label in timestamps:
            driver.execute_script("window.renderAtTime(arguments[0]);", float(ts))
            shot = driver.execute_cdp_cmd("Page.captureScreenshot", {
                "format": "jpeg",
                "quality": 92
            })
            raw = base64.b64decode(shot["data"])
            img = Image.open(io.BytesIO(raw))
            thumb = img.resize((640, 360), Image.Resampling.LANCZOS)
            draw = ImageDraw.Draw(thumb)
            draw.rectangle([0, 0, 290, 28], fill=(0, 0, 0))
            draw.text((8, 7), label, fill=(255, 255, 255))
            thumbs.append(thumb)
        elapsed = time.perf_counter() - t0
        print(f"Captured {len(timestamps)} keyframes in {elapsed:.2f}s ({elapsed/len(timestamps)*1000:.1f} ms/frame)")

        sheet = Image.new("RGB", (640 * 3, 360 * 3), (4, 9, 20))
        for idx, th in enumerate(thumbs):
            r, c = divmod(idx, 3)
            sheet.paste(th, (c * 640, r * 360))
        sheet.save(PREVIEW_SHEET, quality=92)
        print("PREVIEW_PATH:", os.path.abspath(PREVIEW_SHEET))
    finally:
        driver.quit()

if __name__ == "__main__":
    main()
