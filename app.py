import os
import base64
import io
import requests
from flask import Flask, request, jsonify, render_template
from PIL import Image

app = Flask(__name__)

# LM Studio configuration (override via environment variables)
LM_STUDIO_BASE_URL = os.environ.get("LM_STUDIO_BASE_URL", "http://172.30.236.175:6969/v1")
LM_STUDIO_API_KEY = os.environ.get("LM_STUDIO_API_KEY", "lm-studio")
LM_STUDIO_MODEL = os.environ.get("LM_STUDIO_MODEL", "")

# Folder where captioned images + their .txt captions are saved
SAVE_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captioned_dataset")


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
            if img.mode in ("RGBA", "P"):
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
            print(f"[Save] Resized saved copy to max {dim}px")
        except Exception as e:
            print(f"[Save] Resize failed, saving original instead: {e}")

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
    print(f"[Save] Saved: {saved_name} (+ .txt caption)")
    return saved_name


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
                if img.mode in ("RGBA", "P"):
                    img = img.convert("RGB")
                # Resize maintaining aspect ratio
                img.thumbnail((dim, dim), Image.Resampling.LANCZOS)
                # Save back to bytes
                output = io.BytesIO()
                img.save(output, format="JPEG", quality=85)
                image_bytes = output.getvalue()
                mimetype = "image/jpeg"
                print(f"[Resize] Image resized to max {dim}px")
            except Exception as resize_err:
                print(f"[Resize] Resize failed, using original: {resize_err}")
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
        print(f"[LM Studio] Response keys: {list(data.keys()) if isinstance(data, dict) else 'not a dict'}")
        
        # Try multiple response format patterns
        caption = None
        
        # Pattern 1: OpenAI-compatible chat format
        if isinstance(data, dict) and "choices" in data and len(data["choices"]) > 0:
            choice = data["choices"][0]
            
            # Debug: log the structure of choice
            print(f"[LM Studio] choices[0] keys: {list(choice.keys()) if isinstance(choice, dict) else 'not a dict'}")
            
            if isinstance(choice, dict):
                # Try message.content (standard OpenAI)
                if "message" in choice and isinstance(choice["message"], dict):
                    caption = choice["message"].get("content")
                    print(f"[LM Studio] Found message.content: {caption is not None}")
                
                # Try delta.content (streaming format)
                if not caption and "delta" in choice and isinstance(choice["delta"], dict):
                    caption = choice["delta"].get("content")
                    print(f"[LM Studio] Found delta.content: {caption is not None}")
                
                # Try text field (completion format)
                if not caption and "text" in choice:
                    caption = choice["text"]
                    print(f"[LM Studio] Found text: {caption is not None}")
                
                # Try direct content field
                if not caption and "content" in choice:
                    caption = choice["content"]
                    print(f"[LM Studio] Found content: {caption is not None}")
        
        # Pattern 2: Direct text/content/response fields at top level
        if not caption and isinstance(data, dict):
            for key in ["text", "content", "response", "caption", "output"]:
                if key in data:
                    caption = data[key]
                    print(f"[LM Studio] Found top-level {key}: {caption is not None}")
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
        
        print(f"[LM Studio] Extracted caption: {caption[:100]}...")
        
        # Save the image + caption to the dataset folder
        saved_name = None
        try:
            saved_name = save_to_dataset(original_bytes, file.filename, caption, save_dimension)
        except Exception as save_err:
            print(f"[Save] Failed to save image/caption: {save_err}")

        return jsonify({"caption": caption, "saved": saved_name})

    except requests.exceptions.ConnectionError:
        return jsonify({
            "error": "Could not connect to LM Studio. Is it running? (default: http://localhost:1234)"
        }), 503
    except requests.exceptions.Timeout:
        return jsonify({"error": "LM Studio request timed out (120s). Try a smaller image."}), 504
    except Exception as e:
        return jsonify({"error": f"Unexpected error: {str(e)}"}), 500


if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=5000)
