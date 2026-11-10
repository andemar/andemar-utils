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
import json
import math
import os
from pathlib import Path
import re
import struct
from typing import Any, Dict, List, Optional, Tuple

import torch
import torch.nn as nn

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_THRESHOLD: float = 0.5   # Sigmoid threshold for binary decision

# Safetensors data type mappings for pure PyTorch fallback
SAFETENSORS_TO_TORCH_DTYPE: Dict[str, torch.dtype] = {
    "F32": torch.float32,
    "F64": torch.float64,
    "F16": torch.float16,
    "BF16": torch.bfloat16,
    "I64": torch.int64,
    "I32": torch.int32,
    "I16": torch.int16,
    "I8": torch.int8,
    "U8": torch.uint8,
    "BOOL": torch.bool,
}

TORCH_TO_SAFETENSORS_DTYPE: Dict[torch.dtype, str] = {
    torch.float32: "F32",
    torch.float64: "F64",
    torch.float16: "F16",
    torch.bfloat16: "BF16",
    torch.int64: "I64",
    torch.int32: "I32",
    torch.int16: "I16",
    torch.int8: "I8",
    torch.uint8: "U8",
    torch.bool: "BOOL",
}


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


def load_safetensors_pure_torch(
    file_path: str | Path,
    device: torch.device = torch.device("cpu"),
) -> Tuple[Dict[str, torch.Tensor], Dict[str, Any]]:
    """
    Pure PyTorch loader for .safetensors files without requiring external packages.

    Reads the 8-byte unsigned 64-bit integer header length, deserializes the JSON
    metadata header, and constructs tensors directly from the binary buffer using
    torch.frombuffer with proper dtype and shape mapping.
    """
    path = Path(file_path)
    with open(path, "rb") as f:
        header_len_bytes = f.read(8)
        if len(header_len_bytes) < 8:
            raise ValueError(f"File {path} is too small to be a valid safetensors file.")
        header_len = struct.unpack("<Q", header_len_bytes)[0]
        header_json_bytes = f.read(header_len)
        header = json.loads(header_json_bytes.decode("utf-8"))

        metadata = header.pop("__metadata__", {})
        base_offset = 8 + header_len

        state_dict: Dict[str, torch.Tensor] = {}
        for name, info in header.items():
            dtype_str = info["dtype"]
            if dtype_str not in SAFETENSORS_TO_TORCH_DTYPE:
                raise ValueError(f"Unsupported safetensors dtype '{dtype_str}' for tensor '{name}'")
            torch_dtype = SAFETENSORS_TO_TORCH_DTYPE[dtype_str]
            shape = info["shape"]
            start, end = info["data_offsets"]
            f.seek(base_offset + start)
            raw_bytes = f.read(end - start)
            tensor = torch.frombuffer(bytearray(raw_bytes), dtype=torch_dtype).reshape(shape)
            state_dict[name] = tensor.to(device)

    return state_dict, metadata


def save_safetensors_pure_torch(
    tensors: Dict[str, torch.Tensor],
    file_path: str | Path,
    metadata: Optional[Dict[str, str]] = None,
) -> Path:
    """
    Pure PyTorch writer for .safetensors files.
    """
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    try:
        from safetensors.torch import save_file as safetensors_save
        meta_clean = {k: str(v) for k, v in (metadata or {}).items()}
        safetensors_save(tensors, str(path), metadata=meta_clean)
        return path
    except ImportError:
        pass

    header: Dict[str, Any] = {}
    if metadata:
        header["__metadata__"] = {str(k): str(v) for k, v in metadata.items()}

    offset = 0
    buffer_parts: List[bytes] = []

    for name, tensor in tensors.items():
        t_cpu = tensor.detach().cpu().contiguous()
        dtype_str = TORCH_TO_SAFETENSORS_DTYPE.get(t_cpu.dtype, "F32")
        raw_bytes = bytes(t_cpu.untyped_storage()) if hasattr(t_cpu, "untyped_storage") else t_cpu.numpy().tobytes()
        length = len(raw_bytes)
        header[name] = {
            "dtype": dtype_str,
            "shape": list(t_cpu.shape),
            "data_offsets": [offset, offset + length],
        }
        buffer_parts.append(raw_bytes)
        offset += length

    header_json = json.dumps(header, separators=(",", ":")).encode("utf-8")
    header_len = len(header_json)

    with open(path, "wb") as f:
        f.write(struct.pack("<Q", header_len))
        f.write(header_json)
        for part in buffer_parts:
            f.write(part)

    return path


def inspect_checkpoint_metadata(checkpoint_path: str | Path) -> Dict[str, Any]:
    """
    Inspect a checkpoint file (.pt or .safetensors) and return its metadata dictionary
    without loading all model weights into memory.
    """
    path = Path(checkpoint_path)
    if not path.is_file():
        raise FileNotFoundError(f"Checkpoint not found: {path}")

    if path.suffix.lower() == ".safetensors":
        try:
            with open(path, "rb") as f:
                header_len_bytes = f.read(8)
                if len(header_len_bytes) == 8:
                    header_len = struct.unpack("<Q", header_len_bytes)[0]
                    header = json.loads(f.read(header_len).decode("utf-8"))
                    meta = header.get("__metadata__", {})
                    # If architecture is not explicitly specified, inspect tensor keys
                    if "arch" not in meta:
                        keys = [k for k in header.keys() if k != "__metadata__"]
                        if any("efficientnet" in k.lower() for k in keys) or any(
                            k == "classifier.1.weight" and header[k]["shape"][1] == 1792 for k in keys if "shape" in header[k]
                        ):
                            meta["arch"] = "efficientnet_b4"
                        elif any("mobilenet" in k.lower() or "conv_stem" in k.lower() for k in keys):
                            for k in ("classifier.3.weight", "conv_head.weight", "classifier.weight"):
                                if k in header and "shape" in header[k]:
                                    shape = header[k]["shape"]
                                    if 1024 in shape:
                                        meta["arch"] = "mobilenet_v3_small"
                                        break
                                    elif 1280 in shape:
                                        meta["arch"] = "mobilenet_v3_large"
                                        break
                            if "arch" not in meta:
                                meta["arch"] = "mobilenet_v3_small"
                    return meta
        except Exception:
            return {}
        return {}

    # PyTorch .pt / .pth checkpoint
    try:
        ckpt = torch.load(path, map_location="cpu", weights_only=False)
        if isinstance(ckpt, dict):
            return {
                k: v for k, v in ckpt.items()
                if k not in ("model_state_dict", "state_dict") and not isinstance(v, torch.Tensor)
            }
    except Exception:
        pass
    return {}


def remap_timm_weights_if_needed(
    state_dict: Dict[str, torch.Tensor],
    model: nn.Module,
) -> Dict[str, torch.Tensor]:
    """
    Remap timm MobileNetV3 layer names and tensor dimensions to torchvision MobileNetV3 format.
    Handles exact block structure, SE modules, conv_head dimensions, and classifier matching.
    """
    # Check if timm-style keys exist
    has_timm_keys = any(k.startswith("conv_stem.") or k.startswith("blocks.") for k in state_dict.keys())
    if not has_timm_keys:
        return state_dict

    mapped: Dict[str, torch.Tensor] = {}
    model_param_names = set(model.state_dict().keys())

    # 1. Stem
    stem_map = {
        "conv_stem.weight": "features.0.0.weight",
        "bn1.weight": "features.0.1.weight",
        "bn1.bias": "features.0.1.bias",
        "bn1.running_mean": "features.0.1.running_mean",
        "bn1.running_var": "features.0.1.running_var",
        "bn1.num_batches_tracked": "features.0.1.num_batches_tracked",
    }
    for tk, mk in stem_map.items():
        if tk in state_dict:
            mapped[mk] = state_dict[tk]

    # 2. Block 0 (features.1 in torchvision - inverted residual with NO expansion)
    b0_map = {
        "blocks.0.0.conv_dw.weight": "features.1.block.0.0.weight",
        "blocks.0.0.bn1.weight": "features.1.block.0.1.weight",
        "blocks.0.0.bn1.bias": "features.1.block.0.1.bias",
        "blocks.0.0.bn1.running_mean": "features.1.block.0.1.running_mean",
        "blocks.0.0.bn1.running_var": "features.1.block.0.1.running_var",
        "blocks.0.0.bn1.num_batches_tracked": "features.1.block.0.1.num_batches_tracked",
        "blocks.0.0.se.conv_reduce.weight": "features.1.block.1.fc1.weight",
        "blocks.0.0.se.conv_reduce.bias": "features.1.block.1.fc1.bias",
        "blocks.0.0.se.conv_expand.weight": "features.1.block.1.fc2.weight",
        "blocks.0.0.se.conv_expand.bias": "features.1.block.1.fc2.bias",
        "blocks.0.0.conv_pw.weight": "features.1.block.2.0.weight",
        "blocks.0.0.bn2.weight": "features.1.block.2.1.weight",
        "blocks.0.0.bn2.bias": "features.1.block.2.1.bias",
        "blocks.0.0.bn2.running_mean": "features.1.block.2.1.running_mean",
        "blocks.0.0.bn2.running_var": "features.1.block.2.1.running_var",
        "blocks.0.0.bn2.num_batches_tracked": "features.1.block.2.1.num_batches_tracked",
    }
    for tk, mk in b0_map.items():
        if tk in state_dict:
            mapped[mk] = state_dict[tk]

    # 3. Blocks 1 and 2 (features.2 and features.3 in torchvision - with expansion, NO SE)
    for idx, tb in [(2, "blocks.1.0"), (3, "blocks.1.1")]:
        b_map = {
            f"{tb}.conv_pw.weight": f"features.{idx}.block.0.0.weight",
            f"{tb}.bn1.weight": f"features.{idx}.block.0.1.weight",
            f"{tb}.bn1.bias": f"features.{idx}.block.0.1.bias",
            f"{tb}.bn1.running_mean": f"features.{idx}.block.0.1.running_mean",
            f"{tb}.bn1.running_var": f"features.{idx}.block.0.1.running_var",
            f"{tb}.bn1.num_batches_tracked": f"features.{idx}.block.0.1.num_batches_tracked",
            f"{tb}.conv_dw.weight": f"features.{idx}.block.1.0.weight",
            f"{tb}.bn2.weight": f"features.{idx}.block.1.1.weight",
            f"{tb}.bn2.bias": f"features.{idx}.block.1.1.bias",
            f"{tb}.bn2.running_mean": f"features.{idx}.block.1.1.running_mean",
            f"{tb}.bn2.running_var": f"features.{idx}.block.1.1.running_var",
            f"{tb}.bn2.num_batches_tracked": f"features.{idx}.block.1.1.num_batches_tracked",
            f"{tb}.conv_pwl.weight": f"features.{idx}.block.2.0.weight",
            f"{tb}.bn3.weight": f"features.{idx}.block.2.1.weight",
            f"{tb}.bn3.bias": f"features.{idx}.block.2.1.bias",
            f"{tb}.bn3.running_mean": f"features.{idx}.block.2.1.running_mean",
            f"{tb}.bn3.running_var": f"features.{idx}.block.2.1.running_var",
            f"{tb}.bn3.num_batches_tracked": f"features.{idx}.block.2.1.num_batches_tracked",
        }
        for tk, mk in b_map.items():
            if tk in state_dict:
                mapped[mk] = state_dict[tk]

    # 4. Blocks 3 through 10 (features.4 to features.11 in torchvision - with expansion and SE)
    timm_se_blocks = [
        (4, "blocks.2.0"), (5, "blocks.2.1"), (6, "blocks.2.2"),
        (7, "blocks.3.0"), (8, "blocks.3.1"),
        (9, "blocks.4.0"), (10, "blocks.4.1"), (11, "blocks.4.2"),
    ]
    for idx, tb in timm_se_blocks:
        b_map = {
            f"{tb}.conv_pw.weight": f"features.{idx}.block.0.0.weight",
            f"{tb}.bn1.weight": f"features.{idx}.block.0.1.weight",
            f"{tb}.bn1.bias": f"features.{idx}.block.0.1.bias",
            f"{tb}.bn1.running_mean": f"features.{idx}.block.0.1.running_mean",
            f"{tb}.bn1.running_var": f"features.{idx}.block.0.1.running_var",
            f"{tb}.bn1.num_batches_tracked": f"features.{idx}.block.0.1.num_batches_tracked",
            f"{tb}.conv_dw.weight": f"features.{idx}.block.1.0.weight",
            f"{tb}.bn2.weight": f"features.{idx}.block.1.1.weight",
            f"{tb}.bn2.bias": f"features.{idx}.block.1.1.bias",
            f"{tb}.bn2.running_mean": f"features.{idx}.block.1.1.running_mean",
            f"{tb}.bn2.running_var": f"features.{idx}.block.1.1.running_var",
            f"{tb}.bn2.num_batches_tracked": f"features.{idx}.block.1.1.num_batches_tracked",
            f"{tb}.se.conv_reduce.weight": f"features.{idx}.block.2.fc1.weight",
            f"{tb}.se.conv_reduce.bias": f"features.{idx}.block.2.fc1.bias",
            f"{tb}.se.conv_expand.weight": f"features.{idx}.block.2.fc2.weight",
            f"{tb}.se.conv_expand.bias": f"features.{idx}.block.2.fc2.bias",
            f"{tb}.conv_pwl.weight": f"features.{idx}.block.3.0.weight",
            f"{tb}.bn3.weight": f"features.{idx}.block.3.1.weight",
            f"{tb}.bn3.bias": f"features.{idx}.block.3.1.bias",
            f"{tb}.bn3.running_mean": f"features.{idx}.block.3.1.running_mean",
            f"{tb}.bn3.running_var": f"features.{idx}.block.3.1.running_var",
            f"{tb}.bn3.num_batches_tracked": f"features.{idx}.block.3.1.num_batches_tracked",
        }
        for tk, mk in b_map.items():
            if tk in state_dict:
                mapped[mk] = state_dict[tk]

    # 5. Last conv block (features.12 in torchvision)
    conv_head_map = {
        "blocks.5.0.conv.weight": "features.12.0.weight",
        "blocks.5.0.bn1.weight": "features.12.1.weight",
        "blocks.5.0.bn1.bias": "features.12.1.bias",
        "blocks.5.0.bn1.running_mean": "features.12.1.running_mean",
        "blocks.5.0.bn1.running_var": "features.12.1.running_var",
        "blocks.5.0.bn1.num_batches_tracked": "features.12.1.num_batches_tracked",
    }
    for tk, mk in conv_head_map.items():
        if tk in state_dict:
            mapped[mk] = state_dict[tk]

    # 6. Classifier layer 0 (Linear in torchvision, Conv2d 1x1 in timm)
    if "conv_head.weight" in state_dict:
        w = state_dict["conv_head.weight"]
        # Conv2d 1x1 weight [1024, 576, 1, 1] -> Linear [1024, 576]
        mapped["classifier.0.weight"] = w.squeeze(-1).squeeze(-1) if w.ndim == 4 else w
    if "conv_head.bias" in state_dict:
        mapped["classifier.0.bias"] = state_dict["conv_head.bias"]

    # 7. Retain any other directly matching keys
    for k, v in state_dict.items():
        if k not in mapped and k in model_param_names:
            mapped[k] = v

    print(f"  [Checkpoint] Remapped {len(mapped)} timm model keys to torchvision MobileNetV3 format.")
    return mapped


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
      - Safetensors weights (pure PyTorch loader with fallback)
      - Timm MobileNetV3 to torchvision key and dimension remapping
      - Automatic filtering of shape-mismatched parameters (e.g. classification head)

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

    checkpoint_meta: Dict[str, Any] = {}

    # Safetensors support (.safetensors)
    if path.suffix.lower() == ".safetensors":
        try:
            from safetensors.torch import load_file as safetensors_load
            from safetensors import safe_open
            state_dict = safetensors_load(str(path), device=str(device))
            try:
                with safe_open(str(path), framework="pt", device="cpu") as sf:
                    checkpoint_meta = sf.metadata() or {}
            except Exception:
                pass
            checkpoint = {"model_state_dict": state_dict, **checkpoint_meta}
        except ImportError:
            # Zero-dependency pure PyTorch safetensors loader fallback
            state_dict, checkpoint_meta = load_safetensors_pure_torch(path, device=device)
            checkpoint = {"model_state_dict": state_dict, **checkpoint_meta}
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

    # Remap timm weights to torchvision naming if present
    state_dict = remap_timm_weights_if_needed(state_dict, model)

    # Filter out parameters with shape mismatch (e.g. ImageNet 1000-class head vs binary head)
    model_state = model.state_dict()
    filtered_state_dict: Dict[str, torch.Tensor] = {}
    for k, v in state_dict.items():
        if k in model_state:
            if v.shape == model_state[k].shape:
                filtered_state_dict[k] = v
            else:
                print(f"  [Checkpoint Info] Skipping mismatched key '{k}': checkpoint shape {list(v.shape)} vs model shape {list(model_state[k].shape)}")
        else:
            filtered_state_dict[k] = v

    # Attempt loading
    try:
        missing_keys, unexpected_keys = model.load_state_dict(filtered_state_dict, strict=strict)
        if missing_keys:
            print(f"  [Checkpoint] Unloaded/Missing keys ({len(missing_keys)}): {missing_keys[:3]}...")
        if unexpected_keys:
            print(f"  [Checkpoint] Ignored unexpected keys ({len(unexpected_keys)}): {unexpected_keys[:3]}...")
    except RuntimeError as err:
        if strict:
            print(f"  [Checkpoint Warning] Strict loading failed ({err}). Retrying with strict=False...")
            missing_keys, unexpected_keys = model.load_state_dict(filtered_state_dict, strict=False)
            if missing_keys:
                print(f"  [Checkpoint] Unloaded/Missing keys ({len(missing_keys)}): {missing_keys[:3]}...")
            if unexpected_keys:
                print(f"  [Checkpoint] Ignored unexpected keys ({len(unexpected_keys)}): {unexpected_keys[:3]}...")
        else:
            raise

    # Return metadata dictionary
    if isinstance(checkpoint, dict):
        return {
            k: v for k, v in checkpoint.items()
            if k not in ("model_state_dict", "state_dict") and not isinstance(v, torch.Tensor)
        }
    return {}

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
    Preserves the file extension of the base model (.safetensors or .pt).

    If version_tag is specified, formats as:
      `<base_stem>_refined_<version_tag><ext>`
    If version_tag is not specified, finds existing versioned files in output_dir
    matching `<base_stem>_refined_v<N>.(pt|safetensors)` and increments to N+1:
      `<base_stem>_refined_v1<ext>`, `<base_stem>_refined_v2<ext>`, etc.

    Args:
        output_dir:  Directory where refined checkpoints are stored.
        base_name:   Base model file name (e.g. 'best_model.pt', 'model.safetensors') or path.
        version_tag: Optional user-specified version string.

    Returns:
        (resolved_version_tag, resolved_primary_output_path)
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    base_path = Path(base_name)
    base_stem = base_path.stem
    ext = base_path.suffix.lower() if base_path.suffix else ".pt"

    if version_tag:
        tag = version_tag.strip()
        if not tag.startswith("v") and tag.isdigit():
            tag = f"v{tag}"
        filename = f"{base_stem}_refined_{tag}{ext}"
        return tag, out_dir / filename

    # Inspect existing checkpoints (.pt or .safetensors) in output_dir
    pattern = re.compile(rf"^{re.escape(base_stem)}_refined_v(\d+)\.(pt|safetensors)$")
    existing_versions: List[int] = []

    for item in out_dir.iterdir():
        if item.is_file():
            match = pattern.match(item.name)
            if match:
                existing_versions.append(int(match.group(1)))

    next_v = max(existing_versions) + 1 if existing_versions else 1
    tag = f"v{next_v}"
    filename = f"{base_stem}_refined_{tag}{ext}"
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
    save_safetensors: bool = False,
) -> Path:
    """
    Save the fine-tuned model checkpoint with comprehensive refinement lineage and metadata.
    When a .safetensors base model is refined (or if save_safetensors=True), it exports BOTH
    .safetensors and .pt checkpoints, returning the path matching the base model format.
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    base_path = Path(base_model_path)
    base_stem = base_path.stem
    is_safetensors_base = base_path.suffix.lower() == ".safetensors"

    pt_save_path = out_dir / f"{base_stem}_refined_{version_tag}.pt"
    safetensors_save_path = out_dir / f"{base_stem}_refined_{version_tag}.safetensors"

    # 1. Save standard PyTorch .pt checkpoint with full dictionary metadata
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
    torch.save(checkpoint_payload, pt_save_path)
    print(f"  [Checkpoint] Saved refined PyTorch model → {pt_save_path}  (val F1={val_metrics.get('f1', 0.0):.4f})")

    # 2. If base model was .safetensors or save_safetensors is True, also export .safetensors
    if is_safetensors_base or save_safetensors:
        meta_str = {
            "arch": str(arch),
            "base_model": str(base_model_path),
            "version": str(version_tag),
            "epoch": str(epoch),
            "epochs_trained": str(epochs_trained),
            "lr": str(lr),
            "val_f1": str(val_metrics.get("f1", 0.0)),
            "refined_at": str(checkpoint_payload["refined_at"]),
        }
        save_safetensors_pure_torch(model.state_dict(), safetensors_save_path, metadata=meta_str)
        print(f"  [Checkpoint] Saved refined safetensors model → {safetensors_save_path}")

    # Return primary path matching the base model format
    return safetensors_save_path if is_safetensors_base else pt_save_path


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

