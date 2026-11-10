# Spam vs. Manga Binary Image Classifier (`spam-service`)

An EfficientNet-B4 based binary classifier that detects **spam images** (translator site pages, ad-heavy pages, watermarked images) vs. **clean manga panels**. Containerized with full NVIDIA CUDA GPU acceleration and structured as a standard Python package (`src/` layout).

---

## 1. Quick Commands Summary

### Docker (Recommended — GPU Accelerated)
```powershell
# Build image
docker build -t spam-service .

# Training:
docker run --rm -it --gpus all --shm-size=4g `
  -v "F:\AI\Training\manga_spam:/dataset/spam:ro" `
  -v "F:\AI\Training\manga_images:/dataset/not_spam:ro" `
  -v "F:\AI\Training\output:/output" `
  spam-service train --epochs 30 --batch_size 32

# Scan:
docker run --rm -it --gpus all --shm-size=4g `
  -v "G:\Books\Source\manga\workspace\test:/scan" `
  -v "F:\AI\Training\output:/models:ro" `
  spam-service scan --model /models/best_model.pt --rename_spam --threshold 0.83
```

### Local Development / CLI
```bash
# 1. Install PyTorch with CUDA 12.4
pip install torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cu124

# 2. Install package in editable mode with dev dependencies
pip install -e ".[dev]"

# 3. Run training:
spam-train --data_dir ./dataset --epochs 30
# or:
python -m spam_service.train --data_dir ./dataset --epochs 30

# 4. Refine / fine-tune existing checkpoint on new local images:
spam-refine --base_model ./output/best_model.pt --data_dir ./new_images --epochs 10 --lr 1e-5
# or:
python -m spam_service.refine --base_model ./output/best_model.pt --data_dir ./new_images

# 5. Scan a folder:
spam-scan --folder ./my_manga_folder --move_spam
# or:
python -m spam_service.scan --folder ./my_manga_folder --rename_spam --threshold 0.83

# 6. Run tests:
pytest
```

---

## 2. Using the CLI Helper Scripts (Recommended)

Helper scripts are provided to automatically map host folders as Docker volume mounts and pass through your NVIDIA GPU.

### Training (`train`)
Point directly to your 2 separate host dataset folders (spam and not spam) and your desired output directory. **No files are copied into the container!**

```powershell
# Windows (PowerShell)
.\spam-service.ps1 train `
  -SpamDir "F:\AI\Training\manga_spam" `
  -NotSpamDir "F:\AI\Training\manga_images" `
  -OutputDir "F:\AI\Training\output" `
  -Epochs 30 `
  -BatchSize 32
```

```bash
# Linux / WSL (Bash)
./spam-service.sh train \
  --spam-dir "/path/to/manga_spam" \
  --not-spam-dir "/path/to/manga_images" \
  --output-dir "/path/to/output" \
  --epochs 30 \
  --batch_size 32
```

> **Note:** The trained `best_model.pt` and `training_log.csv` are written directly to your host's `-OutputDir`.

---

### Model Refinement / Fine-Tuning (`refine`)
Fine-tune an existing model checkpoint on newly supplied or misclassified images without retraining from scratch:

```powershell
# Windows (PowerShell) - Incremental refinement on new images
.\spam-service.ps1 refine `
  -BaseModel "F:\AI\Training\output\best_model.pt" `
  -DataDir "F:\AI\Training\new_dataset" `
  -OutputDir "F:\AI\Training\output" `
  -Epochs 10 `
  -LR 1e-5
```

```bash
# Linux / WSL (Bash)
./spam-service.sh refine \
  --base-model "/path/to/output/best_model.pt" \
  --data-dir "/path/to/new_dataset" \
  --output-dir "/path/to/output" \
  --epochs 10 \
  --lr 1e-5
```

> **Versioning:** Automatically outputs `<base_stem>_refined_v<N>.pt` (e.g. `best_model_refined_v1.pt`) and records epoch progression in `refinement_log.csv`, preserving your original base checkpoint untouched.

---

### Scanning a Folder (`scan`)
Point to any folder of images on your computer to scan with the trained model:

```powershell
# Windows (PowerShell) - Flag and move detected spam to 'spam_detected/' subfolder
.\spam-service.ps1 scan `
  -Folder "F:\AI\MangaChapters\Chapter01" `
  -Model "F:\AI\Training\output\best_model.pt" `
  -MoveSpam `
  -Threshold 0.83
```

```powershell
# Windows (PowerShell) - Rename detected spam in-place (e.g. page01.jpg -> page01.spam.jpg)
.\spam-service.ps1 scan `
  -Folder "F:\AI\MangaChapters\Chapter01" `
  -Model "F:\AI\Training\output\best_model.pt" `
  -RenameSpam `
  -Threshold 0.83
```

```bash
# Linux / WSL (Bash)
./spam-service.sh scan \
  --folder "/path/to/chapter_images" \
  --model "/path/to/output/best_model.pt" \
  --move-spam \
  --threshold 0.83
```

---

## 3. Direct Docker Commands (Manual)

### Training
Mount your spam folder to `/dataset/spam:ro`, clean images to `/dataset/not_spam:ro`, and output folder to `/output`:

```powershell
docker run --rm -it --gpus all --shm-size=4g `
  -v "F:\AI\Training\manga_spam:/dataset/spam:ro" `
  -v "F:\AI\Training\manga_images:/dataset/not_spam:ro" `
  -v "F:\AI\Training\output:/output" `
  spam-service train --epochs 30 --batch_size 32
```

### Scan (Inference)
Mount your images folder to `/scan` and the trained model folder to `/models:ro`:

```powershell
docker run --rm -it --gpus all --shm-size=4g `
  -v "G:\Books\Source\manga\workspace\test:/scan" `
  -v "F:\AI\Training\output:/models:ro" `
  spam-service scan --model /models/best_model.pt --rename_spam --threshold 0.83
```

---

## 4. Standard Project Structure

This project follows modern Python packaging standards (PEP 517 / PEP 518 / PEP 621) with a dedicated `src/` layout:

```
services/spam-service/
├── .dockerignore
├── .gitignore
├── Dockerfile                  # CUDA runtime container build
├── entrypoint.sh               # Container CLI dispatcher
├── manifest.json               # andemar-utils UI manifest for training
├── manifest.scan.json          # andemar-utils UI manifest for scanning
├── pyproject.toml              # Build backend, package metadata & dependencies
├── README.md                   # Documentation
├── requirements.txt            # Runtime dependencies
├── requirements-dev.txt        # Development and testing dependencies
├── spam-service.ps1            # Host PowerShell helper
├── spam-service.sh             # Host Bash helper
├── src/
│   └── spam_service/           # Core Python package
│       ├── __init__.py         # Package exports & version
│       ├── __main__.py         # python -m spam_service entry point
│       ├── cli.py              # CLI router (train / scan)
│       ├── model.py            # EfficientNet-B4 architecture & helpers
│       ├── dataset.py          # Dataset class & transforms
│       ├── utils.py            # Metrics, checkpointing & CSV logger
│       ├── train.py            # Training pipeline & CLI
│       └── scan.py             # Inference pipeline & CLI
├── tests/
│   ├── __init__.py
│   ├── conftest.py             # Shared fixtures and CPU testing hooks
│   ├── test_cli.py             # CLI parser tests
│   ├── test_dataset.py         # Dataset and augmentation tests
│   ├── test_model.py           # Model structure and freezing tests
│   └── test_utils.py           # Metrics and checkpoint unit tests
└── output/
    ├── best_model.pt           # Checkpoint saved by train pipeline
    └── training_log.csv        # Metrics log
```

---

## 5. Prerequisites & Environment

| Requirement | Version |
|---|---|
| Python | 3.11+ (Python 3.13 recommended) |
| CUDA | 12.4 (NVIDIA drivers 550+) |
| GPU | NVIDIA GPU with ≥8 GB VRAM (tested on RTX 4070 Ti) |

> **CPU Fallback / Testing:** Production training and inference default to CUDA GPU for speed. For CI/CD or debugging without an NVIDIA GPU, pass `--force_cpu` or set environment variable `SPAM_SERVICE_ALLOW_CPU=1`.

---

## 6. How Class Imbalance Is Handled

With ~400 spam and ~2000 manga images (~5:1 ratio), two strategies are combined:
1. **`WeightedRandomSampler`**: Oversamples the minority class (spam) so that each training batch sees an evenly balanced distribution.
2. **`BCEWithLogitsLoss(pos_weight=...)`**: Penalizes the model more for false negatives (missing spam) than for false positives.

---

## 7. Two-Phase Fine-Tuning

| Phase | Epochs | Trainable Layers | Learning Rate |
|---|---|---|---|
| Phase 1 | 1–10 | Classifier head only | `1e-4` (CLI `--lr`) |
| Phase 2 | 11–30 | Last 2 EfficientNet blocks + head | `1e-5` (fixed) |

Prevents catastrophic forgetting of ImageNet features early in training.
