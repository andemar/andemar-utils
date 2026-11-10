"""
model.py
--------
Defines the EfficientNet-B4 binary classifier for spam vs. manga detection.

Architecture:
  - EfficientNet-B4 backbone pretrained on ImageNet (torchvision)
  - Custom binary classifier head: Linear(in_features, 1)
  - Output: raw logit (use BCEWithLogitsLoss during training, sigmoid for inference)

Two-phase fine-tuning strategy:
  - Phase 1: freeze_base()  → only the new head is trained
  - Phase 2: unfreeze_last_blocks(n=2) → last N feature blocks + head are trained
"""

import os
import torch
import torch.nn as nn
from torchvision import models
from torchvision.models import (
    EfficientNet_B4_Weights,
    MobileNet_V3_Small_Weights,
    MobileNet_V3_Large_Weights,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
NUM_CLASSES: int = 1          # Binary output (logit); sigmoid applied at inference
DROPOUT_RATE: float = 0.4     # EfficientNet-B4 default dropout before classifier
SUPPORTED_ARCHITECTURES = ("efficientnet_b4", "mobilenet_v3_small", "mobilenet_v3_large")


def _require_gpu(force_cpu: bool = False) -> None:
    """
    Raise a RuntimeError immediately if no CUDA-capable GPU is available,
    unless force_cpu is True or SPAM_SERVICE_ALLOW_CPU is set.
    """
    if force_cpu or os.environ.get("SPAM_SERVICE_ALLOW_CPU") == "1":
        return

    if not torch.cuda.is_available():
        raise RuntimeError(
            "No CUDA GPU detected. This project requires an NVIDIA GPU with CUDA.\n"
            "Ensure your CUDA drivers and PyTorch CUDA build are correctly installed.\n"
            "Run `python -c \"import torch; print(torch.cuda.is_available())\"` to debug."
        )


def build_model(
    pretrained: bool = True,
    force_cpu: bool = False,
    arch: str = "efficientnet_b4",
    num_classes: int = NUM_CLASSES,
    dropout: float = DROPOUT_RATE,
) -> nn.Module:
    """
    Build and return a classification model with a binary classifier head.

    Supported architectures:
      - 'efficientnet_b4': ImageNet-pretrained EfficientNet-B4 (1792 -> num_classes)
      - 'mobilenet_v3_small': ImageNet-pretrained MobileNetV3-Small (1024 -> num_classes)
      - 'mobilenet_v3_large': ImageNet-pretrained MobileNetV3-Large (1280 -> num_classes)

    Args:
        pretrained:  Whether to load ImageNet pretrained weights (default: True).
        force_cpu:   If True, bypasses CUDA check allowing CPU execution/testing.
        arch:        Model architecture name (default: 'efficientnet_b4').
        num_classes: Number of output units (default: 1 for binary logit).
        dropout:     Dropout rate before final linear layer.

    Returns:
        model (nn.Module): Ready-to-train model.
    """
    _require_gpu(force_cpu=force_cpu)

    arch_lower = arch.lower().replace("-", "_")
    if arch_lower == "efficientnet_b4":
        weights = EfficientNet_B4_Weights.IMAGENET1K_V1 if pretrained else None
        model = models.efficientnet_b4(weights=weights)
        in_features: int = model.classifier[1].in_features  # 1792
        model.classifier = nn.Sequential(
            nn.Dropout(p=dropout, inplace=True),
            nn.Linear(in_features, num_classes),
        )
    elif arch_lower in ("mobilenet_v3_small", "mobilenetv3_small"):
        weights = MobileNet_V3_Small_Weights.IMAGENET1K_V1 if pretrained else None
        model = models.mobilenet_v3_small(weights=weights)
        in_features = model.classifier[3].in_features  # 1024
        model.classifier[2] = nn.Dropout(p=dropout, inplace=True)
        model.classifier[3] = nn.Linear(in_features, num_classes)
    elif arch_lower in ("mobilenet_v3_large", "mobilenetv3_large"):
        weights = MobileNet_V3_Large_Weights.IMAGENET1K_V1 if pretrained else None
        model = models.mobilenet_v3_large(weights=weights)
        in_features = model.classifier[3].in_features  # 1280
        model.classifier[2] = nn.Dropout(p=dropout, inplace=True)
        model.classifier[3] = nn.Linear(in_features, num_classes)
    else:
        raise ValueError(
            f"Unsupported architecture: '{arch}'. Supported options: {SUPPORTED_ARCHITECTURES}"
        )

    return model


def unfreeze_all(model: nn.Module) -> None:
    """
    Unfreeze all parameters across the entire network for full fine-tuning / refinement.

    Args:
        model: PyTorch model to unfreeze.
    """
    for param in model.parameters():
        param.requires_grad = True


def freeze_base(model: nn.Module) -> None:
    """
    Freeze all parameters EXCEPT the classifier head.

    Call this before Phase 1 training so only the new head learns.

    Args:
        model: The EfficientNet-B4 model returned by build_model().
    """
    for param in model.parameters():
        param.requires_grad = False

    for param in model.classifier.parameters():
        param.requires_grad = True


def unfreeze_last_blocks(model: nn.Module, n_blocks: int = 2) -> None:
    """
    Unfreeze the last `n_blocks` EfficientNet feature blocks and the classifier head.

    EfficientNet-B4 has 9 feature blocks (model.features[0] through model.features[8]).
    Unfreezing the last 2 means model.features[7] and model.features[8].

    Call this at the start of Phase 2 training.

    Args:
        model:    The EfficientNet-B4 model.
        n_blocks: Number of trailing feature blocks to unfreeze (default: 2).
    """
    for param in model.classifier.parameters():
        param.requires_grad = True

    feature_blocks = list(model.features.children())
    for block in feature_blocks[-n_blocks:]:
        for param in block.parameters():
            param.requires_grad = True


def count_trainable_params(model: nn.Module) -> int:
    """Return the number of parameters that will be updated during training."""
    return sum(p.numel() for p in model.parameters() if p.requires_grad)

