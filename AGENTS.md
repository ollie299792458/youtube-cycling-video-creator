# AGENTS.md — Project Guide & Key Learnings

Guidance and hard-won lessons for AI agents working on `youtube-cycling-video-creator`.

---

## 1. Core Pipeline & Safety Rules

- **3-part video structure**: Source clips are already pre-trimmed 2–4 minute police submission clips. Every output video (`<ref>_completed.mp4`) follows:
  1. **Teaser** (~10s window around the incident timestamp, or clip midpoint if unknown).
  2. **1–2 full-screen explanation slides** (default `4.0s` each).
  3. **Full clip** (the complete 2–4 minute source recording).
- **Strictly read-only on source folders**: Never modify, rename, move, or write anything inside `reports_dir` or `videos_dir`. Only write temp files to `tempfile.TemporaryDirectory()` and final outputs to `output_dir`.
- **Do not auto-load `config.example.yaml`**: [`load_config`](src/cycling_video_creator/config.py) only reads `config.local.yaml`, `config.yaml`, or an explicit `--config` path so placeholder paths never mask real configuration.

---

## 2. Privacy & Local PII Stripping

- **Never send raw PDFs to Gemini**: Police online report PDFs contain sensitive personal details (`Your details` — full name, DOB, email, phone, home address/postcode — plus `Their details`, `Witnesses`, and `Sign` / `Signature box`).
- **Always sanitize locally first**: [`extract_sanitized_report_text`](src/cycling_video_creator/report_parser.py) extracts text locally with `pypdf` and strips PII sections, legal boilerplate, emails, and UK mobile numbers via [`sanitize_report_text`](src/cycling_video_creator/report_parser.py) before sending only the sanitized excerpt to Gemini.
- **Audit flag**: Use `--show-sanitized-text` with `--dry-run` to inspect the exact text sent to the API.

---

## 3. Channel Slide Style & Editorial Tone

- **Visual design** ([`card_renderer.py`](src/cycling_video_creator/card_renderer.py)):
  - Solid background (`video.card_background_color` / `CARD_BACKGROUND_COLOR`, default `#1e293b`).
  - Large, horizontally and vertically centered white sans-serif text (optional `CARD_FONT_PATH` / `video.card_font_path`, falling back to common Linux, macOS, Windows, and WSL sans-serif fonts).
  - Minimal layout: **no** headers, accent bars, divider lines, or identifying footers.
- **Copywriting rules** ([`report_parser.py`](src/cycling_video_creator/report_parser.py)):
  - Configurable via `channel.*` in `config.yaml` or `CHANNEL_*` environment variables (`CHANNEL_REGION`, `CHANNEL_TONE`, `CHANNEL_TRAFFIC_RULES`, `CHANNEL_STYLE_EXAMPLES`, `CHANNEL_EXTRA_INSTRUCTIONS`).
  - 1–2 punchy, 1-sentence slides (~10–18 words, max ~105 characters) using the configured channel tone and examples.
  - **Be directly critical of dangerous/selfish driving**: Never hedge or soften with passive phrasing (e.g., avoid *"leaves zero room for error"*); call out real-world danger such as forcing heavy braking to avoid a collision, cutting across right after overtaking, or squeezing past well under 1.5m.
  - Include the **vehicle license plate** and the configured road-safety rule context (and an optional rhetorical question).
  - **No group generalizations**: Do not stereotype vehicle types or driver groups (e.g., avoid *"white van drivers"*, *"taxi drivers"*, *"all drivers"*); focus strictly on the individual driver's actions.
  - **No other identifiers** on slides: no police report ref, date/time, street address/postcode, or personal names.
  - **No claimed police outcomes**: Do not invent or state fines, points, or driver courses (outcomes are unknown).
- **Interactive approval**: Use `--review-text` (or `video.review_text: true` in `config.yaml`) to `[a]pprove`, `[e]dit` slides/title, `[r]egenerate` with Gemini feedback, or `[q]uit` before rendering. Re-render edited `<ref>_metadata.json` files without calling Gemini via `--from-metadata`.

---

## 4. Gemini API & SDK Conventions

- **Current SDK & API only**: Use `google-genai >= 2.30.1` and `client.interactions.create(...)` with `response_format={"type": "text", "mime_type": "application/json", "schema": ...}`. Never use deprecated `google-generativeai` or `generate_content`.
- **Models & 503 resilience**: Default to `gemini-3.8-flash`. Because `gemini-3.8-flash` occasionally returns transient `503 Service Unavailable` spikes under high demand, [`parse_police_report`](src/cycling_video_creator/report_parser.py) automatically falls back to `gemini-3.5-flash-lite` on 503 (or you can pass `--model gemini-3.5-flash-lite`).
- **Fail fast without an API key**: [`parse_police_report`](src/cycling_video_creator/report_parser.py) raises `RuntimeError` if `GEMINI_API_KEY` or `google-genai` is missing; offline regex parsing only runs when `--offline-fallback` (`allow_fallback=True`) is explicitly passed.

---

## 5. Real-World Data & Filesystem Gotchas

- **Police exhibit prefixes & spaces**: Reports may format filenames like `EX/1 20250615_0830_close_pass_AB12 CDE.mp4`. [`sanitize_filename_candidate`](src/cycling_video_creator/video_finder.py) strips leading `<letters>/<digits>` exhibit prefixes while preserving spaces in the filename.
- **Network-share performance**: A full recursive `rglob` across a mounted network drive can be slow. [`find_video_file`](src/cycling_video_creator/video_finder.py) checks root and the leading 4-digit year subfolder (e.g., `2025/`) first for fast direct hits, and caches the full recursive directory index in memory for subsequent lookups in the same process/batch ([`clear_video_index_cache`](src/cycling_video_creator/video_finder.py) resets it).
- **Linux/WSL Python install**: On systems without `python3-venv`, install editable deps in a user environment as needed (or use a standard virtual environment).

---

## 6. FFmpeg Gotchas ([`video_editor.py`](src/cycling_video_creator/video_editor.py) & [`card_renderer.py`](src/cycling_video_creator/card_renderer.py))

- **Concat stream ordering**: FFmpeg's `concat=n=...:v=1:a=1` requires **interleaved** streams (`[v0][a0][v1][a1][v2][a2]`), not grouped `[v0][v1][v2][a0][a1][a2]`.
- **Sample Aspect Ratio mismatches**: Always normalize with `setsar=1` alongside `scale` and `fps` so generated card clips and camera footage concatenate cleanly.
- **Silent source videos**:
  - Input options like `-f lavfi -t ... -i anullsrc=...` must appear **before** output encoding/filter options (`-vf`, `-c:v`, `-c:a`).
  - When `props.has_audio` is `False`, `assemble_video` must synthesize a silent `[aN]` stream in `-filter_complex` instead of referencing `[{i}:a]`.
- **FFmpeg fallback card rendering**: `drawline` is not a valid FFmpeg filter (use `drawbox`), and replace `'` with a typographic apostrophe (`\u2019`) inside single-quoted `drawtext=text='...'` strings.

---

## 7. Bulk Batch Processing & Testing

- **Batch runner** ([`batch.py`](src/cycling_video_creator/batch.py) / `cycling-video-batch`):
  - Normalizes structured report refs (`\d{3}-\d+-\d{2}-\d{4}-[A-Za-z]+`, e.g., `966-...-XX`, `207-...-XXXX`), deduplicates addendum PDFs by preferring the shorter base filename, supports `--only-form-submissions`, pauses `--delay-seconds` (default `2.0s`) between items, isolates per-report errors, and writes `batch_summary.json`.
  - Resumable by default: skips reports already marked `uploaded` in `youtube.state_file` AND skips existing `<ref>_completed.mp4` (or `--dry-run` `<ref>_metadata.json`) unless `--overwrite` is passed.
  - Pass `--upload` to run the full create-and-upload pipeline in one go (also supports `--max-uploads`, `--start-date`, `--draft-only`, `--no-thumbnail`, and `--delete-mp4-after-upload`).
  - Uses `--pdf <path>` in [`cli.py`](src/cycling_video_creator/cli.py) to bypass redundant folder lookups.
- **Running tests**:
  ```bash
  PYTHONPATH=src python3 -m unittest discover tests
  ```
- **Hermetic test rule**: `load_config()` loads `.env` via `python-dotenv` at import time. Tests that exercise `--offline-fallback` or missing-key error handling must patch `os.environ` (`GEMINI_API_KEY=""`) so a developer's local `.env` key never triggers live API calls during unit tests.

---

## 8. Multimodal Timestamping & YouTube Scheduling

- **Multimodal incident timestamping** ([`incident_locator.py`](src/cycling_video_creator/incident_locator.py)):
  - Police report PDFs often only state rough estimates (*"2 mins before..."*). Before cutting the teaser, [`cli.py`](src/cycling_video_creator/cli.py) extracts a lightweight 480p 2fps silent proxy (up to `180s` around the estimate, or the whole clip if `<= 180s`) and calls Gemini (`interactions.create`) to pinpoint the exact incident second, then runs Pass 2 high-resolution frame verification (with one automatic retry on rejection) so both the opening teaser and the thumbnail land on the offence. `locator_verified` and `locator_verification_note` are recorded in `<ref>_metadata.json`. Skip with `--no-auto-timestamp` or override with `--incident-time`.
- **YouTube Shorts & dual scheduling** ([`card_renderer.py`](src/cycling_video_creator/card_renderer.py), [`video_editor.py`](src/cycling_video_creator/video_editor.py), [`upload_cli.py`](src/cycling_video_creator/upload_cli.py)):
  - Renders a companion 9:16 `<ref>_short.mp4` (`1080x1920` letterboxed with explanation slides above/below and a CTA pill) alongside `<ref>_completed.mp4` unless `--no-short` is passed.
  - Uploads Shorts on staggered off-days (linking `Full video: https://youtu.be/<id>`) unless `--no-shorts` is passed; upload pending Shorts alone with `--shorts-only`.
  - Refresh title, description, and tags for already-uploaded regular videos and/or Shorts in-place on YouTube (50 quota units per changed video, skipping unchanged snippets) with `--update-metadata` (combinable with optional `report_ref`, `--no-shorts`, `--shorts-only`, and `--dry-run`).
- **YouTube scheduling & upload** ([`upload_cli.py`](src/cycling_video_creator/upload_cli.py), [`youtube_uploader.py`](src/cycling_video_creator/youtube_uploader.py), [`scheduler.py`](src/cycling_video_creator/scheduler.py), [`upload_state.py`](src/cycling_video_creator/upload_state.py), [`thumbnail_generator.py`](src/cycling_video_creator/thumbnail_generator.py)):
  - **Oldest-to-newest queue**: Discovers `<ref>_completed.mp4` + `<ref>_metadata.json` sorted by `incident_date` ascending (falling back to `YYYYMMDD` filename prefix).
  - **Slot scheduler**: Schedules uploads at `youtube.publish_time` in `youtube.timezone` (default `18:00 UTC`, handling DST via `zoneinfo.ZoneInfo` when a regional timezone is set) strictly after `max(now + min_lead_hours, latest_occupied_slot + publish_interval_days)`.
  - **State & cloud-synced backup**: Persists `youtube_upload_state.json` atomically (`tempfile.mkstemp` + `os.fsync` + `os.replace`) at `youtube.state_file` (e.g. a cloud-synced folder such as Google Drive, Dropbox, or OneDrive). Seed manual/historical uploads with `--seed <ref> --published-at <ISO>`.
  - **API constraints**: Default YouTube Data API v3 quota is `10,000` units/day (`videos.insert` = `1,600` + `thumbnails.set` = `50` = `1,650`/video), so `max_uploads_per_run` defaults to `5`. End screens are not supported by the YouTube Data API v3, so direct YouTube Studio editor URLs (`studio.youtube.com/video/<id>/editor`) are printed for 1-click **Import from video**. Unverified post-July-2020 Google Cloud projects lock API uploads to `private` until YouTube's API Compliance Audit is approved.
  - **Secrets**: `client_secrets.json` and `youtube_token.json` are gitignored; authenticate once via `cycling-video-upload --auth-only`.

---

## 9. Public Repository & Git Hygiene

- **Never commit real incident data or personal specifics**: Never put real police report reference numbers, real vehicle registration plates, real YouTube video IDs, personal exhibit initials, real incident dates/locations, local machine/drive paths, or channel-specific quotes/colors into source code, tests, docs, commit messages, or branch names. Always use synthetic placeholders (e.g. `AB12 CDE`, `966-00001-25-0101-VE`, `EX/1`, `TEST_VID_001`).
- **Keep personal & channel specifics in `.env` / `config.yaml`**: Put API keys, folder paths, card branding (`CARD_BACKGROUND_COLOR`, `CARD_FONT_PATH`), editorial tone/examples (`CHANNEL_REGION`, `CHANNEL_TONE`, `CHANNEL_TRAFFIC_RULES`, `CHANNEL_STYLE_EXAMPLES`, `CHANNEL_EXTRA_INSTRUCTIONS`), and YouTube schedule/tags (`YOUTUBE_TIMEZONE`, `YOUTUBE_DEFAULT_TAGS`, `YOUTUBE_DESCRIPTION_FOOTER`) exclusively in gitignored `.env` or `config.yaml` files.
- **Branch & history hygiene**: Keep ad-hoc/incident-specific branches local-only and do not push them to `origin`. Before pushing, verify staged files and check for accidental identifiers/secrets; if sensitive data is ever committed, rewrite history (e.g. orphan squash or `git-filter-repo`) before pushing or making the repo public.
