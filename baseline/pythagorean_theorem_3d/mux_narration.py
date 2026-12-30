import subprocess
from pathlib import Path

from pydub import AudioSegment
from pydub.silence import detect_nonsilent

BASE_DIR = Path(__file__).resolve().parent
AUDIO_DIR = BASE_DIR / "audio"
INPUT_VIDEO = BASE_DIR / "output" / "pythagorean_theorem_3d.mp4"
OUTPUT_VIDEO = BASE_DIR / "output" / "pythagorean_theorem_3d_narrated.mp4"
WORK_DIR = BASE_DIR / "audio_work"
WORK_DIR.mkdir(parents=True, exist_ok=True)

VIDEO_DURATION = 55.0
# (filename, start_sec, maximum_duration_sec)
CLIPS = [
    ("scene1_intro.wav",       0.5,  6.2),
    ("scene2_triangle_v2.wav", 7.1,  7.6),
    ("scene3_squares_v2.wav", 16.2, 13.2),
    ("scene4_proof_v2.wav",   30.8, 11.9),
    ("scene5_theorem_v2.wav", 43.6, 10.9),
]


def run(command):
    subprocess.run(command, check=True)


def atempo_filters(speed_factor):
    """Return an FFmpeg atempo chain whose product equals speed_factor."""
    if speed_factor <= 0:
        raise ValueError("Audio speed factor must be positive.")

    factors = []
    remaining = float(speed_factor)
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        factors.append(0.5)
        remaining /= 0.5
    if abs(remaining - 1.0) > 1e-4:
        factors.append(remaining)

    return ",".join(f"atempo={factor:.6f}" for factor in factors)


def trim_and_fit(source_path: Path, output_path: Path, max_duration: float):
    if not source_path.is_file():
        raise FileNotFoundError(f"Missing narration clip: {source_path}")

    segment = AudioSegment.from_wav(source_path)
    non_silent = detect_nonsilent(
        segment, min_silence_len=120, silence_thresh=-42
    )
    if non_silent:
        start_ms = max(0, non_silent[0][0] - 40)
        end_ms = min(len(segment), non_silent[-1][1] + 80)
        segment = segment[start_ms:end_ms]

    segment = segment.fade_in(30).fade_out(50)
    trimmed_path = output_path.with_name(output_path.stem + "_trimmed.wav")
    segment.export(trimmed_path, format="wav")

    duration = len(segment) / 1000.0
    if duration > max_duration:
        speed = duration / max_duration
        filters = atempo_filters(speed)
        run([
            "ffmpeg", "-y", "-i", str(trimmed_path),
            "-filter:a", filters,
            "-ar", "48000", "-ac", "2",
            str(output_path)
        ])
        final_duration = duration / speed
    else:
        run([
            "ffmpeg", "-y", "-i", str(trimmed_path),
            "-ar", "48000", "-ac", "2",
            str(output_path)
        ])
        final_duration = duration

    return final_duration


def main():
    if not INPUT_VIDEO.is_file():
        raise FileNotFoundError(
            f"Render the silent video first: {INPUT_VIDEO}"
        )
    if subprocess.run(
        ["ffmpeg", "-version"], capture_output=True
    ).returncode != 0:
        raise RuntimeError("FFmpeg is not installed or not on PATH.")

    prepared = []
    for index, (filename, start_sec, max_duration) in enumerate(CLIPS, 1):
        source = AUDIO_DIR / filename
        output = WORK_DIR / f"clip_{index}.wav"
        duration = trim_and_fit(source, output, max_duration)
        end_sec = start_sec + duration
        print(
            f"Clip {index}: {filename} | "
            f"{start_sec:.2f}s–{end_sec:.2f}s ({duration:.2f}s)"
        )
        prepared.append((output, start_sec, duration))

    # Warn if narration windows overlap; overlaps may be intentional but
    # should be reviewed rather than silently accepted.
    for previous, current in zip(prepared, prepared[1:]):
        previous_end = previous[1] + previous[2]
        if current[1] < previous_end:
            print(
                "WARNING: narration clips overlap by "
                f"{previous_end-current[1]:.2f}s."
            )

    inputs = []
    filters = []
    labels = []
    for index, (clip_path, start_sec, _) in enumerate(prepared):
        inputs.extend(["-i", str(clip_path)])
        delay_ms = int(round(start_sec * 1000))
        label = f"voice{index}"
        filters.append(
            f"[{index}:a]adelay={delay_ms}|{delay_ms},"
            f"apad=whole_dur={VIDEO_DURATION:.3f}[{label}]"
        )
        labels.append(f"[{label}]")

    mix = (
        ";".join(filters) + ";" +
        "".join(labels) +
        f"amix=inputs={len(prepared)}:duration=longest:normalize=0,"
        f"loudnorm=I=-16:TP=-1.5:LRA=11,"
        f"atrim=0:{VIDEO_DURATION:.3f},asetpts=PTS-STARTPTS[aout]"
    )

    mixed_audio = WORK_DIR / "narration_mix.wav"
    run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", mix,
        "-map", "[aout]",
        "-ar", "48000", "-ac", "2",
        str(mixed_audio)
    ])

    run([
        "ffmpeg", "-y",
        "-i", str(INPUT_VIDEO),
        "-i", str(mixed_audio),
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        "-t", str(VIDEO_DURATION),
        "-movflags", "+faststart",
        str(OUTPUT_VIDEO)
    ])

    probe = subprocess.run([
        "ffprobe", "-v", "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,sample_rate,channels",
        "-show_entries", "format=duration,size",
        "-of", "default=noprint_wrappers=1",
        str(OUTPUT_VIDEO)
    ], capture_output=True, text=True, check=True)
    print("FFPROBE VERIFICATION:\n" + probe.stdout.strip())
    print("NARRATED_VIDEO_PATH:", OUTPUT_VIDEO.resolve())


if __name__ == "__main__":
    main()
