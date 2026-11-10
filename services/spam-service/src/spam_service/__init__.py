"""
Spam vs. Manga Binary Image Classifier.

An EfficientNet-B4 based binary classifier that detects spam/scanlation ads vs clean manga panels.
"""

__version__ = "0.1.0"

from spam_service.model import (
    build_model,
    count_trainable_params,
    freeze_base,
    unfreeze_all,
    unfreeze_last_blocks,
)
from spam_service.dataset import (
    SpamDataset,
    get_sample_weights,
    get_train_transforms,
    get_val_transforms,
)
from spam_service.utils import (
    compute_metrics,
    format_metrics_str,
    get_next_version,
    get_pos_weight,
    load_checkpoint,
    log_epoch,
    save_checkpoint,
    save_refined_checkpoint,
)
from spam_service.refine import refine

__all__ = [
    "__version__",
    "build_model",
    "freeze_base",
    "unfreeze_all",
    "unfreeze_last_blocks",
    "count_trainable_params",
    "SpamDataset",
    "get_train_transforms",
    "get_val_transforms",
    "get_sample_weights",
    "compute_metrics",
    "get_pos_weight",
    "save_checkpoint",
    "save_refined_checkpoint",
    "get_next_version",
    "load_checkpoint",
    "log_epoch",
    "format_metrics_str",
    "refine",
]

