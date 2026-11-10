"""
utils.py
--------
Helper functions for the spam vs. manga classifier:
  - Metric computation (accuracy, precision, recall, F1)
  - pos_weight calculation for BCEWithLogitsLoss
  - Model checkpoint saving/loading
  - CSV training log helper
  - GPU memory reporting
"""

import csv
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

import torch
import torch.nn as nn

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_THRESHOLD: float = 0.5   # Sigmoid threshold for binary decision


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def compute_metrics(
    y_true: List[int],
    y_logits: List[float],
    threshold: float = DEFAULT_THRESHOLD,
) -> Dict[str, float]:
    """
    Compute binary classification metrics from raw logits.

    Args:
        y_true    : Ground-truth integer labels (0 or 1).
        y_logits  : Raw model output logits (before sigmoid).
        threshold : Decision boundary after applying sigmoid (default 0.5).

    Returns:
        Dictionary with keys: accuracy, precision, recall, f1.
    """
    probs = [_sigmoid(l) for l in y_logits]
    preds = [1 if p >= threshold else 0 for p in probs]

    tp = sum(1 for t, p in zip(y_true, preds) if t == 1 and p == 1)
    tn = sum(1 for t, p in zip(y_true, preds) if t == 0 and p == 0)
    fp = sum(1 for t, p in zip(y_true, preds) if t == 0 and p == 1)
    fn = sum(1 for t, p in zip(y_true, preds) if t == 1 and p == 0)

    total = len(y_true)
    accuracy = (tp + tn) / total if total > 0 else 0.0

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall    = tp / (tp + fn) if (tp + fn) > 0 else 0.0

    f1 = (
        2 * precision * recall / (precision + recall)
        if (precision + recall) > 0
        else 0.0
    )

    return {
        "accuracy":  round(accuracy, 4),
        "precision": round(precision, 4),
        "recall":    round(recall, 4),
        "f1":        round(f1, 4),
    }


def _sigmoid(x: float) -> float:
    """Numerically stable sigmoid for a single float value."""
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    else:
        exp_x = math.exp(x)
        return exp_x / (1.0 + exp_x)


# ---------------------------------------------------------------------------
# pos_weight for BCEWithLogitsLoss
# ---------------------------------------------------------------------------

def get_pos_weight(labels: List[int], device: torch.device) -> torch.Tensor:
    """
    Compute the pos_weight scalar for BCEWithLogitsLoss.

    pos_weight = num_negatives / num_positives
    """
    num_pos = sum(1 for l in labels if l == 1)   # spam count
    num_neg = sum(1 for l in labels if l == 0)   # not_spam count

    if num_pos == 0:
        raise ValueError("No positive (spam) samples found in the dataset.")
    if num_neg == 0:
        raise ValueError("No negative (not_spam) samples found in the dataset.")

    pos_weight_value = num_neg / num_pos
    return torch.tensor([pos_weight_value], dtype=torch.float32, device=device)


# ---------------------------------------------------------------------------
# Checkpoint helpers
# ---------------------------------------------------------------------------

def save_checkpoint(
    model: nn.Module,
    output_dir: str | Path,
    epoch: int,
    val_f1: float,
    filename: str = "best_model.pt",
) -> Path:
    """Save the model state dict along with training metadata."""
    os.makedirs(output_dir, exist_ok=True)
    save_path = Path(output_dir) / filename
    torch.save(
        {
            "model_state_dict": model.state_dict(),
            "epoch": epoch,
            "val_f1": val_f1,
        },
        save_path,
    )
    print(f"  [Checkpoint] Saved model → {save_path}  (epoch {epoch}, val F1={val_f1:.4f})")
    return save_path


def load_checkpoint(
    model: nn.Module,
    checkpoint_path: str | Path,
    device: torch.device,
    strict: bool = True,
) -> Dict[str, Any]:
    """
    Load model weights from a checkpoint file (.pt or .safetensors).

    Handles multiple checkpoint formats:
      - Standard dictionary with "model_state_dict"
      - Alternate dictionary keys ("state_dict", "model")
      - Bare state dictionary mapping parameter names to tensors
      - DataParallel / DDP state dicts with "module." prefixes
      - Safetensors weights if available

    Gracefully attempts strict loading first; if a key mismatch occurs and strict=False,
    it falls back to non-strict loading while logging missing and unexpected keys.

    Args:
        model:           The PyTorch model to load weights into.
        checkpoint_path: Path to .pt or .safetensors file.
        device:          Torch device for mapping tensors.
        strict:          Whether to strictly enforce key matching (default: True).

    Returns:
        Dictionary of checkpoint metadata (keys other than state_dict).
    """
    path = Path(checkpoint_path)
    if not path.is_file():
        raise FileNotFoundError(f"Checkpoint file not found: {path}")

    # Safetensors support if file extension is .safetensors
    if path.suffix.lower() == ".safetensors":
        try:
            from safetensors.torch import load_file as safetensors_load
            state_dict = safetensors_load(str(path), device=str(device))
            checkpoint = {"model_state_dict": state_dict}
        except ImportError:
            raise ImportError(
                "Loading .safetensors checkpoints requires the 'safetensors' package. "
                "Install it with `pip install safetensors`."
            )
    else:
        checkpoint = torch.load(path, map_location=device, weights_only=False)

    # Extract state_dict from various checkpoint layouts
    if isinstance(checkpoint, dict):
        if "model_state_dict" in checkpoint:
            raw_state_dict = checkpoint["model_state_dict"]
        elif "state_dict" in checkpoint:
            raw_state_dict = checkpoint["state_dict"]
        elif "model" in checkpoint and isinstance(checkpoint["model"], dict):
            raw_state_dict = checkpoint["model"]
        else:
            # Check if dict values are tensors (bare state_dict)
            if any(isinstance(v, torch.Tensor) for v in checkpoint.values()):
                raw_state_dict = checkpoint
            else:
                raise ValueError(f"Could not find model weights in checkpoint {path}")
    else:
        raise ValueError(f"Unexpected checkpoint format loaded from {path}")

    # Strip 'module.' prefix if present (from DataParallel / DDP training)
    state_dict = {
        (k[7:] if k.startswith("module.") else k): v
        for k, v in raw_state_dict.items()
    }

    # Attempt loading
    try:
        model.load_state_dict(state_dict, strict=strict)
    except RuntimeError as err:
        if strict:
            print(f"  [Checkpoint Warning] Strict loading failed ({err}). Retrying with strict=False...")
            missing_keys, unexpected_keys = model.load_state_dict(state_dict, strict=False)
            if missing_keys:
                print(f"  [Checkpoint] Missing keys ({len(missing_keys)}): {missing_keys[:3]}...")
            if unexpected_keys:
                print(f"  [Checkpoint] Unexpected keys ({len(unexpected_keys)}): {unexpected_keys[:3]}...")
        else:
            raise

    # Return metadata dictionary
    if isinstance(checkpoint, dict):
        return {
            k: v for k, v in checkpoint.items()
            if k not in ("model_state_dict", "state_dict") and not isinstance(v, torch.Tensor)
        }
    return {}


def get_next_version(
    output_dir: str | Path,
    base_name: str,
    version_tag: Optional[str] = None,
) -> Tuple[str, Path]:
    """
    Determine the version tag and output file path for a refined checkpoint.

    If version_tag is specified, formats as:
      `<base_stem>_refined_<version_tag>.pt`
    If version_tag is not specified, finds existing versioned files in output_dir
    matching `<base_stem>_refined_v<N>.pt` and increments to N+1:
      `<base_stem>_refined_v1.pt`, `<base_stem>_refined_v2.pt`, etc.

    Args:
        output_dir:  Directory where refined checkpoints are stored.
        base_name:   Base model file name (e.g. 'best_model.pt') or path.
        version_tag: Optional user-specified version string.

    Returns:
        (resolved_version_tag, resolved_output_path)
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    base_stem = Path(base_name).stem
    if version_tag:
        tag = version_tag.strip()
        if not tag.startswith("v") and tag.isdigit():
            tag = f"v{tag}"
        filename = f"{base_stem}_refined_{tag}.pt"
        return tag, out_dir / filename

    # Inspect existing checkpoints in output_dir
    pattern = re.compile(rf"^{re.escape(base_stem)}_refined_v(\d+)\.pt$")
    existing_versions: List[int] = []

    for item in out_dir.iterdir():
        if item.is_file():
            match = pattern.match(item.name)
            if match:
                existing_versions.append(int(match.group(1)))

    next_v = max(existing_versions) + 1 if existing_versions else 1
    tag = f"v{next_v}"
    filename = f"{base_stem}_refined_{tag}.pt"
    return tag, out_dir / filename


def save_refined_checkpoint(
    model: nn.Module,
    output_dir: str | Path,
    base_model_path: str | Path,
    version_tag: str,
    epoch: int,
    epochs_trained: int,
    lr: float,
    val_metrics: Dict[str, float],
    arch: str = "efficientnet_b4",
    class_to_idx: Optional[Dict[str, int]] = None,
    filename: Optional[str] = None,
) -> Path:
    """
    Save the fine-tuned model checkpoint with comprehensive refinement lineage and metadata.

    Args:
        model:           The fine-tuned PyTorch model.
        output_dir:      Directory where checkpoint will be saved.
        base_model_path: Original base model checkpoint path.
        version_tag:     Version tag string (e.g. 'v1', 'v2', 'run_01').
        epoch:           Best epoch in current run.
        epochs_trained:  Total epochs trained in this refinement run.
        lr:              Fine-tuning learning rate.
        val_metrics:     Validation metrics dictionary (accuracy, precision, recall, f1).
        arch:            Architecture name.
        class_to_idx:    Class name to integer index mapping.
        filename:        Optional explicit filename. If None, derived from version_tag.

    Returns:
        Path to saved checkpoint file.
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if filename is None:
        base_stem = Path(base_model_path).stem
        filename = f"{base_stem}_refined_{version_tag}.pt"

    save_path = out_dir / filename

    checkpoint_payload = {
        "model_state_dict": model.state_dict(),
        "arch": arch,
        "base_model": str(base_model_path),
        "version": version_tag,
        "epoch": epoch,
        "epochs_trained": epochs_trained,
        "lr": lr,
        "final_metrics": val_metrics,
        "class_to_idx": class_to_idx or {"not_spam": 0, "spam": 1},
        "val_f1": val_metrics.get("f1", 0.0),
        "refined_at": datetime.now(timezone.utc).isoformat(),
    }

    torch.save(checkpoint_payload, save_path)
    print(f"  [Checkpoint] Saved refined model → {save_path}  (epoch {epoch}, val F1={val_metrics.get('f1', 0.0):.4f})")
    return save_path


# ---------------------------------------------------------------------------
# CSV training logger
# ---------------------------------------------------------------------------

def log_epoch(csv_path: str | Path, row: Dict[str, Any]) -> None:
    """Append one row of training metrics to a CSV log file."""
    csv_path = Path(csv_path)
    os.makedirs(csv_path.parent, exist_ok=True)

    file_exists = csv_path.is_file()
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


# ---------------------------------------------------------------------------
# GPU memory reporting
# ---------------------------------------------------------------------------

def print_gpu_memory(label: str = "") -> None:
    """Print current GPU memory usage in MB."""
    if not torch.cuda.is_available():
        return
    allocated_mb = torch.cuda.memory_allocated() / 1024 ** 2
    reserved_mb  = torch.cuda.memory_reserved()  / 1024 ** 2
    prefix = f"[{label}] " if label else ""
    print(f"  {prefix}GPU memory — allocated: {allocated_mb:.1f} MB | reserved: {reserved_mb:.1f} MB")


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

def format_metrics_str(phase: str, loss: float, metrics: Dict[str, float]) -> str:
    """Format a one-line summary string for printing during training."""
    return (
        f"  {phase:5s} | Loss: {loss:.4f} | "
        f"Acc: {metrics['accuracy']:.4f} | "
        f"P: {metrics['precision']:.4f} | "
        f"R: {metrics['recall']:.4f} | "
        f"F1: {metrics['f1']:.4f}"
    )

