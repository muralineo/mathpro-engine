import base64
import concurrent.futures
import os
import shutil
import subprocess
import time
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.chrome.options import Options

BASE_DIR = Path(__file__).resolve().parent
INDEX_HTML = BASE_DIR / "index.html"
FRAMES_DIR = BASE_DIR / "frames"
OUTPUT_MP4 = BASE_DIR / "output" / "pythagorean_theorem_3d.mp4"

FPS = int(os.getenv("VIDEO_FPS", "24"))
DURATION = float(os.getenv("VIDEO_DURATION", "55"))
WIDTH = int(os.getenv("VIDEO_WIDTH", "1920"))
HEIGHT = int(os.getenv("VIDEO_HEIGHT", "1080"))
NUM_WORKERS = max(1, int(os.getenv("RENDER_WORKERS", "2")))
TOTAL_FRAMES = round(FPS * DURATION)


def make_driver():
    opts = Options()
    opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-gpu-sandbox")
    opts.add_argument("--allow-file-access-from-files")
    opts.add_argument("--use-gl=angle")
    opts.add_argument("--use-angle=swiftshader")
    opts.add_argument("--enable-webgl")
    opts.add_argument("--enable-unsafe-swiftshader")
    opts.add_argument("--ignore-gpu-blocklist")
    opts.add_argument(f"--window-size={WIDTH},{HEIGHT}")
    opts.add_argument("--hide-scrollbars")

    driver = webdriver.Chrome(options=opts)
    driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
        "width": WIDTH,
        "height": HEIGHT,
        "deviceScaleFactor": 1,
        "mobile": False
    })
    return driver


def wait_for_scene(driver, timeout_seconds=20):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        ready = driver.execute_script(
            "return window.__SCENE_READY__ === true && "
            "typeof window.renderAtTime === 'function';"
        )
        if ready:
            return
        time.sleep(0.1)
    raise TimeoutError(
        f"Three.js scene did not become ready within {timeout_seconds}s."
    )


def render_chunk(worker_id, start_frame, end_frame):
    driver = make_driver()
    try:
        driver.get(INDEX_HTML.as_uri())
        wait_for_scene(driver)

        started = time.perf_counter()
        for frame in range(start_frame, end_frame):
            timestamp = frame / float(FPS)
            driver.execute_script(
                "window.renderAtTime(arguments[0]);", timestamp
            )
            screenshot = driver.execute_cdp_cmd("Page.captureScreenshot", {
                "format": "jpeg",
                "quality": 95
            })
            frame_path = FRAMES_DIR / f"frame_{frame:05d}.jpg"
            frame_path.write_bytes(base64.b64decode(screenshot["data"]))

            rendered = frame - start_frame + 1
            if rendered % 120 == 0:
                elapsed = time.perf_counter() - started
                print(
                    f"[Worker {worker_id}] {rendered}/{end_frame-start_frame} "
                    f"frames ({elapsed:.1f}s)",
                    flush=True
                )

        elapsed = time.perf_counter() - started
        print(
            f"[Worker {worker_id}] Finished {end_frame-start_frame} "
            f"frames in {elapsed:.1f}s",
            flush=True
        )
        return end_frame - start_frame
    finally:
        driver.quit()


def verify_frame_sequence():
    missing = [
        frame for frame in range(TOTAL_FRAMES)
        if not (FRAMES_DIR / f"frame_{frame:05d}.jpg").is_file()
    ]
    if missing:
        sample = ", ".join(map(str, missing[:12]))
        raise RuntimeError(
            f"Rendering incomplete: {len(missing)} frame(s) missing. "
            f"First missing frame indices: {sample}"
        )


def main():
    if not INDEX_HTML.is_file():
        raise FileNotFoundError(f"Missing scene file: {INDEX_HTML}")
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise RuntimeError("FFmpeg and ffprobe must be installed and on PATH.")

    if FRAMES_DIR.exists():
        shutil.rmtree(FRAMES_DIR)
    FRAMES_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_MP4.parent.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    render_succeeded = False
    # Avoid mistaking an older output file for a successful new render.
    if OUTPUT_MP4.exists():
        OUTPUT_MP4.unlink()

    print(
        f"Rendering {TOTAL_FRAMES} frames "
        f"({DURATION}s @ {FPS}fps, {WIDTH}x{HEIGHT}) "
        f"with {NUM_WORKERS} worker(s)...",
        flush=True
    )

    chunk_size = (TOTAL_FRAMES + NUM_WORKERS - 1) // NUM_WORKERS
    futures = []
    try:
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=NUM_WORKERS
        ) as executor:
            for worker_id in range(NUM_WORKERS):
                start = worker_id * chunk_size
                end = min(TOTAL_FRAMES, start + chunk_size)
                if start < end:
                    futures.append(
                        executor.submit(render_chunk, worker_id, start, end)
                    )
            rendered_total = sum(future.result() for future in futures)

        verify_frame_sequence()
        print(
            f"All {rendered_total} frames rendered. Encoding MP4...",
            flush=True
        )

        command = [
            "ffmpeg", "-y",
            "-framerate", str(FPS),
            "-start_number", "0",
            "-i", str(FRAMES_DIR / "frame_%05d.jpg"),
            "-frames:v", str(TOTAL_FRAMES),
            "-c:v", "libx264",
            "-preset", os.getenv("FFMPEG_PRESET", "medium"),
            "-crf", os.getenv("FFMPEG_CRF", "18"),
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(OUTPUT_MP4)
        ]
        subprocess.run(command, check=True)

        probe = subprocess.run([
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,nb_frames,codec_name",
            "-show_entries", "format=duration,size",
            "-of", "default=noprint_wrappers=1",
            str(OUTPUT_MP4)
        ], capture_output=True, text=True, check=True)

        print("FFPROBE VERIFICATION:\n" + probe.stdout.strip(), flush=True)
        print("FINAL_VIDEO_PATH:", OUTPUT_MP4.resolve(), flush=True)
        render_succeeded = True
        print(
            f"TOTAL PIPELINE TIME: {time.perf_counter()-started:.1f}s",
            flush=True
        )
    finally:
        # Preserve frames on failure so the render can be diagnosed or resumed.
        if render_succeeded:
            shutil.rmtree(FRAMES_DIR, ignore_errors=True)


if __name__ == "__main__":
    main()
