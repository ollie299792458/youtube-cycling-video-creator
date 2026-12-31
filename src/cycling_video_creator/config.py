"""Configuration manager for YouTube Cycling Video Creator."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


@dataclass
class VideoSettings:
    teaser_before_seconds: float = 5.0
    teaser_after_seconds: float = 5.0
    screen_duration_seconds: float = 4.0
    slow_mo_enabled: bool = True
    slow_mo_before_seconds: float = 1.5
    slow_mo_after_seconds: float = 2.0
    slow_mo_speed: float = 0.5
    card_background_color: str = "#1e293b"
    card_text_color: str = "#FFFFFF"
    card_accent_color: str = "#FFFFFF"
    card_font_path: Optional[str] = None
    review_text: bool = False
    max_full_clip_seconds: float = 240.0


@dataclass
class ChannelSettings:
    region: str = ""
    traffic_rules: str = (
        "applicable road-safety rules (e.g. safe passing clearance, not cutting across "
        "a cyclist or overtaking into a junction/crossing, no handheld phone use)"
    )
    tone: str = "sharp, direct, factual cycling-safety style"
    style_examples: List[str] = field(default_factory=list)
    extra_instructions: str = ""


@dataclass
class YouTubeSettings:
    client_secrets_file: Path = field(default_factory=lambda: Path("client_secrets.json"))
    token_file: Path = field(default_factory=lambda: Path("youtube_token.json"))
    state_file: Path = field(default_factory=lambda: Path("./output/youtube_upload_state.json"))
    timezone: str = "UTC"
    schedule_days: List[str] = field(default_factory=lambda: ["daily"])
    publish_interval_days: int = 2
    publish_time: str = "18:00"
    min_lead_hours: float = 2.0
    max_uploads_per_run: int = 5
    category_id: str = "2"
    default_tags: List[str] = field(
        default_factory=lambda: ["cycling", "dashcam", "roadsafety"]
    )
    made_for_kids: bool = False
    description_footer: str = ""
    upload_thumbnail: bool = True
    thumbnail_offset_seconds: float = 0.0


@dataclass
class InferenceSettings:
    confidence_threshold: float = 0.80
    require_review_if_no_plate: bool = True
    always_review_unreported: bool = False
    include_audio: bool = True
    high_res_plate_pass: bool = True
    proxy_fps: int = 2


@dataclass
class ReviewSettings:
    host: str = "127.0.0.1"
    port: int = 8765
    state_file: Path = field(default_factory=lambda: Path("./output/video_review_state.json"))


@dataclass
class ShortsSettings:
    enabled: bool = True
    width: int = 1080
    height: int = 1920
    max_duration_seconds: float = 59.0
    include_slow_mo: bool = True
    publish_offset_days: int = 1
    upload_thumbnail: bool = False
    hashtags: List[str] = field(default_factory=lambda: ["#shorts", "#cycling"])
    cta_text: str = "Click to my channel to see full video"
    cta_bg_color: str = "#CC0000"


@dataclass
class AppConfig:
    reports_dir: Path = field(default_factory=lambda: Path("./reports"))
    videos_dir: Path = field(default_factory=lambda: Path("./videos"))
    output_dir: Path = field(default_factory=lambda: Path("./output"))
    gemini_model: str = "gemini-3.8-flash"
    gemini_api_key: Optional[str] = None
    video: VideoSettings = field(default_factory=VideoSettings)
    channel: ChannelSettings = field(default_factory=ChannelSettings)
    youtube: YouTubeSettings = field(default_factory=YouTubeSettings)
    inference: InferenceSettings = field(default_factory=InferenceSettings)
    review: ReviewSettings = field(default_factory=ReviewSettings)
    shorts: ShortsSettings = field(default_factory=ShortsSettings)

    def ensure_output_dir(self) -> Path:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        return self.output_dir


def load_config(
    config_path: Optional[Path | str] = None,
    reports_dir: Optional[Path | str] = None,
    videos_dir: Optional[Path | str] = None,
    output_dir: Optional[Path | str] = None,
    model: Optional[str] = None,
    review_state_file: Optional[Path | str] = None,
) -> AppConfig:
    """Load configuration from YAML file, environment variables, and CLI overrides."""
    config_data: Dict[str, Any] = {}

    # Check potential YAML config paths (never auto-load config.example.yaml)
    candidate_paths = []
    if config_path:
        explicit_cp = Path(config_path).expanduser()
        if not explicit_cp.is_file():
            raise FileNotFoundError(f"Specified config file does not exist: {explicit_cp}")
        candidate_paths.append(explicit_cp)
    else:
        candidate_paths.extend([
            Path("config.local.yaml"),
            Path("config.yaml"),
        ])

    for cp in candidate_paths:
        if cp.is_file() and yaml:
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    loaded = yaml.safe_load(f)
                    if isinstance(loaded, dict):
                        config_data = loaded
                        break
            except Exception:
                pass

    paths_sec = config_data.get("paths") or {}
    gemini_sec = config_data.get("gemini") or {}
    video_sec = config_data.get("video") or {}
    channel_sec = config_data.get("channel") or {}
    youtube_sec = config_data.get("youtube") or {}
    inference_sec = config_data.get("inference") or {}
    review_sec = config_data.get("review") or {}
    shorts_sec = config_data.get("shorts") or {}

    # Priority: CLI arg > Environment var > YAML config > Default
    resolved_reports_dir = (
        reports_dir
        or os.getenv("REPORTS_DIR")
        or paths_sec.get("reports_dir")
        or "./reports"
    )
    resolved_videos_dir = (
        videos_dir
        or os.getenv("VIDEOS_DIR")
        or paths_sec.get("videos_dir")
        or "./videos"
    )
    resolved_output_dir = (
        output_dir
        or os.getenv("OUTPUT_DIR")
        or paths_sec.get("output_dir")
        or "./output"
    )
    resolved_model = (
        model
        or os.getenv("GEMINI_MODEL")
        or gemini_sec.get("model")
        or "gemini-3.8-flash"
    )
    api_key = os.getenv("GEMINI_API_KEY") or gemini_sec.get("api_key")

    video_settings = VideoSettings(
        teaser_before_seconds=float(video_sec.get("teaser_before_seconds", 5.0)),
        teaser_after_seconds=float(video_sec.get("teaser_after_seconds", 5.0)),
        screen_duration_seconds=float(video_sec.get("screen_duration_seconds", 4.0)),
        slow_mo_enabled=bool(video_sec.get("slow_mo_enabled", True)),
        slow_mo_before_seconds=float(video_sec.get("slow_mo_before_seconds", 1.5)),
        slow_mo_after_seconds=float(video_sec.get("slow_mo_after_seconds", 2.0)),
        slow_mo_speed=float(video_sec.get("slow_mo_speed", 0.5)),
        card_background_color=str(
            os.getenv("CARD_BACKGROUND_COLOR") or video_sec.get("card_background_color", "#1e293b")
        ),
        card_text_color=str(
            os.getenv("CARD_TEXT_COLOR") or video_sec.get("card_text_color", "#FFFFFF")
        ),
        card_accent_color=str(
            os.getenv("CARD_ACCENT_COLOR") or video_sec.get("card_accent_color", "#FFFFFF")
        ),
        card_font_path=(os.getenv("CARD_FONT_PATH") or video_sec.get("card_font_path") or None),
        review_text=bool(video_sec.get("review_text", False)),
        max_full_clip_seconds=float(video_sec.get("max_full_clip_seconds", 240.0)),
    )

    env_style_examples = os.getenv("CHANNEL_STYLE_EXAMPLES")
    if env_style_examples is not None:
        raw_style_examples: Any = env_style_examples
    else:
        raw_style_examples = channel_sec.get("style_examples", [])
    if isinstance(raw_style_examples, str):
        delimiter = "||" if "||" in raw_style_examples else "\n"
        style_examples = [s.strip() for s in raw_style_examples.split(delimiter) if s.strip()]
    elif isinstance(raw_style_examples, list):
        style_examples = [str(s).strip() for s in raw_style_examples if str(s).strip()]
    else:
        style_examples = []

    default_traffic_rules = (
        "applicable road-safety rules (e.g. safe passing clearance, not cutting across "
        "a cyclist or overtaking into a junction/crossing, no handheld phone use)"
    )
    channel_settings = ChannelSettings(
        region=str(
            os.getenv("CHANNEL_REGION")
            if os.getenv("CHANNEL_REGION") is not None
            else channel_sec.get("region", "")
        ).strip(),
        traffic_rules=str(
            os.getenv("CHANNEL_TRAFFIC_RULES")
            or channel_sec.get("traffic_rules")
            or default_traffic_rules
        ).strip(),
        tone=str(
            os.getenv("CHANNEL_TONE")
            or channel_sec.get("tone")
            or "sharp, direct, factual cycling-safety style"
        ).strip(),
        style_examples=style_examples,
        extra_instructions=str(
            os.getenv("CHANNEL_EXTRA_INSTRUCTIONS")
            if os.getenv("CHANNEL_EXTRA_INSTRUCTIONS") is not None
            else channel_sec.get("extra_instructions", "")
        ).strip(),
    )

    raw_schedule_days = os.getenv("YOUTUBE_SCHEDULE_DAYS") or youtube_sec.get("schedule_days", ["daily"])
    if isinstance(raw_schedule_days, str):
        schedule_days = [d.strip() for d in raw_schedule_days.split(",") if d.strip()]
    else:
        schedule_days = [str(d).strip() for d in raw_schedule_days if str(d).strip()]
    if not schedule_days:
        schedule_days = ["daily"]

    raw_tags = os.getenv("YOUTUBE_DEFAULT_TAGS")
    if raw_tags is None:
        raw_tags = youtube_sec.get("default_tags", ["cycling", "dashcam", "roadsafety"])
    if isinstance(raw_tags, str):
        default_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
    else:
        default_tags = [str(t).strip() for t in raw_tags if str(t).strip()]

    resolved_output_path = Path(resolved_output_dir).expanduser().resolve()
    resolved_state_file = (
        os.getenv("YOUTUBE_STATE_FILE")
        or youtube_sec.get("state_file")
        or str(resolved_output_path / "youtube_upload_state.json")
    )
    resolved_secrets_file = (
        os.getenv("YOUTUBE_CLIENT_SECRETS_FILE")
        or youtube_sec.get("client_secrets_file")
        or "client_secrets.json"
    )
    resolved_token_file = (
        os.getenv("YOUTUBE_TOKEN_FILE")
        or youtube_sec.get("token_file")
        or "youtube_token.json"
    )
    env_interval = os.getenv("YOUTUBE_PUBLISH_INTERVAL_DAYS")
    publish_interval_days = max(
        1,
        int(env_interval if env_interval is not None and env_interval.strip() != "" else youtube_sec.get("publish_interval_days", 2)),
    )
    env_footer = os.getenv("YOUTUBE_DESCRIPTION_FOOTER")
    description_footer = str(env_footer if env_footer is not None else youtube_sec.get("description_footer", ""))

    youtube_settings = YouTubeSettings(
        client_secrets_file=Path(resolved_secrets_file).expanduser(),
        token_file=Path(resolved_token_file).expanduser(),
        state_file=Path(resolved_state_file).expanduser(),
        timezone=str(os.getenv("YOUTUBE_TIMEZONE") or youtube_sec.get("timezone", "UTC")),
        schedule_days=schedule_days,
        publish_interval_days=publish_interval_days,
        publish_time=str(os.getenv("YOUTUBE_PUBLISH_TIME") or youtube_sec.get("publish_time", "18:00")),
        min_lead_hours=float(youtube_sec.get("min_lead_hours", 2.0)),
        max_uploads_per_run=int(youtube_sec.get("max_uploads_per_run", 5)),
        category_id=str(os.getenv("YOUTUBE_CATEGORY_ID") or youtube_sec.get("category_id", "2")),
        default_tags=default_tags,
        made_for_kids=bool(youtube_sec.get("made_for_kids", False)),
        description_footer=description_footer,
        upload_thumbnail=bool(youtube_sec.get("upload_thumbnail", True)),
        thumbnail_offset_seconds=float(youtube_sec.get("thumbnail_offset_seconds", 0.0)),
    )

    resolved_review_state_file = (
        review_state_file
        or os.getenv("REVIEW_STATE_FILE")
        or review_sec.get("state_file")
        or str(Path(resolved_state_file).expanduser().parent / "video_review_state.json")
    )

    inference_settings = InferenceSettings(
        confidence_threshold=float(inference_sec.get("confidence_threshold", 0.80)),
        require_review_if_no_plate=bool(inference_sec.get("require_review_if_no_plate", True)),
        always_review_unreported=bool(inference_sec.get("always_review_unreported", False)),
        include_audio=bool(inference_sec.get("include_audio", True)),
        high_res_plate_pass=bool(inference_sec.get("high_res_plate_pass", True)),
        proxy_fps=int(inference_sec.get("proxy_fps", 2)),
    )

    env_review_port = os.getenv("REVIEW_PORT")
    review_settings = ReviewSettings(
        host=str(os.getenv("REVIEW_HOST") or review_sec.get("host", "127.0.0.1")),
        port=int(env_review_port if env_review_port is not None and env_review_port.strip() != "" else review_sec.get("port", 8765)),
        state_file=Path(resolved_review_state_file).expanduser(),
    )

    raw_hashtags = shorts_sec.get("hashtags", ["#shorts", "#cycling"])
    if isinstance(raw_hashtags, str):
        short_hashtags = [t.strip() for t in raw_hashtags.split(",") if t.strip()]
    else:
        short_hashtags = [str(t).strip() for t in raw_hashtags if str(t).strip()]

    shorts_settings = ShortsSettings(
        enabled=bool(shorts_sec.get("enabled", True)),
        width=int(shorts_sec.get("width", 1080)),
        height=int(shorts_sec.get("height", 1920)),
        max_duration_seconds=float(shorts_sec.get("max_duration_seconds", 59.0)),
        include_slow_mo=bool(shorts_sec.get("include_slow_mo", True)),
        publish_offset_days=int(shorts_sec.get("publish_offset_days", 1)),
        upload_thumbnail=bool(shorts_sec.get("upload_thumbnail", False)),
        hashtags=short_hashtags,
        cta_text=str(shorts_sec.get("cta_text", "Click to my channel to see full video")),
        cta_bg_color=str(shorts_sec.get("cta_bg_color", "#CC0000")),
    )

    return AppConfig(
        reports_dir=Path(resolved_reports_dir).expanduser().resolve(),
        videos_dir=Path(resolved_videos_dir).expanduser().resolve(),
        output_dir=Path(resolved_output_dir).expanduser().resolve(),
        gemini_model=resolved_model,
        gemini_api_key=api_key,
        video=video_settings,
        channel=channel_settings,
        youtube=youtube_settings,
        inference=inference_settings,
        review=review_settings,
        shorts=shorts_settings,
    )
