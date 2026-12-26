import os
import base64
import io
import json
import logging
import shutil
import subprocess
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import requests
from flask import (Flask, request, jsonify, render_template, send_file,
                   send_from_directory)
from PIL import Image

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("multi_tool")

app = Flask(__name__)

# Maximum accepted upload size (uploads are buffered fully in memory)
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024  # 512 MiB


@app.errorhandler(413)
def request_entity_too_large(e):
    """Return a JSON error when an upload exceeds the size limit."""
    limit_mib = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return jsonify({"error": f"File too large. Maximum upload size is {limit_mib} MiB."}), 413

# LM Studio configuration (override via environment variables)
LM_STUDIO_BASE_URL = os.environ.get("LM_STUDIO_BASE_URL", "http://172.30.236.175:6969/v1")
LM_STUDIO_API_KEY = os.environ.get("LM_STUDIO_API_KEY", "lm-studio")
LM_STUDIO_MODEL = os.environ.get("LM_STUDIO_MODEL", "")

# Folder where captioned images + their .txt captions are saved
SAVE_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captioned_dataset")

# Folder for converted files
CONVERT_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "converted_files")

# Macros store: a single JSON file holding saved messages (title, tags, content)
MACROS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "macros.json")
MACROS_LOCK = threading.Lock()

# Macro validation limits
MAX_MACRO_TITLE = 200
MAX_MACRO_CONTENT = 1024 * 1024      # 1 MiB per macro
MAX_MACRO_IMPORT = 5 * 1024 * 1024   # 5 MiB import file
MAX_TAG_LENGTH = 50
MAX_TAGS = 30

# Supported formats
IMAGE_FORMATS = ["jpg", "jpeg", "png", "webp", "bmp", "tiff"]
VIDEO_FORMATS = ["mp4", "mkv", "webm", "avi", "mov"]

# Encoder mappings
GPU_ENCODERS = {
    "h264": "h264_nvenc",
    "hevc": "hevc_nvenc",
    "av1": "av1_nvenc",
}
# cuvid decoders used for hardware-accelerated decoding when GPU encoding
GPU_CUVID_DECODERS = {
    "h264_nvenc": "h264_cuvid",
    "hevc_nvenc": "hevc_cuvid",
    "av1_nvenc": "av1_cuvid",
}
CPU_ENCODERS = {
    "h264": "libx264",
    "hevc": "libx265",
    "av1": "libaom-av1",
}
# WebM needs a VP9/AV1 video stream and Vorbis/Opus audio. These lists are in
# order of preference and probed for availability at startup.
WEBM_CPU_VIDEO_ENCODERS = ["libvpx-vp9", "libaom-av1"]
WEBM_AUDIO_ENCODERS = ["libopus", "libvorbis"]
# Default codec per container format
DEFAULT_VIDEO_CODEC = {
    "mp4": "h264",
    "mkv": "h264",
    "webm": "av1",
    "avi": "h264",
    "mov": "h264",
}

# Check ffmpeg availability at startup
FFMPEG_PATH = shutil.which("ffmpeg")
FFMPEG_AVAILABLE = FFMPEG_PATH is not None
GPU_ENCODERS_AVAILABLE = {}
AVAILABLE_ENCODERS = {}

if FFMPEG_AVAILABLE:
    try:
        # Probe available encoders
        result = subprocess.run(
            [FFMPEG_PATH, "-encoders"],
            capture_output=True,
            text=True,
            timeout=10
        )
        output = result.stdout
        probe_names = (
            set(GPU_ENCODERS.values())
            | set(CPU_ENCODERS.values())
            | set(WEBM_CPU_VIDEO_ENCODERS)
            | set(WEBM_AUDIO_ENCODERS)
        )
        for encoder in probe_names:
            AVAILABLE_ENCODERS[encoder] = encoder in output
        for codec, encoder in GPU_ENCODERS.items():
            GPU_ENCODERS_AVAILABLE[codec] = AVAILABLE_ENCODERS.get(encoder, False)
    except Exception:
        GPU_ENCODERS_AVAILABLE = {k: False for k in GPU_ENCODERS}
        AVAILABLE_ENCODERS = {}


def sanitize_filename(name):
    """Remove characters that are invalid in filenames."""
    invalid = '<>:"/\\|?*'
    for ch in invalid:
        name = name.replace(ch, "_")
    return name.strip() or "image"


def save_to_dataset(image_bytes, original_filename, caption, save_dimension):
    """Save the image (optionally resized, aspect ratio kept) + caption txt.

    Returns the filename of the saved image."""
    os.makedirs(SAVE_FOLDER, exist_ok=True)

    original_filename = os.path.basename(original_filename or "image.jpg")
    base, ext = os.path.splitext(original_filename)
    ext = ext.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff"):
        ext = ".jpg"
    base = sanitize_filename(base)

    # Optionally resize the saved copy (aspect ratio preserved)
    if save_dimension not in (None, "", "original"):
        try:
            dim = int(save_dimension)
            img = Image.open(io.BytesIO(image_bytes))
            if img.mode in ("RGBA", "P", "LA"):
                img = img.convert("RGB")
            img.thumbnail((dim, dim), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            if ext == ".png":
                img.save(buf, format="PNG")
            else:
                if ext != ".jpg":
                    ext = ".jpg"
                img.save(buf, format="JPEG", quality=90)
            image_bytes = buf.getvalue()
            logger.info("Resized saved copy to max %dpx", dim)
        except Exception as e:
            logger.warning("Resize failed, saving original instead: %s", e)

    # Avoid overwriting existing files
    image_path = os.path.join(SAVE_FOLDER, base + ext)
    counter = 1
    while os.path.exists(image_path):
        image_path = os.path.join(SAVE_FOLDER, f"{base}_{counter}{ext}")
        counter += 1

    with open(image_path, "wb") as f:
        f.write(image_bytes)

    caption_path = os.path.splitext(image_path)[0] + ".txt"
    with open(caption_path, "w", encoding="utf-8") as f:
        f.write(caption)

    saved_name = os.path.basename(image_path)
    logger.info("Saved: %s (+ .txt caption)", saved_name)
    return saved_name


# === Conversion Helpers ===

def get_unique_filename(folder, base, ext):
    """Generate a unique filename in the folder."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, base + ext)
    counter = 1
    while os.path.exists(path):
        path = os.path.join(folder, f"{base}_{counter}{ext}")
        counter += 1
    return path, os.path.basename(path)


def convert_image(image_bytes, original_filename, target_format, quality):
    """Convert image using Pillow."""
    target_format = target_format.lower()
    if target_format == "jpg":
        target_format = "jpeg"
    
    img = Image.open(io.BytesIO(image_bytes))
    
    # Handle transparency for formats that don't support it
    if target_format in ("jpeg", "jpg") and img.mode in ("RGBA", "P", "LA"):
        background = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        if img.mode in ("RGBA", "LA"):
            background.paste(img, mask=img.split()[-1])
            img = background
        else:
            img = img.convert("RGB")
    elif target_format == "png" and img.mode not in ("RGBA", "RGB", "P", "L"):
        img = img.convert("RGBA")
    
    output = io.BytesIO()
    save_kwargs = {"format": target_format.upper()}
    if target_format in ("jpeg", "jpg", "webp"):
        save_kwargs["quality"] = quality
        save_kwargs["optimize"] = True
    elif target_format == "png":
        save_kwargs["optimize"] = True
    
    img.save(output, **save_kwargs)
    output_bytes = output.getvalue()
    
    base = sanitize_filename(Path(original_filename).stem)
    ext = f".{target_format}"
    if target_format == "jpeg":
        ext = ".jpg"
    
    filepath, filename = get_unique_filename(CONVERT_FOLDER, base, ext)
    with open(filepath, "wb") as f:
        f.write(output_bytes)
    
    logger.info("Image converted to %s: %s", target_format, filename)
    return filename


def get_video_codec_for_format(target_format, use_gpu):
    """Determine the video codec to use based on format and GPU preference."""
    codec_name = DEFAULT_VIDEO_CODEC.get(target_format, "h264")

    if use_gpu and GPU_ENCODERS_AVAILABLE.get(codec_name, False):
        return GPU_ENCODERS[codec_name], "gpu"

    if target_format == "webm":
        # WebM defaults to AV1, but VP9 encodes much faster on CPU.
        for encoder in WEBM_CPU_VIDEO_ENCODERS:
            if AVAILABLE_ENCODERS.get(encoder):
                return encoder, "cpu"

    return CPU_ENCODERS.get(codec_name, "libx264"), "cpu"


def get_webm_audio_encoder():
    """Pick the first available WebM-compatible audio encoder."""
    for encoder in WEBM_AUDIO_ENCODERS:
        if AVAILABLE_ENCODERS.get(encoder):
            return encoder
    return "aac"  # not WebM-valid, but ffmpeg will report a clear error


def build_ffmpeg_cmd(input_path, output_path, target_format, quality, use_gpu):
    """Build ffmpeg command for video conversion."""
    codec, mode = get_video_codec_for_format(target_format, use_gpu)

    # Quality mapping: 1-100 -> CQ/CRF in the 18-28 range
    cq = int(28 - (quality / 100) * 10)

    cmd = [FFMPEG_PATH, "-y"]

    # Hardware decoding when GPU encoding
    if mode == "gpu":
        cuvid = GPU_CUVID_DECODERS.get(codec)
        if cuvid:
            cmd.extend(["-hwaccel", "cuda", "-c:v", cuvid])

    cmd.extend(["-i", input_path])
    cmd.extend(["-c:v", codec])

    if mode == "gpu":
        # NVENC constant-quality VBR driven solely by -cq
        cmd.extend(["-preset", "p4", "-rc", "vbr", "-cq", str(cq), "-b:v", "0"])
    elif codec == "libvpx-vp9":
        # VP9 true constant-quality mode with row multithreading
        cmd.extend(["-crf", str(cq), "-b:v", "0", "-row-mt", "1"])
    elif codec == "libaom-av1":
        # libaom is extremely slow without -cpu-used
        cmd.extend(["-crf", str(cq), "-b:v", "0", "-cpu-used", "4"])
    else:
        cmd.extend(["-preset", "medium", "-crf", str(cq)])

    # Audio: WebM requires Vorbis/Opus; other containers use AAC
    if target_format == "webm":
        audio_encoder = get_webm_audio_encoder()
    else:
        audio_encoder = "aac"
    cmd.extend(["-c:a", audio_encoder, "-b:a", "128k"])

    cmd.append(output_path)
    return cmd, mode


def convert_video(input_path, original_filename, target_format, quality, use_gpu):
    """Convert video using ffmpeg."""
    if not FFMPEG_AVAILABLE:
        raise RuntimeError("ffmpeg not found. Please install ffmpeg to convert videos.")
    
    base = sanitize_filename(Path(original_filename).stem)
    ext = f".{target_format}"
    output_path, filename = get_unique_filename(CONVERT_FOLDER, base, ext)
    
    cmd, mode = build_ffmpeg_cmd(input_path, output_path, target_format, quality, use_gpu)
    
    logger.info("Video conversion (%s): %s", mode, " ".join(cmd))
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        if result.returncode != 0:
            if mode == "gpu" and use_gpu:
                logger.warning("GPU encoding failed, falling back to CPU: %s",
                               result.stderr[:500])
                cmd, mode = build_ffmpeg_cmd(input_path, output_path, target_format, quality, False)
                logger.info("Retry (CPU): %s", " ".join(cmd))
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
                if result.returncode != 0:
                    raise RuntimeError(f"ffmpeg failed: {result.stderr[:1000]}")
            else:
                raise RuntimeError(f"ffmpeg failed: {result.stderr[:1000]}")
        
        logger.info("Video converted to %s (%s): %s", target_format, mode, filename)
        return filename
    except subprocess.TimeoutExpired:
        if os.path.exists(output_path):
            os.remove(output_path)
        raise RuntimeError("Video conversion timed out (1 hour)")
    except Exception as e:
        if os.path.exists(output_path):
            os.remove(output_path)
        raise


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/caption", methods=["POST"])
def caption_image():
    """Receive an uploaded image, send it to LM Studio for captioning."""
    if "image" not in request.files:
        return jsonify({"error": "No image file provided"}), 400

    file = request.files["image"]
    if file.filename == "":
        return jsonify({"error": "Empty filename"}), 400

    # Get max dimension for resizing (optional)
    max_dimension = request.form.get("max_dimension", "original")
    save_dimension = request.form.get("save_dimension", "1024")

    # Caption generation settings
    trigger_word = (request.form.get("trigger_word") or "").strip()
    system_prompt = (request.form.get("system_prompt") or "").strip()
    try:
        max_tokens = int(request.form.get("max_tokens", "300"))
        max_tokens = max(50, min(2048, max_tokens))
    except (TypeError, ValueError):
        max_tokens = 300

    try:
        # Read image bytes (keep original for saving to the dataset folder)
        original_bytes = file.read()
        image_bytes = original_bytes

        # Resize if requested
        if max_dimension != "original":
            try:
                dim = int(max_dimension)
                img = Image.open(io.BytesIO(image_bytes))
                # Convert to RGB if needed (for JPEG saving)
                if img.mode in ("RGBA", "P", "LA"):
                    img = img.convert("RGB")
                # Resize maintaining aspect ratio
                img.thumbnail((dim, dim), Image.Resampling.LANCZOS)
                # Save back to bytes
                output = io.BytesIO()
                img.save(output, format="JPEG", quality=85)
                image_bytes = output.getvalue()
                mimetype = "image/jpeg"
                logger.info("Image resized to max %dpx for LM Studio", dim)
            except Exception as resize_err:
                logger.warning("Resize failed, using original: %s", resize_err)
                mimetype = file.content_type or "image/png"
        else:
            mimetype = file.content_type or "image/png"

        # base64-encode the (possibly resized) image
        image_base64 = base64.b64encode(image_bytes).decode("utf-8")
        data_uri = f"data:{mimetype};base64,{image_base64}"

        # Build the chat completion payload (OpenAI-compatible)
        if not system_prompt:
            system_prompt = ("You are an expert image captioning assistant. "
                             "Describe the image in one concise, descriptive sentence.")

        messages = [
            {
                "role": "system",
                "content": system_prompt
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "Caption this image."
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": data_uri}
                    }
                ]
            }
        ]

        payload = {
            "model": LM_STUDIO_MODEL or "default",
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0.7
        }

        headers = {
            "Authorization": f"Bearer {LM_STUDIO_API_KEY}",
            "Content-Type": "application/json"
        }

        # Send to LM Studio
        url = f"{LM_STUDIO_BASE_URL}/chat/completions"
        response = requests.post(url, json=payload, headers=headers, timeout=120)

        if response.status_code != 200:
            return jsonify({
                "error": f"LM Studio returned {response.status_code}: {response.text}"
            }), 502

        data = response.json()
        
        # Debug: log the raw response structure
        logger.debug("LM Studio response keys: %s",
                     list(data.keys()) if isinstance(data, dict) else type(data).__name__)
        
        # Try multiple response format patterns
        caption = None
        
        # Pattern 1: OpenAI-compatible chat format
        if isinstance(data, dict) and "choices" in data and len(data["choices"]) > 0:
            choice = data["choices"][0]
            
            # Debug: log the structure of choice
            logger.debug("LM Studio choices[0] keys: %s",
                         list(choice.keys()) if isinstance(choice, dict) else type(choice).__name__)
            
            if isinstance(choice, dict):
                # Try message.content (standard OpenAI)
                if "message" in choice and isinstance(choice["message"], dict):
                    caption = choice["message"].get("content")
                    logger.debug("Found message.content: %s", caption is not None)
                
                # Try delta.content (streaming format)
                if not caption and "delta" in choice and isinstance(choice["delta"], dict):
                    caption = choice["delta"].get("content")
                    logger.debug("Found delta.content: %s", caption is not None)
                
                # Try text field (completion format)
                if not caption and "text" in choice:
                    caption = choice["text"]
                    logger.debug("Found text: %s", caption is not None)
                
                # Try direct content field
                if not caption and "content" in choice:
                    caption = choice["content"]
                    logger.debug("Found content: %s", caption is not None)
        
        # Pattern 2: Direct text/content/response fields at top level
        if not caption and isinstance(data, dict):
            for key in ["text", "content", "response", "caption", "output"]:
                if key in data:
                    caption = data[key]
                    logger.debug("Found top-level %s: %s", key, caption is not None)
                    break
        
        # Final validation
        if not caption:
            return jsonify({
                "error": f"LM Studio returned unexpected format. Keys: {list(data.keys()) if isinstance(data, dict) else type(data).__name__}. choices[0] keys: {list(data['choices'][0].keys()) if data.get('choices') and len(data['choices']) > 0 else 'N/A'}"
            }), 502
        
        # Clean up caption text
        if isinstance(caption, str):
            caption = caption.strip()
        else:
            caption = str(caption)

        # Prepend trigger word if provided (for training datasets)
        if trigger_word:
            caption = f"{trigger_word}, {caption}"
        
        logger.info("Extracted caption: %s...", caption[:100])
        
        # Save the image + caption to the dataset folder
        saved_name = None
        try:
            saved_name = save_to_dataset(original_bytes, file.filename, caption, save_dimension)
        except Exception as save_err:
            logger.warning("Failed to save image/caption: %s", save_err)

        return jsonify({"caption": caption, "saved": saved_name})

    except requests.exceptions.ConnectionError:
        return jsonify({
            "error": "Could not connect to LM Studio. Is it running? (default: http://localhost:1234)"
        }), 503
    except requests.exceptions.Timeout:
        return jsonify({"error": "LM Studio request timed out (120s). Try a smaller image."}), 504
    except Exception as e:
        return jsonify({"error": f"Unexpected error: {str(e)}"}), 500


# === Conversion API Routes ===

@app.route("/api/convert/formats", methods=["GET"])
def get_convert_formats():
    """Return supported conversion formats."""
    return jsonify({
        "image_formats": IMAGE_FORMATS,
        "video_formats": VIDEO_FORMATS,
        "ffmpeg_available": FFMPEG_AVAILABLE,
        "gpu_encoders": GPU_ENCODERS_AVAILABLE
    })


@app.route("/api/convert", methods=["POST"])
def convert_file():
    """Convert uploaded image or video to target format."""
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "Empty filename"}), 400
    
    target_format = (request.form.get("target_format") or "").lower()
    if not target_format:
        return jsonify({"error": "No target format specified"}), 400
    
    try:
        quality = int(request.form.get("quality", "85"))
        quality = max(1, min(100, quality))
    except (TypeError, ValueError):
        quality = 85
    
    use_gpu = request.form.get("use_gpu", "false").lower() == "true"
    
    original_filename = file.filename
    original_bytes = file.read()
    
    # Determine if image or video by extension
    ext = Path(original_filename).suffix.lower().lstrip(".")
    is_video = ext in VIDEO_FORMATS
    is_image = ext in IMAGE_FORMATS or ext in ("gif",)
    
    # If extension not recognized, try to detect from content type
    if not is_video and not is_image:
        content_type = file.content_type or ""
        if content_type.startswith("video/"):
            is_video = True
        elif content_type.startswith("image/"):
            is_image = True
    
    if not is_video and not is_image:
        return jsonify({"error": f"Unsupported file type: {ext or content_type}"}), 400
    
    # Validate target format matches file type
    if is_image and target_format not in IMAGE_FORMATS:
        return jsonify({"error": f"Invalid image format: {target_format}"}), 400
    if is_video and target_format not in VIDEO_FORMATS:
        return jsonify({"error": f"Invalid video format: {target_format}"}), 400
    
    if is_video and not FFMPEG_AVAILABLE:
        return jsonify({"error": "ffmpeg not available on server. Cannot convert videos."}), 500
    
    try:
        if is_image:
            filename = convert_image(original_bytes, original_filename, target_format, quality)
        else:
            # Save video to temp file for ffmpeg
            with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
                tmp.write(original_bytes)
                tmp_path = tmp.name
            
            try:
                filename = convert_video(tmp_path, original_filename, target_format, quality, use_gpu)
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        
        return jsonify({
            "filename": filename,
            "download_url": f"/api/convert/download/{filename}"
        })
    
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 500
    except Exception as e:
        return jsonify({"error": f"Conversion failed: {str(e)}"}), 500


@app.route("/api/convert/download/<filename>")
def download_converted(filename):
    """Serve converted file for download."""
    safe_filename = sanitize_filename(filename)
    return send_from_directory(CONVERT_FOLDER, safe_filename, as_attachment=True)


@app.route("/api/dataset/export", methods=["GET"])
def export_dataset():
    """Zip the captioned dataset folder (images + .txt captions) for download."""
    if not os.path.isdir(SAVE_FOLDER):
        return jsonify({"error": "No dataset yet. Caption some images first."}), 404

    entries = sorted(
        name for name in os.listdir(SAVE_FOLDER)
        if os.path.isfile(os.path.join(SAVE_FOLDER, name))
    )
    if not entries:
        return jsonify({"error": "Dataset folder is empty. Caption some images first."}), 404

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in entries:
            zf.write(os.path.join(SAVE_FOLDER, name), arcname=name)
    buf.seek(0)

    logger.info("Exported dataset ZIP with %d files", len(entries))
    return send_file(buf, as_attachment=True,
                     download_name="captioned_dataset.zip",
                     mimetype="application/zip")


# === Macros Helpers ===

def _now_iso():
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_tags(tags):
    """Clean a tag list: strip, lowercase, drop empties, dedupe (order kept)."""
    if tags is None:
        return []
    if not isinstance(tags, list):
        raise ValueError("tags must be a list of strings")
    seen = set()
    result = []
    for tag in tags[:MAX_TAGS]:
        if not isinstance(tag, str):
            raise ValueError("tags must be a list of strings")
        tag = tag.strip().lower()[:MAX_TAG_LENGTH]
        if tag and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def validate_macro_payload(data):
    """Validate a macro create/update payload.

    Returns (fields, None) on success or (None, error_message) on failure.
    """
    if not isinstance(data, dict):
        return None, "Request body must be a JSON object"
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        return None, "Title is required"
    title = title.strip()
    if len(title) > MAX_MACRO_TITLE:
        return None, f"Title is too long (max {MAX_MACRO_TITLE} characters)"
    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        return None, "Content is required"
    if len(content) > MAX_MACRO_CONTENT:
        return None, "Content is too large (max 1 MiB)"
    try:
        tags = normalize_tags(data.get("tags"))
    except ValueError as e:
        return None, str(e)
    return {"title": title, "content": content, "tags": tags}, None


def load_macros():
    """Read the macros store from disk.

    A missing file is an empty store. A corrupt file is moved aside (never
    silently overwritten) and reported as an empty store.
    """
    if not os.path.exists(MACROS_FILE):
        return []
    try:
        with open(MACROS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            raise ValueError("macros.json must contain a JSON array")
        return [m for m in data if isinstance(m, dict)]
    except (json.JSONDecodeError, ValueError, OSError) as e:
        backup = f"{MACROS_FILE}.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        try:
            os.replace(MACROS_FILE, backup)
            logger.error("macros.json unreadable (%s); moved aside to %s", e, backup)
        except OSError:
            logger.error("macros.json unreadable (%s); could not move it aside", e)
        return []


def save_macros(macros):
    """Atomically write the macros list to disk (temp file + replace)."""
    tmp_path = MACROS_FILE + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(macros, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, MACROS_FILE)


# === Macros API Routes ===

@app.route("/api/macros", methods=["GET"])
def list_macros():
    """List all saved macros."""
    with MACROS_LOCK:
        macros = load_macros()
    return jsonify({"macros": macros})


@app.route("/api/macros", methods=["POST"])
def create_macro():
    """Create a new macro (JSON body: title, content, tags)."""
    fields, error = validate_macro_payload(request.get_json(silent=True))
    if error:
        return jsonify({"error": error}), 400
    macro = {
        "id": uuid.uuid4().hex,
        **fields,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    with MACROS_LOCK:
        macros = load_macros()
        macros.append(macro)
        save_macros(macros)
    logger.info("Macro created: %s", macro["title"])
    return jsonify(macro), 201


@app.route("/api/macros/<macro_id>", methods=["PUT"])
def update_macro(macro_id):
    """Update an existing macro."""
    fields, error = validate_macro_payload(request.get_json(silent=True))
    if error:
        return jsonify({"error": error}), 400
    with MACROS_LOCK:
        macros = load_macros()
        for macro in macros:
            if macro.get("id") == macro_id:
                macro.update(fields)
                macro["updated_at"] = _now_iso()
                save_macros(macros)
                logger.info("Macro updated: %s", macro["title"])
                return jsonify(macro)
    return jsonify({"error": "Macro not found"}), 404


@app.route("/api/macros/<macro_id>", methods=["DELETE"])
def delete_macro(macro_id):
    """Delete a macro."""
    with MACROS_LOCK:
        macros = load_macros()
        remaining = [m for m in macros if m.get("id") != macro_id]
        if len(remaining) == len(macros):
            return jsonify({"error": "Macro not found"}), 404
        save_macros(remaining)
    logger.info("Macro deleted: %s", macro_id)
    return jsonify({"deleted": macro_id})


@app.route("/api/macros/export", methods=["GET"])
def export_macros():
    """Download the macros store as a JSON file."""
    with MACROS_LOCK:
        macros = load_macros()
    payload = json.dumps(macros, ensure_ascii=False, indent=2)
    buf = io.BytesIO(payload.encode("utf-8"))
    logger.info("Exported %d macros", len(macros))
    return send_file(buf, as_attachment=True,
                     download_name="macros.json",
                     mimetype="application/json")


@app.route("/api/macros/import", methods=["POST"])
def import_macros():
    """Import macros from an uploaded JSON file (merged into the store).

    Entries whose id already exists overwrite that macro; all other valid
    entries are appended. Invalid entries are skipped and counted. A raw
    JSON array (or {"macros": [...]} wrapper) body is also accepted.
    """
    file = request.files.get("file")
    if file is None or file.filename == "":
        data = request.get_json(silent=True)
        if data is None:
            return jsonify({"error": "No JSON file uploaded"}), 400
    else:
        raw = file.read()
        if len(raw) > MAX_MACRO_IMPORT:
            limit_mib = MAX_MACRO_IMPORT // (1024 * 1024)
            return jsonify({"error": f"Import file too large (max {limit_mib} MiB)"}), 413
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            return jsonify({"error": f"Invalid JSON file: {e}"}), 400

    if isinstance(data, dict) and isinstance(data.get("macros"), list):
        data = data["macros"]  # accept {"macros": [...]} wrappers
    if not isinstance(data, list):
        return jsonify({"error": "Expected a JSON array of macros"}), 400

    imported = 0
    merged = 0
    skipped = 0
    with MACROS_LOCK:
        macros = load_macros()
        by_id = {m.get("id"): m for m in macros}
        for entry in data:
            if not isinstance(entry, dict):
                skipped += 1
                continue
            fields, _error = validate_macro_payload(entry)
            if fields is None:
                skipped += 1
                continue
            entry_id = entry.get("id")
            if not isinstance(entry_id, str) or not entry_id:
                entry_id = uuid.uuid4().hex
            if entry_id in by_id:
                by_id[entry_id].update(fields)
                by_id[entry_id]["updated_at"] = _now_iso()
                merged += 1
            else:
                created_at = entry.get("created_at")
                if not isinstance(created_at, str) or not created_at:
                    created_at = _now_iso()
                by_id[entry_id] = {
                    "id": entry_id,
                    **fields,
                    "created_at": created_at,
                    "updated_at": _now_iso(),
                }
                imported += 1
        save_macros(list(by_id.values()))

    logger.info("Macros imported: %d added, %d merged, %d skipped",
                imported, merged, skipped)
    return jsonify({"imported": imported, "merged": merged, "skipped": skipped})


if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=5000)