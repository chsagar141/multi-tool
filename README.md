# Multi Tool

A local-first Flask web app with AI-powered utilities for building image datasets
and converting media files.

## Features

### Dataset Captioning
- Drag & drop images (batch supported) and caption them with a local
  [LM Studio](https://lmstudio.ai) vision model through its OpenAI-compatible API.
- Optional **trigger word** prefix and **prompt presets** (minimal, concise,
  detailed, LoRA-style tags) for building training datasets.
- Separate resize options for the image sent to the model and the copy saved
  to disk.
- Every captioned image is saved to `captioned_dataset/` together with a
  matching `.txt` caption file (the format expected by most LoRA trainers).
- **Export Dataset (ZIP)** downloads the whole `captioned_dataset/` folder.

### File Conversion
- Images: jpg, jpeg, png, webp, bmp, tiff (via Pillow, with transparency
  flattening for formats without alpha).
- Videos: mp4, mkv, webm, avi, mov (via ffmpeg).
  - Optional NVIDIA NVENC GPU encoding with automatic CPU fallback.
  - WebM output uses VP9 (or AV1) video with Opus/Vorbis audio.

### Macros
- Save reusable messages (title, comma-separated tags, content) to
  `macros.json` on the server.
- Search by title, tag, or content; one-click tag filter chips.
- Copy any macro's content straight to the clipboard (with a fallback that
  also works when the app is opened over plain HTTP from another device).
- Edit/delete saved macros, plus **Export JSON** / **Import JSON** buttons
  (import merges — matching ids are updated, new ones are added).

## Requirements

- Python 3.10+
- [ffmpeg](https://ffmpeg.org) on `PATH` (required for video conversion)
- [LM Studio](https://lmstudio.ai) running with a vision-capable model loaded

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate           # Windows
pip install -r requirements.txt
python app.py
```

Then open <http://127.0.0.1:5000>.

## Configuration (environment variables)

| Variable             | Default                         | Description                                  |
|----------------------|---------------------------------|----------------------------------------------|
| `LM_STUDIO_BASE_URL` | `http://172.30.236.175:6969/v1` | LM Studio OpenAI-compatible API base URL      |
| `LM_STUDIO_API_KEY`  | `lm-studio`                     | Bearer token (any value for a local server)  |
| `LM_STUDIO_MODEL`    | *(empty)*                       | Model id; empty = LM Studio's default model  |

## Notes

- Uploads are capped at **512 MiB** (`MAX_CONTENT_LENGTH` in `app.py`). Uploads
  are buffered fully in memory, so be careful raising this for large videos.
- The server binds to `127.0.0.1:5000` only and runs with `debug=True` — keep
  it local.
- Output accumulates in `captioned_dataset/` and `converted_files/`; clean them
  out occasionally.
- Saved macros live in `macros.json` next to `app.py` (gitignored). Use the
  Export/Import buttons to move them between machines.

## API

| Method | Path                               | Description                                                             |
|--------|------------------------------------|-------------------------------------------------------------------------|
| GET    | `/`                                | Web UI                                                                  |
| POST   | `/api/caption`                     | Caption an uploaded image (multipart: `image`, `max_dimension`, `save_dimension`, `trigger_word`, `system_prompt`, `max_tokens`) |
| GET    | `/api/convert/formats`             | Supported formats + GPU encoder availability                            |
| POST   | `/api/convert`                     | Convert an uploaded file (multipart: `file`, `target_format`, `quality`, `use_gpu`) |
| GET    | `/api/convert/download/<filename>` | Download a converted file                                               |
| GET    | `/api/dataset/export`              | Download `captioned_dataset/` as a ZIP                                 |
| GET    | `/api/macros`                      | List all saved macros                                                   |
| POST   | `/api/macros`                      | Create a macro (JSON: `title`, `content`, `tags`)                       |
| PUT    | `/api/macros/<id>`                 | Update a macro                                                          |
| DELETE | `/api/macros/<id>`                 | Delete a macro                                                          |
| GET    | `/api/macros/export`               | Download the macro store as `macros.json`                               |
| POST   | `/api/macros/import`               | Import macros from an uploaded JSON file (merged)                       |
