"""Data models for Stage 4.2 video assembly and FFprobe output validation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class VideoEncodingSettings:
    """Validated FFmpeg encoding parameters for educational MP4 output."""

    codec: str = "libx264"
    pixel_format: str = "yuv420p"
    crf: int = 18
    preset: str = "medium"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AudioEncodingSettings:
    """Validated FFmpeg AAC audio encoding settings derived from lesson config."""

    audio_codec: str = "aac"
    sample_rate: int = 48000
    bitrate: str = "192k"
    channels: int = 2
    channel_layout: str = "stereo"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AudioDuckingSettings:
    """Validated automatic BGM ducking configuration derived from lesson config."""

    enabled: bool = False
    ducking_db: float = -12.0
    attack: float = 0.2
    release: float = 0.8

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AudioNormalizationSettings:
    """Validated EBU R128 two-pass loudness normalization configuration."""

    enabled: bool = False
    target_lufs: float = -16.0
    true_peak: float = -1.5
    lra: float = 11.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AudioProbeMetadata:
    """Normalized metadata extracted from an audio file via FFprobe."""

    file_size_bytes: int
    codec_name: Optional[str]
    sample_rate: Optional[int]
    channels: Optional[int]
    channel_layout: Optional[str]
    duration: Optional[float]
    duration_source: Optional[str]  # "stream" | "format" | None
    bit_rate: Optional[int]
    raw_format: Dict[str, Any] = field(default_factory=dict)
    raw_audio_stream: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "file_size_bytes": self.file_size_bytes,
            "codec_name": self.codec_name,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "channel_layout": self.channel_layout,
            "duration": self.duration,
            "duration_source": self.duration_source,
            "bit_rate": self.bit_rate,
        }


@dataclass(frozen=True)
class NarrationClipSpec:
    """Validated narration clip scheduled on the deterministic audio sample timeline."""

    id: str
    scene_id: str
    file: str
    resolved_path: Path
    start: float
    start_samples: int
    actual_duration: float
    end: float
    declared_duration: Optional[float]
    max_duration: Optional[float]
    text: Optional[str]
    source_codec: Optional[str]
    source_sample_rate: Optional[int]
    source_channels: Optional[int]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "scene_id": self.scene_id,
            "file": self.file,
            "resolved_path": str(self.resolved_path),
            "start": self.start,
            "start_samples": self.start_samples,
            "actual_duration": self.actual_duration,
            "end": self.end,
            "declared_duration": self.declared_duration,
            "max_duration": self.max_duration,
            "text": self.text,
            "source_codec": self.source_codec,
            "source_sample_rate": self.source_sample_rate,
            "source_channels": self.source_channels,
        }


@dataclass(frozen=True)
class BgmTrackSpec:
    """Validated background music track scheduled on the deterministic audio timeline."""

    id: str
    file: str
    resolved_path: Path
    start: float
    configured_end: Optional[float]
    effective_end: float
    start_samples: int
    active_samples: int
    actual_duration: float
    volume: float
    volume_db: Optional[float]
    loop: bool
    loops_applied: bool
    fade_in: float
    fade_out: float
    source_codec: Optional[str]
    source_sample_rate: Optional[int]
    source_channels: Optional[int]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "file": self.file,
            "resolved_path": str(self.resolved_path),
            "start": self.start,
            "configured_end": self.configured_end,
            "effective_end": self.effective_end,
            "start_samples": self.start_samples,
            "active_samples": self.active_samples,
            "actual_duration": self.actual_duration,
            "volume": self.volume,
            "volume_db": self.volume_db,
            "loop": self.loop,
            "loops_applied": self.loops_applied,
            "fade_in": self.fade_in,
            "fade_out": self.fade_out,
            "source_codec": self.source_codec,
            "source_sample_rate": self.source_sample_rate,
            "source_channels": self.source_channels,
        }


@dataclass(frozen=True)
class SfxClipSpec:
    """Validated sound effect clip scheduled on the deterministic audio timeline."""

    id: str
    scene_id: Optional[str]
    file: str
    resolved_path: Path
    start: float
    configured_end: Optional[float]
    effective_end: float
    start_samples: int
    active_samples: int
    actual_duration: float
    trimmed_to_timeline: bool
    volume: float
    volume_db: Optional[float]
    fade_in: float
    fade_out: float
    source_codec: Optional[str]
    source_sample_rate: Optional[int]
    source_channels: Optional[int]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "scene_id": self.scene_id,
            "file": self.file,
            "resolved_path": str(self.resolved_path),
            "start": self.start,
            "configured_end": self.configured_end,
            "effective_end": self.effective_end,
            "start_samples": self.start_samples,
            "active_samples": self.active_samples,
            "actual_duration": self.actual_duration,
            "trimmed_to_timeline": self.trimmed_to_timeline,
            "volume": self.volume,
            "volume_db": self.volume_db,
            "fade_in": self.fade_in,
            "fade_out": self.fade_out,
            "source_codec": self.source_codec,
            "source_sample_rate": self.source_sample_rate,
            "source_channels": self.source_channels,
        }


@dataclass
class VideoProbeMetadata:
    """Normalized metadata extracted from an MP4 file via FFprobe."""

    file_size_bytes: int
    container_format: str
    format_names: List[str]
    codec_name: Optional[str]
    width: Optional[int]
    height: Optional[int]
    pixel_format: Optional[str]
    avg_frame_rate: Optional[float]
    r_frame_rate: Optional[float]
    frame_rate: Optional[float]
    duration: Optional[float]
    duration_source: Optional[str]  # "stream" | "format" | None
    frame_count: Optional[int]
    frame_count_source: Optional[str]  # "nb_frames" | "nb_read_packets" | None
    has_audio: bool = False
    audio_codec_name: Optional[str] = None
    audio_sample_rate: Optional[int] = None
    audio_channels: Optional[int] = None
    audio_channel_layout: Optional[str] = None
    audio_duration: Optional[float] = None
    audio_duration_source: Optional[str] = None
    audio_bit_rate: Optional[int] = None
    raw_format: Dict[str, Any] = field(default_factory=dict)
    raw_video_stream: Dict[str, Any] = field(default_factory=dict)
    raw_audio_stream: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "file_size_bytes": self.file_size_bytes,
            "container_format": self.container_format,
            "format_names": list(self.format_names),
            "codec_name": self.codec_name,
            "width": self.width,
            "height": self.height,
            "pixel_format": self.pixel_format,
            "avg_frame_rate": self.avg_frame_rate,
            "r_frame_rate": self.r_frame_rate,
            "frame_rate": self.frame_rate,
            "duration": self.duration,
            "duration_source": self.duration_source,
            "frame_count": self.frame_count,
            "frame_count_source": self.frame_count_source,
            "has_audio": self.has_audio,
            "audio_codec_name": self.audio_codec_name,
            "audio_sample_rate": self.audio_sample_rate,
            "audio_channels": self.audio_channels,
            "audio_channel_layout": self.audio_channel_layout,
            "audio_duration": self.audio_duration,
            "audio_duration_source": self.audio_duration_source,
            "audio_bit_rate": self.audio_bit_rate,
        }


@dataclass
class VideoValidationResult:
    """Result of validating an assembled MP4 file against expected lesson specs."""

    valid: bool
    video_path: str
    expected: Dict[str, Any]
    actual: Optional[Dict[str, Any]]
    checks: Dict[str, bool] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    ffprobe_version: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class VideoManifest:
    """Atomic manifest persisted to output/<lesson_id>/video_manifest.json."""

    lesson_id: str
    source_frame_manifest: str
    config_path: Optional[str]
    output_filename: str
    output_path: str
    file_size_bytes: int
    expected_fps: int
    actual_fps: Optional[float]
    resolution: Dict[str, int]
    actual_resolution: Optional[Dict[str, Optional[int]]]
    expected_frame_count: int
    actual_frame_count: Optional[int]
    expected_duration: float
    actual_duration: Optional[float]
    codec: str
    actual_codec: Optional[str]
    pixel_format: str
    actual_pixel_format: Optional[str]
    crf: int
    preset: str
    status: str  # "succeeded" | "failed"
    assembly_status: str  # "succeeded" | "failed" | "skipped"
    validation_status: str  # "succeeded" | "failed" | "skipped"
    promoted: bool
    preserved_existing_output: bool
    started_at: str
    finished_at: str
    elapsed_seconds: float
    ffmpeg_version: Optional[str] = None
    ffprobe_version: Optional[str] = None
    ffmpeg_command: List[str] = field(default_factory=list)
    validation: Optional[Dict[str, Any]] = None
    probe: Optional[Dict[str, Any]] = None
    last_attempt: Dict[str, Any] = field(default_factory=dict)
    current_output: Dict[str, Any] = field(default_factory=dict)
    narration: Dict[str, Any] = field(default_factory=dict)
    bgm: Dict[str, Any] = field(default_factory=dict)
    sfx: Dict[str, Any] = field(default_factory=dict)
    audio_mix: Dict[str, Any] = field(default_factory=dict)
    audio_ducking: Dict[str, Any] = field(default_factory=dict)
    audio_normalization: Dict[str, Any] = field(default_factory=dict)
    audio_quality: Dict[str, Any] = field(default_factory=dict)
    git_commit_sha: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
