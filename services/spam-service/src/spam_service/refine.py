"""
refine.py
---------
CLI refinement / fine-tuning script for the spam vs. manga binary classifier.

Loads an existing trained model checkpoint (.pt), unfreezes all layers for end-to-end
fine-tuning at a lower learning rate on new/misclassified user-supplied images,
and exports versioned checkpoints with comprehensive lineage metadata.

Usage:
    spam-refine --base_model ./output/best_model.pt --data_dir ./new_images --epochs 10
    python -m spam_service.refine --base_model ./output/best_model.pt --data_dir ./new_images --lr 1e-5
    spam-service refine --base_model ./output/best_model.pt --data_dir ./new_images --version_tag v2
"""

import argparse
import os
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional, Tuple

import torch
import torch.nn as nn
from torch.cuda.amp import GradScaler
from torch.optim import AdamW
from torch.optim.lr_scheduler import CosineAnnealingLR
from torch.utils.data import DataLoader, WeightedRandomSampler
from sklearn.model_selection import train_test_split

from spam_service.model import (
    build_model,
    count_trainable_params,
    unfreeze_all,
)
from spam_service.dataset import (
    CLASS_TO_IDX,
    SpamDataset,
    get_sample_weights,
    get_train_transforms,
    get_val_transforms,
)
from spam_service.train import train_one_epoch, validate
from spam_service.utils import (
    format_metrics_str,
    get_next_version,
    get_pos_weight,
    inspect_checkpoint_metadata,
    load_checkpoint,
    log_epoch,
    print_gpu_memory,
    save_refined_checkpoint,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_REFINEMENT_LR: float = 1e-5     # Conservative LR to preserve learned representations
DEFAULT_REFINEMENT_EPOCHS: int = 10     # Typical refinement epoch budget
RANDOM_SEED: int = 42
VAL_SPLIT: float = 0.2
NUM_WORKERS: int = 4


# ---------------------------------------------------------------------------
# Argument Parsing
# ---------------------------------------------------------------------------

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="spam-refine",
        description="Fine-tune an existing model checkpoint on local images with full-layer training",
    )
    parser.add_argument(
        "--base_model",
        type=str,
        required=True,
        help="Path to the existing trained model checkpoint (.pt or .safetensors) to refine",
    )
    parser.add_argument(
        "--data_dir",
        type=str,
        default=None,
        help="Root folder containing 'spam/' and 'not_spam/' (or 'ham'/'clean') subfolders",
    )
    parser.add_argument(
        "--spam_dir",
        type=str,
        default=None,
        help="Path to folder containing positive/spam images (overrides data_dir/spam)",
    )
    parser.add_argument(
        "--not_spam_dir",
        type=str,
        default=None,
        help="Path to folder containing negative/clean images (overrides data_dir/not_spam)",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=DEFAULT_REFINEMENT_EPOCHS,
        help=f"Number of fine-tuning epochs (default: {DEFAULT_REFINEMENT_EPOCHS})",
    )
    parser.add_argument(
        "--batch_size",
        type=int,
        default=16,
        help="Batch size for fine-tuning (default: 16)",
    )
    parser.add_argument(
        "--lr",
        type=float,
        default=DEFAULT_REFINEMENT_LR,
        help=f"Learning rate for fine-tuning across all layers (default: {DEFAULT_REFINEMENT_LR})",
    )
    parser.add_argument(
        "--output_dir",
        type=str,
        default="./output",
        help="Directory to save refined model checkpoints and logs (default: ./output)",
    )
    parser.add_argument(
        "--version_tag",
        type=str,
        default=None,
        help="Custom version identifier (e.g. 'v2', 'user_patch1'). If omitted, auto-increments v<N>",
    )
    parser.add_argument(
        "--arch",
        type=str,
        default=None,
        help="Model architecture ('efficientnet_b4', 'mobilenet_v3_small', 'mobilenet_v3_large'). Auto-detected if stored in checkpoint",
    )
    parser.add_argument(
        "--img_size",
        type=int,
        default=None,
        help="Input image resolution in pixels (default: 380 for EfficientNet-B4, 224 for MobileNetV3)",
    )
    parser.add_argument(
        "--verify_images",
        action="store_true",
        default=False,
        help="Verify PIL image headers and skip corrupt files during ingestion",
    )
    parser.add_argument(
        "--export_safetensors",
        action="store_true",
        default=False,
        help="Also export refined checkpoint in .safetensors format (auto-enabled if base_model is .safetensors)",
    )
    parser.add_argument(
        "--force_cpu",
        action="store_true",
        default=False,
        help="Force execution on CPU (useful for debugging/testing without an NVIDIA GPU)",
    )
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# Data Loading Helper
# ---------------------------------------------------------------------------

def build_refinement_dataloaders(
    data_dir: Optional[str],
    spam_dir: Optional[str],
    not_spam_dir: Optional[str],
    img_size: int,
    batch_size: int,
    seed: int,
    verify_images: bool = False,
) -> Tuple[DataLoader, DataLoader, List[int]]:
    """Build train and validation DataLoaders with stratified split for refinement."""
    full_dataset = SpamDataset(
        data_dir=data_dir,
        spam_dir=spam_dir,
        not_spam_dir=not_spam_dir,
        verify_images=verify_images,
    )
    all_labels = full_dataset.get_labels()

    all_indices = list(range(len(all_labels)))
    train_indices, val_indices = train_test_split(
        all_indices,
        test_size=VAL_SPLIT,
        stratify=all_labels,
        random_state=seed,
    )

    train_labels = [all_labels[i] for i in train_indices]
    val_labels = [all_labels[i] for i in val_indices]

    print(f"  Refinement Dataset: {len(all_labels)} total images")
    print(f"    Train: {len(train_indices)} (spam: {sum(train_labels)}, clean: {len(train_labels) - sum(train_labels)})")
    print(f"    Val:   {len(val_indices)} (spam: {sum(val_labels)}, clean: {len(val_labels) - sum(val_labels)})")

    train_dataset = SpamDataset(
        data_dir=data_dir,
        spam_dir=spam_dir,
        not_spam_dir=not_spam_dir,
        transform=get_train_transforms(img_size),
        indices=train_indices,
    )
    val_dataset = SpamDataset(
        data_dir=data_dir,
        spam_dir=spam_dir,
        not_spam_dir=not_spam_dir,
        transform=get_val_transforms(img_size),
        indices=val_indices,
    )

    sample_weights = get_sample_weights(train_labels)
    sampler = WeightedRandomSampler(
        weights=sample_weights,
        num_samples=len(sample_weights),
        replacement=True,
    )

    workers = NUM_WORKERS if os.name != "nt" else 0
    train_loader = DataLoader(
        train_dataset,
        batch_size=batch_size,
        sampler=sampler,
        num_workers=workers,
        pin_memory=torch.cuda.is_available(),
    )
    val_loader = DataLoader(
        val_dataset,
        batch_size=batch_size,
        shuffle=False,
        num_workers=workers,
        pin_memory=torch.cuda.is_available(),
    )

    return train_loader, val_loader, train_labels


# ---------------------------------------------------------------------------
# Refinement Routine
# ---------------------------------------------------------------------------

def refine(args: argparse.Namespace) -> Path:
    # 1. Device configuration
    if args.force_cpu or os.environ.get("SPAM_SERVICE_ALLOW_CPU") == "1":
        device = torch.device("cpu")
        print("[Warning] Running on CPU as requested by --force_cpu.")
    else:
        if not torch.cuda.is_available():
            raise RuntimeError(
                "No CUDA GPU detected. This project requires an NVIDIA GPU with CUDA.\n"
                "To force CPU execution, pass --force_cpu or set SPAM_SERVICE_ALLOW_CPU=1."
            )
        device = torch.device("cuda")

    print(f"[Device] Using {device} ({torch.cuda.get_device_name(0) if device.type == 'cuda' else 'CPU'})")
    torch.manual_seed(RANDOM_SEED)

    # Validate inputs
    base_model_path = Path(args.base_model)
    if not base_model_path.is_file():
        raise FileNotFoundError(f"Base model checkpoint not found: {base_model_path}")

    if not args.data_dir and not (args.spam_dir and args.not_spam_dir):
        raise ValueError("Must provide either --data_dir OR both --spam_dir and --not_spam_dir")

    os.makedirs(args.output_dir, exist_ok=True)
    csv_log_path = os.path.join(args.output_dir, "refinement_log.csv")

    # 2. Inspect checkpoint and determine architecture
    print(f"\n[1/5] Inspecting base checkpoint: {base_model_path}")
    resolved_arch = args.arch
    ckpt_meta = inspect_checkpoint_metadata(base_model_path)

    if resolved_arch is None and "arch" in ckpt_meta:
        resolved_arch = ckpt_meta["arch"]
        print(f"  Detected architecture from checkpoint: {resolved_arch}")

    if resolved_arch is None:
        base_name_lower = base_model_path.name.lower()
        if "mobilenet" in base_name_lower or "lamb" in base_name_lower:
            resolved_arch = "mobilenet_v3_small"
        else:
            resolved_arch = "efficientnet_b4"
        print(f"  Architecture unspecified. Resolved to: {resolved_arch}")

    # Determine image size based on architecture
    img_size = args.img_size
    if img_size is None:
        img_size = 380 if "efficientnet" in resolved_arch.lower() else 224
    print(f"  Target image size: {img_size}x{img_size}")

    # 3. Instantiate model architecture and load base weights
    print(f"\n[2/5] Building architecture ({resolved_arch}) and loading weights...")
    model = build_model(
        arch=resolved_arch,
        pretrained=False,
        force_cpu=args.force_cpu,
    )
    meta = load_checkpoint(model, base_model_path, device=device, strict=True)
    model = model.to(device)

    # 4. Full fine-tuning: unfreeze all layers
    print("\n[3/5] Configuring full fine-tuning (unfreezing ALL layers)...")
    unfreeze_all(model)
    total_trainable = count_trainable_params(model)
    print(f"  All parameters unfrozen. Trainable parameters: {total_trainable:,}")

    # 5. Prepare datasets
    print("\n[4/5] Ingesting dataset and building DataLoaders...")
    train_loader, val_loader, train_labels = build_refinement_dataloaders(
        data_dir=args.data_dir,
        spam_dir=args.spam_dir,
        not_spam_dir=args.not_spam_dir,
        img_size=img_size,
        batch_size=args.batch_size,
        seed=RANDOM_SEED,
        verify_images=args.verify_images,
    )

    pos_weight = get_pos_weight(train_labels, device=device)
    print(f"  pos_weight: {pos_weight.item():.3f} (penalty weight for positive class)")
    criterion = nn.BCEWithLogitsLoss(pos_weight=pos_weight)

    # Optimizer with conservative fine-tuning learning rate
    optimizer = AdamW(
        filter(lambda p: p.requires_grad, model.parameters()),
        lr=args.lr,
        weight_decay=1e-4,
    )
    scheduler = CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=1e-7)
    scaler = GradScaler(enabled=(device.type == "cuda"))

    # Resolve version tag and target checkpoint filename
    version_tag, target_ckpt_path = get_next_version(
        output_dir=args.output_dir,
        base_name=base_model_path.name,
        version_tag=args.version_tag,
    )
    print(f"\nTarget refined checkpoint: {target_ckpt_path} (Version: {version_tag})")
    print(f"Base checkpoint preserved intact: {base_model_path}")

    best_val_f1: float = -1.0
    best_metrics: Dict[str, float] = {}
    best_epoch: int = 1

    # 6. Fine-Tuning Execution
    print("\n[5/5] Executing fine-tuning loop...")
    print("=" * 75)

    for epoch in range(1, args.epochs + 1):
        epoch_start = time.time()
        current_lr = scheduler.get_last_lr()[0]

        try:
            train_loss, train_metrics = train_one_epoch(
                model, train_loader, criterion, optimizer, scaler, device
            )
            val_loss, val_metrics = validate(
                model, val_loader, criterion, device
            )
        except torch.cuda.OutOfMemoryError as oom_err:
            print("\n[CUDA Out of Memory] Training encountered CUDA OOM error.")
            print("Try reducing --batch_size (e.g. 8 or 4) or --img_size.")
            torch.cuda.empty_cache()
            raise oom_err

        scheduler.step()
        elapsed = time.time() - epoch_start

        print(
            f"\nRefinement Epoch {epoch:02d}/{args.epochs:02d} ({elapsed:.1f}s) — LR: {current_lr:.2e}"
        )
        print(format_metrics_str("Train", train_loss, train_metrics))
        print(format_metrics_str("Val  ", val_loss, val_metrics))
        print_gpu_memory(f"Refinement Epoch {epoch}")

        val_f1 = val_metrics["f1"]
        if val_f1 > best_val_f1:
            best_val_f1 = val_f1
            best_metrics = val_metrics
            best_epoch = epoch
            save_refined_checkpoint(
                model=model,
                output_dir=args.output_dir,
                base_model_path=base_model_path,
                version_tag=version_tag,
                epoch=epoch,
                epochs_trained=args.epochs,
                lr=args.lr,
                val_metrics=val_metrics,
                arch=resolved_arch,
                class_to_idx=CLASS_TO_IDX,
                filename=target_ckpt_path.name,
                save_safetensors=args.export_safetensors,
            )

        log_epoch(csv_log_path, {
            "epoch":          epoch,
            "version":        version_tag,
            "lr":             current_lr,
            "train_loss":     round(train_loss, 6),
            "train_acc":      train_metrics["accuracy"],
            "train_prec":     train_metrics["precision"],
            "train_recall":   train_metrics["recall"],
            "train_f1":       train_metrics["f1"],
            "val_loss":       round(val_loss, 6),
            "val_acc":        val_metrics["accuracy"],
            "val_prec":       val_metrics["precision"],
            "val_recall":     val_metrics["recall"],
            "val_f1":         val_metrics["f1"],
            "gpu_mem_mb":     round(torch.cuda.memory_allocated() / 1024 ** 2, 1) if device.type == "cuda" else 0.0,
        })

    # If for any reason best_val_f1 remained -1.0 (e.g. all 0), save at least the last model state
    if not target_ckpt_path.is_file():
        save_refined_checkpoint(
            model=model,
            output_dir=args.output_dir,
            base_model_path=base_model_path,
            version_tag=version_tag,
            epoch=args.epochs,
            epochs_trained=args.epochs,
            lr=args.lr,
            val_metrics=val_metrics,
            arch=resolved_arch,
            class_to_idx=CLASS_TO_IDX,
            filename=target_ckpt_path.name,
            save_safetensors=args.export_safetensors,
        )

    print("\n" + "=" * 75)
    print(f"[Done] Refinement complete! Best Val F1: {best_val_f1:.4f} (at Epoch {best_epoch})")
    print(f"[Done] Refined model saved → {target_ckpt_path}")
    print(f"[Done] Base model intact  → {base_model_path}")
    print(f"[Done] Refinement log     → {csv_log_path}")
    return target_ckpt_path


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    refine(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())

