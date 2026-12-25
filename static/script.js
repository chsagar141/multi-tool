document.addEventListener("DOMContentLoaded", () => {
    const dropZone = document.getElementById("dropZone");
    const fileInput = document.getElementById("fileInput");
    const galleryGrid = document.getElementById("galleryGrid");
    const actions = document.getElementById("actions");
    const captionBtn = document.getElementById("captionBtn");
    const clearBtn = document.getElementById("clearBtn");

    let files = []; // Array of { file, previewURL, galleryElement }

    // --- Theme Management ---
    const themeToggle = document.getElementById("themeToggle");
    const themeIcon = themeToggle?.querySelector(".theme-icon");
    
    // Check for saved theme preference or system preference
    function getSystemTheme() {
        return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }
    
    function applyTheme(theme) {
        document.documentElement.setAttribute("data-theme", theme);
        if (themeIcon) {
            themeIcon.textContent = theme === "dark" ? "☀️" : "🌙";
        }
        localStorage.setItem("theme", theme);
    }
    
    function toggleTheme() {
        const current = document.documentElement.getAttribute("data-theme") || getSystemTheme();
        const next = current === "dark" ? "light" : "dark";
        applyTheme(next);
    }
    
    // Initialize theme
    const savedTheme = localStorage.getItem("theme");
    const initialTheme = savedTheme || getSystemTheme();
    applyTheme(initialTheme);
    
    // Listen for system theme changes
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => {
        if (!localStorage.getItem("theme")) {
            applyTheme(e.matches ? "dark" : "light");
        }
    });
    
    // Theme toggle button
    themeToggle?.addEventListener("click", toggleTheme);

    // --- Tab Navigation ---
    const tabButtons = document.querySelectorAll(".tab-btn");
    const tabPanels = document.querySelectorAll(".tab-panel");

    tabButtons.forEach(btn => {
        btn.addEventListener("click", () => {
            const targetTab = btn.getAttribute("data-tab");

            // Update button states
            tabButtons.forEach(b => b.classList.remove("active"));
            btn.classList.add("active");

            // Update panel visibility
            tabPanels.forEach(panel => {
                panel.classList.remove("active");
                if (panel.id === targetTab) {
                    panel.classList.add("active");
                }
            });
        });
    });

    // --- Click to browse ---
    dropZone.addEventListener("click", () => fileInput.click());

    // --- Drag & Drop ---
    dropZone.addEventListener("dragover", (e) => {
        e.preventDefault();
        dropZone.classList.add("dragover");
    });

    dropZone.addEventListener("dragleave", () => {
        dropZone.classList.remove("dragover");
    });

    dropZone.addEventListener("drop", (e) => {
        e.preventDefault();
        dropZone.classList.remove("dragover");
        handleFiles(e.dataTransfer.files);
    });

    // --- File input change ---
    fileInput.addEventListener("change", () => {
        handleFiles(fileInput.files);
        fileInput.value = ""; // reset so same file can be re-selected
    });

    // --- Handle incoming files ---
    function handleFiles(fileList) {
        const imageFiles = Array.from(fileList).filter(f => f.type.startsWith("image/"));
        if (imageFiles.length === 0) return;

        imageFiles.forEach(file => {
            const previewURL = URL.createObjectURL(file);
            const galleryElement = createGalleryItem(file, previewURL);
            files.push({ file, previewURL, galleryElement });
            galleryGrid.appendChild(galleryElement);
        });

        actions.style.display = files.length > 0 ? "flex" : "none";
    }

    // --- Create gallery item ---
    function createGalleryItem(file, previewURL) {
        const div = document.createElement("div");
        div.className = "gallery-item";

        const img = document.createElement("img");
        img.src = previewURL;
        img.alt = file.name;

        const removeBtn = document.createElement("button");
        removeBtn.className = "remove-btn";
        removeBtn.textContent = "×";
        removeBtn.title = "Remove";
        removeBtn.addEventListener("click", () => {
            URL.revokeObjectURL(previewURL);
            const index = files.findIndex(f => f.previewURL === previewURL);
            if (index > -1) files.splice(index, 1);
            div.remove();
            actions.style.display = files.length > 0 ? "flex" : "none";
        });

        const captionArea = document.createElement("div");
        captionArea.className = "caption-area";

        const label = document.createElement("div");
        label.className = "caption-label";
        label.textContent = file.name;
        label.title = file.name;

        const captionText = document.createElement("div");
        captionText.className = "caption-text loading";
        captionText.textContent = "⏳ Waiting to be captioned...";

        captionArea.appendChild(label);
        captionArea.appendChild(captionText);

        div.appendChild(img);
        div.appendChild(removeBtn);
        div.appendChild(captionArea);

        return div;
    }

    // --- Clear all ---
    clearBtn.addEventListener("click", () => {
        files.forEach(item => URL.revokeObjectURL(item.previewURL));
        files = [];
        galleryGrid.innerHTML = "";
        actions.style.display = "none";
        const pc = document.getElementById("progressContainer");
        if (pc) pc.style.display = "none";
    });

    // --- Export dataset as ZIP ---
    const exportBtn = document.getElementById("exportBtn");
    const exportStatus = document.getElementById("exportStatus");

    exportBtn?.addEventListener("click", async () => {
        exportBtn.disabled = true;
        exportStatus.textContent = "Preparing ZIP...";

        try {
            const response = await fetch("/api/dataset/export");
            if (!response.ok) {
                const data = await response.json().catch(() => ({}));
                throw new Error(data.error || `HTTP ${response.status}`);
            }

            const blob = await response.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = "captioned_dataset.zip";
            document.body.appendChild(a);
            a.click();
            a.remove();
            URL.revokeObjectURL(url);
            exportStatus.textContent = "Downloaded captioned_dataset.zip";
        } catch (err) {
            console.error("[Export] Error:", err);
            exportStatus.textContent = `Export failed: ${err.message}`;
        } finally {
            exportBtn.disabled = false;
        }
    });

    // --- System Prompt Presets ---
    const systemPrompt = document.getElementById("systemPrompt");
    const promptPreset = document.getElementById("promptPreset");

    const PROMPT_PRESETS = {
        minimal: "Describe the image in 5-10 words. Output only the caption text, nothing else.",
        concise: "You are an expert image captioning assistant. Describe the image in one concise, descriptive sentence, like \"photo of a young woman standing in a garden\".",
        detailed: "You are an expert image captioning assistant. Describe the image in 2-3 sentences. Cover the main subject, setting, colors, lighting, mood, and any notable details or text visible in the image.",
        dataset: "You are an expert captioner for AI training datasets. Describe the image as a single line of comma-separated descriptive tags covering the subject, appearance, clothing, pose, background, and style (e.g. \"woman, blonde hair, red dress, standing, garden, sunny\"). Output only the tags."
    };

    promptPreset.addEventListener("change", () => {
        const preset = promptPreset.value;
        if (PROMPT_PRESETS[preset]) {
            systemPrompt.value = PROMPT_PRESETS[preset];
        }
    });

    systemPrompt.addEventListener("input", () => {
        const text = systemPrompt.value.trim();
        const match = Object.keys(PROMPT_PRESETS).find(key => PROMPT_PRESETS[key].trim() === text);
        promptPreset.value = match || "custom";
    });

    // --- Caption images ---
    captionBtn.addEventListener("click", async () => {
        if (files.length === 0) return;

        const progressContainer = document.getElementById("progressContainer");
        const progressFill = document.getElementById("progressFill");
        const progressCount = document.getElementById("progressCount");
        const progressStatus = document.getElementById("progressStatus");
        let completed = 0;
        let savedCount = 0;

        captionBtn.disabled = true;
        captionBtn.innerHTML = '<span class="spinner"></span>Captioning...';

        progressContainer.style.display = "block";
        progressCount.textContent = `0 / ${files.length}`;
        progressStatus.textContent = "Captioning...";
        progressFill.style.width = "0%";

        for (let i = 0; i < files.length; i++) {
            const item = files[i];
            const captionText = item.galleryElement.querySelector(".caption-text");
            
            captionText.textContent = "⏳ Captioning...";
            captionText.classList.add("loading");
            captionText.classList.remove("error");

            try {
                const formData = new FormData();
                formData.append("image", item.file);
                
                // LM Studio image resolution
                const maxRes = document.getElementById("maxRes").value;
                formData.append("max_dimension", maxRes);

                // Saved image resolution
                const saveRes = document.getElementById("saveRes").value;
                formData.append("save_dimension", saveRes);

                // Trigger word, system prompt, max tokens
                const triggerWord = document.getElementById("triggerWord").value.trim();
                if (triggerWord) formData.append("trigger_word", triggerWord);
                formData.append("system_prompt", document.getElementById("systemPrompt").value.trim());
                formData.append("max_tokens", document.getElementById("maxTokens").value);

                console.log(`[Caption] Sending image ${i + 1}/${files.length}: ${item.file.name} (lm studio: ${maxRes}, saved: ${saveRes})`);
                
                const response = await fetch("/api/caption", {
                    method: "POST",
                    body: formData
                });

                console.log(`[Caption] Response status: ${response.status}`);
                
                const data = await response.json();
                console.log("[Caption] Response data:", data);

                if (!response.ok) {
                    throw new Error(data.error || `HTTP ${response.status}`);
                }

                if (data.saved) savedCount++;
                updateCaption(item.galleryElement, data.caption);
            } catch (err) {
                console.error("[Caption] Error:", err);
                updateCaption(item.galleryElement, null, err.message);
            }

            completed++;
            progressCount.textContent = `${completed} / ${files.length}`;
            progressFill.style.width = `${Math.round((completed / files.length) * 100)}%`;
        }

        progressStatus.textContent = `Done — ${savedCount} of ${files.length} saved to folder`;
        captionBtn.disabled = false;
        captionBtn.textContent = "Caption Images";
    });

    // --- Update caption in gallery item ---
    function updateCaption(galleryElement, caption, error) {
        const captionText = galleryElement.querySelector(".caption-text");
        
        if (error) {
            captionText.classList.add("error");
            captionText.classList.remove("loading");
            captionText.textContent = error;
        } else if (caption && caption.trim()) {
            captionText.classList.remove("loading");
            captionText.classList.remove("error");
            captionText.textContent = caption;
        } else {
            captionText.classList.remove("loading");
            captionText.textContent = "No caption returned";
        }
    }
    
    // --- File Conversion ---
    const convertDropZone = document.getElementById("convertDropZone");
    const convertFileInput = document.getElementById("convertFileInput");
    const conversionSettings = document.getElementById("conversionSettings");
    const targetFormatSelect = document.getElementById("targetFormat");
    const convertQuality = document.getElementById("convertQuality");
    const qualityValue = document.getElementById("qualityValue");
    const gpuToggleContainer = document.getElementById("gpuToggleContainer");
    const modeGpu = document.getElementById("modeGpu");
    const modeCpu = document.getElementById("modeCpu");
    const gpuStatus = document.getElementById("gpuStatus");
    const convertActions = document.getElementById("convertActions");
    const convertBtn = document.getElementById("convertBtn");
    const conversionResult = document.getElementById("conversionResult");
    const resultFilename = document.getElementById("resultFilename");
    const resultDetails = document.getElementById("resultDetails");
    const downloadLink = document.getElementById("downloadLink");
    const convertAnotherBtn = document.getElementById("convertAnotherBtn");
    const conversionError = document.getElementById("conversionError");
    const errorMessage = document.getElementById("errorMessage");
    const retryBtn = document.getElementById("retryBtn");
    
    let convertFile = null;
    let gpuAvailable = false;
    let gpuEncoders = {};
    
    const IMAGE_FORMATS = ["jpg", "jpeg", "png", "webp", "bmp", "tiff"];
    const VIDEO_FORMATS = ["mp4", "mkv", "webm", "avi", "mov"];
    
    // Fetch supported formats and GPU availability on load
    async function initConversion() {
        try {
            const response = await fetch("/api/convert/formats");
            const data = await response.json();
            if (response.ok) {
                gpuAvailable = data.gpu_encoders && Object.values(data.gpu_encoders).some(v => v);
                gpuEncoders = data.gpu_encoders || {};
                updateGPUStatus();
            }
        } catch (err) {
            console.error("[Convert] Failed to fetch formats:", err);
        }
    }
    
    function updateGPUStatus() {
        if (gpuAvailable) {
            gpuStatus.textContent = "✓ GPU encoders available";
            gpuStatus.className = "gpu-status available";
            modeGpu.disabled = false;
        } else {
            gpuStatus.textContent = "✗ GPU encoding not available (CPU only)";
            gpuStatus.className = "gpu-status unavailable";
            modeGpu.disabled = true;
            modeCpu.checked = true;
        }
    }
    
    function detectFileType(file) {
        const ext = file.name.split(".").pop().toLowerCase();
        if (VIDEO_FORMATS.includes(ext)) return "video";
        if (IMAGE_FORMATS.includes(ext) || ext === "gif") return "image";
        if (file.type.startsWith("video/")) return "video";
        if (file.type.startsWith("image/")) return "image";
        return "unknown";
    }
    
    function populateFormatOptions(fileType) {
        targetFormatSelect.innerHTML = "";
        const formats = fileType === "video" ? VIDEO_FORMATS : IMAGE_FORMATS;
        formats.forEach(fmt => {
            const opt = document.createElement("option");
            opt.value = fmt;
            opt.textContent = fmt.toUpperCase();
            targetFormatSelect.appendChild(opt);
        });
        if (fileType === "video") {
            targetFormatSelect.value = "mp4";
        } else {
            targetFormatSelect.value = "png";
        }
    }
    
    function showConversionUI(fileType) {
        conversionSettings.style.display = "block";
        convertActions.style.display = "flex";
        gpuToggleContainer.style.display = fileType === "video" ? "flex" : "none";
        populateFormatOptions(fileType);
    }
    
    function hideConversionUI() {
        conversionSettings.style.display = "none";
        convertActions.style.display = "none";
        conversionResult.style.display = "none";
        conversionError.style.display = "none";
        convertDropZone.style.display = "block";
    }
    
    function resetConversionUI() {
        convertFile = null;
        convertFileInput.value = "";
        hideConversionUI();
        convertBtn.disabled = false;
        convertBtn.textContent = "Convert";
        convertBtn.innerHTML = "Convert";
    }
    
    // Quality slider display
    convertQuality.addEventListener("input", () => {
        qualityValue.textContent = convertQuality.value;
    });
    
    initConversion();
    
    // Drag & drop for conversion
    convertDropZone.addEventListener("click", () => convertFileInput.click());
    
    convertDropZone.addEventListener("dragover", (e) => {
        e.preventDefault();
        convertDropZone.classList.add("dragover");
    });
    
    convertDropZone.addEventListener("dragleave", () => {
        convertDropZone.classList.remove("dragover");
    });
    
    convertDropZone.addEventListener("drop", (e) => {
        e.preventDefault();
        convertDropZone.classList.remove("dragover");
        handleConvertFile(e.dataTransfer.files[0]);
    });
    
    convertFileInput.addEventListener("change", () => {
        handleConvertFile(convertFileInput.files[0]);
    });
    
    function handleConvertFile(file) {
        if (!file) return;
        
        const fileType = detectFileType(file);
        if (fileType === "unknown") {
            showError("Unsupported file type. Please select an image or video.");
            return;
        }
        
        convertFile = file;
        convertDropZone.style.display = "none";
        showConversionUI(fileType);
    }
    
    // Convert button
    convertBtn.addEventListener("click", async () => {
        if (!convertFile) return;
        
        const targetFormat = targetFormatSelect.value;
        const quality = parseInt(convertQuality.value, 10);
        const useGpu = modeGpu.checked;
        
        convertBtn.disabled = true;
        convertBtn.innerHTML = '<span class="spinner"></span>Converting...';
        conversionError.style.display = "none";
        
        try {
            const formData = new FormData();
            formData.append("file", convertFile);
            formData.append("target_format", targetFormat);
            formData.append("quality", quality.toString());
            formData.append("use_gpu", useGpu.toString());
            
            console.log(`[Convert] Sending ${convertFile.name} -> ${targetFormat} (quality: ${quality}, GPU: ${useGpu})`);
            
            const response = await fetch("/api/convert", {
                method: "POST",
                body: formData
            });
            
            const data = await response.json();
            console.log("[Convert] Response:", data);
            
            if (!response.ok) {
                throw new Error(data.error || `HTTP ${response.status}`);
            }
            
            showResult(data.filename, data.download_url, targetFormat, useGpu);
        } catch (err) {
            console.error("[Convert] Error:", err);
            showError(err.message);
        } finally {
            convertBtn.disabled = false;
            convertBtn.textContent = "Convert";
            convertBtn.innerHTML = "Convert";
        }
    });
    
    function showResult(filename, downloadUrl, targetFormat, usedGpu) {
        conversionResult.style.display = "flex";
        resultFilename.textContent = filename;
        resultDetails.textContent = `Converted to ${targetFormat.toUpperCase()} ${usedGpu ? "(GPU)" : "(CPU)"}`;
        downloadLink.href = downloadUrl;
        downloadLink.download = filename;
    }
    
    function showError(message) {
        conversionError.style.display = "block";
        errorMessage.textContent = message;
        conversionResult.style.display = "none";
    }
    
    // Convert another
    convertAnotherBtn.addEventListener("click", resetConversionUI);
    retryBtn.addEventListener("click", resetConversionUI);
});