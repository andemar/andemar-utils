"""
dataset.py
----------
Dataset class and image transforms for the spam vs. manga classifier.

Expected folder structure:
    <data_dir>/
        spam/       <- spam images (label = 1)
        not_spam/   <- manga/clean images (label = 0)

Supported image formats: jpg, jpeg, png, webp, bmp, gif (PIL-readable).
"""

from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import torch
from torch.utils.data import Dataset
from torchvision import transforms
from PIL import Image

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
IMAGENET_MEAN: List[float] = [0.485, 0.456, 0.406]
IMAGENET_STD: List[float] = [0.229, 0.224, 0.225]

# Augmentation parameters
ROTATION_DEGREES: float = 15.0
COLOR_JITTER_BRIGHTNESS: float = 0.3
COLOR_JITTER_CONTRAST: float = 0.3
COLOR_JITTER_SATURATION: float = 0.3
COLOR_JITTER_HUE: float = 0.05
RANDOM_ERASE_PROB: float = 0.3   # Simulates watermarks / ad overlays

# Class name → integer label mapping
CLASS_TO_IDX: Dict[str, int] = {
    "not_spam": 0,
    "spam": 1,
}

# Subfolder aliases accepted for class discovery
CLASS_ALIASES: Dict[str, Tuple[str, ...]] = {
    "not_spam": ("not_spam", "ham", "clean"),
    "spam": ("spam",),
}

# Supported image extensions (lowercase)
SUPPORTED_EXTENSIONS: Tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------

class SpamDataset(Dataset):
    """
    PyTorch Dataset that loads spam and not_spam images from a directory.

    Args:
        data_dir      : Root folder containing 'spam/' and 'not_spam/' (or 'ham'/'clean') subfolders.
        transform     : Optional torchvision transform pipeline applied to each image.
        indices       : Optional list of integer indices to use (for train/val splits).
        spam_dir      : Optional explicit directory for spam images (overrides data_dir/spam).
        not_spam_dir  : Optional explicit directory for not_spam/ham images (overrides data_dir/not_spam).
        verify_images : If True, inspects image integrity during discovery, skipping corrupt files.
    """

    def __init__(
        self,
        data_dir: Optional[str | Path] = None,
        transform: Optional[Callable] = None,
        indices: Optional[List[int]] = None,
        spam_dir: Optional[str | Path] = None,
        not_spam_dir: Optional[str | Path] = None,
        verify_images: bool = False,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir else None
        self.spam_dir = Path(spam_dir) if spam_dir else None
        self.not_spam_dir = Path(not_spam_dir) if not_spam_dir else None
        self.transform = transform
        self.verify_images = verify_images

        self.samples: List[Tuple[Path, int]] = []  # (image_path, label)
        self._load_samples()

        # Apply subset indices if provided (used for train/val splitting)
        if indices is not None:
            self.samples = [self.samples[i] for i in indices]

    def _resolve_class_dir(self, class_name: str) -> Path:
        """Resolve directory path for a class using explicit paths or aliases."""
        if class_name == "spam" and self.spam_dir is not None:
            if not self.spam_dir.is_dir():
                raise FileNotFoundError(f"Specified spam directory not found: {self.spam_dir}")
            return self.spam_dir

        if class_name == "not_spam" and self.not_spam_dir is not None:
            if not self.not_spam_dir.is_dir():
                raise FileNotFoundError(f"Specified not_spam directory not found: {self.not_spam_dir}")
            return self.not_spam_dir

        if self.data_dir is None:
            raise ValueError(
                f"Cannot resolve class '{class_name}': neither data_dir nor specific directory provided."
            )

        aliases = CLASS_ALIASES.get(class_name, (class_name,))
        for alias in aliases:
            candidate = self.data_dir / alias
            if candidate.is_dir():
                return candidate

        raise FileNotFoundError(
            f"Expected class folder not found in '{self.data_dir}'. Looked for: {', '.join(aliases)}"
        )

    def _load_samples(self) -> None:
        """Walk each class subfolder and collect (path, label) pairs."""
        for class_name, label in CLASS_TO_IDX.items():
            class_dir = self._resolve_class_dir(class_name)
            for file_path in sorted(class_dir.iterdir()):
                if file_path.is_file() and file_path.suffix.lower() in SUPPORTED_EXTENSIONS:
                    if self.verify_images:
                        try:
                            with Image.open(file_path) as img:
                                img.verify()
                        except Exception as exc:
                            print(f"  [Dataset Warning] Skipping corrupt image {file_path}: {exc}")
                            continue
                    self.samples.append((file_path, label))

        if len(self.samples) == 0:
            target_desc = self.data_dir if self.data_dir else f"{self.spam_dir} / {self.not_spam_dir}"
            raise RuntimeError(
                f"No valid images found in {target_desc}. "
                "Check that 'spam/' and 'not_spam/' (or 'ham'/'clean') folders contain images."
            )

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        img_path, label = self.samples[idx]

        # Load image and convert to RGB (handles grayscale, RGBA, palette modes)
        try:
            image = Image.open(img_path).convert("RGB")
        except Exception as exc:
            raise RuntimeError(f"Failed to open image: {img_path}") from exc

        if self.transform is not None:
            image = self.transform(image)

        # Label as float32 tensor — required by BCEWithLogitsLoss
        return image, torch.tensor(label, dtype=torch.float32)

    def get_labels(self) -> List[int]:
        """Return all integer labels in dataset order (used for stratified split)."""
        return [label for _, label in self.samples]


# ---------------------------------------------------------------------------
# Transforms
# ---------------------------------------------------------------------------

def get_train_transforms(img_size: int = 380) -> transforms.Compose:
    """
    Augmentation pipeline for training images.

    Augmentations applied:
      - Resize to (img_size, img_size)
      - Random horizontal flip (p=0.5)
      - Random rotation ±ROTATION_DEGREES
      - Color jitter (brightness, contrast, saturation, hue)
      - Convert to tensor and normalize with ImageNet stats
      - Random erasing (simulates watermarks / ad overlays)

    Note: RandomErasing is applied AFTER ToTensor because it operates on tensors.

    Args:
        img_size: Target square image size (default 380 for EfficientNet-B4).

    Returns:
        A torchvision Compose transform pipeline.
    """
    return transforms.Compose([
        transforms.Resize((img_size, img_size)),
        transforms.RandomHorizontalFlip(p=0.5),
        transforms.RandomRotation(degrees=ROTATION_DEGREES),
        transforms.ColorJitter(
            brightness=COLOR_JITTER_BRIGHTNESS,
            contrast=COLOR_JITTER_CONTRAST,
            saturation=COLOR_JITTER_SATURATION,
            hue=COLOR_JITTER_HUE,
        ),
        transforms.ToTensor(),
        transforms.Normalize(mean=IMAGENET_MEAN, std=IMAGENET_STD),
        transforms.RandomErasing(
            p=RANDOM_ERASE_PROB,
            scale=(0.02, 0.2),
            ratio=(0.3, 3.3),
            value=0,
        ),
    ])


def get_val_transforms(img_size: int = 380) -> transforms.Compose:
    """
    Minimal transform pipeline for validation / inference.

    Only resizes and normalizes — no augmentation to get clean metrics.

    Args:
        img_size: Target square image size (default 380 for EfficientNet-B4).

    Returns:
        A torchvision Compose transform pipeline.
    """
    return transforms.Compose([
        transforms.Resize((img_size, img_size)),
        transforms.ToTensor(),
        transforms.Normalize(mean=IMAGENET_MEAN, std=IMAGENET_STD),
    ])


# ---------------------------------------------------------------------------
# Class weight helper (for WeightedRandomSampler)
# ---------------------------------------------------------------------------

def get_sample_weights(labels: List[int]) -> List[float]:
    """
    Compute per-sample weights for WeightedRandomSampler.

    Samples from the minority class (spam) receive a higher weight so that
    each training batch sees a roughly balanced class distribution.

    Args:
        labels: List of integer labels (0 or 1) for every sample in the dataset.

    Returns:
        A list of float weights, one per sample.
    """
    class_counts: Dict[int, int] = {}
    for lbl in labels:
        class_counts[lbl] = class_counts.get(lbl, 0) + 1

    # Weight for each class is inversely proportional to its frequency
    class_weights: Dict[int, float] = {
        cls: 1.0 / count for cls, count in class_counts.items()
    }

    sample_weights = [class_weights[lbl] for lbl in labels]
    return sample_weights

