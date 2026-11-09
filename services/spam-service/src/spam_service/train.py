"""
train.py
--------
CLI training script for the spam vs. manga binary image classifier.

Usage:
    spam-train --data_dir ./dataset --epochs 30 --batch_size 32
    python -m spam_service.train --data_dir ./dataset --epochs 30

Two-phase fine-tuning strategy:
  Phase 1 (epochs 1–10)   : Only the classifier head is trained (base frozen).
  Phase 2 (epochs 11–end) : Last 2 EfficientNet blocks + head are unfrozen,
                             trained at a lower LR (1e-5).
"""

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import torch
import torch.nn as nn
from torch.cuda.amp import GradScaler, autocast
from torch.optim import AdamW
from torch.optim.lr_scheduler import CosineAnnealingLR
from torch.utils.data import DataLoader, WeightedRandomSampler
from sklearn.model_selection import train_test_split

from spam_service.model import build_model, count_trainable_params, freeze_base, unfreeze_last_blocks
from spam_service.dataset import SpamDataset, get_sample_weights, get_train_transforms, get_val_transforms
from spam_service.utils import (
    compute_metrics,
    format_metrics_str,
    get_pos_weight,
    log_epoch,
    print_gpu_memory,
    save_checkpoint,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
PHASE1_EPOCHS: int = 10          # Epochs to train with frozen base
PHASE2_LR: float = 1e-5          # Lower LR for fine-tuning in Phase 2
RANDOM_SEED: int = 42            # For reproducible train/val splits
VAL_SPLIT: float = 0.2           # 20% of data used for validation
NUM_WORKERS: int = 4             # DataLoader worker processes


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="spam-train",
        description="Train EfficientNet-B4 spam vs. manga binary classifier",
    )
    parser.add_argument(
        "--data_dir",
        type=str,
        default="./dataset",
        help="Root folder with 'spam/' and 'not_spam/' subfolders (default: ./dataset)",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=30,
        help="Total number of training epochs (default: 30)",
    )
    parser.add_argument(
        "--batch_size",
        type=int,
        default=32,
        help="Training batch size (default: 32)",
    )
    parser.add_argument(
        "--lr",
        type=float,
        default=1e-4,
        help="Learning rate for Phase 1 (default: 1e-4)",
    )
    parser.add_argument(
        "--output_dir",
        type=str,
        default="./output",
        help="Directory to save model checkpoint and training log (default: ./output)",
    )
    parser.add_argument(
        "--img_size",
        type=int,
        default=380,
        help="Input image size in pixels (default: 380 for EfficientNet-B4)",
    )
    parser.add_argument(
        "--force_cpu",
        action="store_true",
        default=False,
        help="Allow running training on CPU (useful for debugging/testing without NVIDIA GPU)",
    )
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# Data loading helpers
# ---------------------------------------------------------------------------

def build_dataloaders(
    data_dir: str,
    img_size: int,
    batch_size: int,
    seed: int,
) -> Tuple[DataLoader, DataLoader, List[int]]:
    """Build train and validation DataLoaders with stratified split."""
    full_dataset = SpamDataset(data_dir=data_dir)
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

    print(f"  Dataset: {len(all_labels)} total images")
    print(f"    Train: {len(train_indices)} (spam: {sum(train_labels)}, not_spam: {len(train_labels) - sum(train_labels)})")
    print(f"    Val:   {len(val_indices)} (spam: {sum(val_labels)}, not_spam: {len(val_labels) - sum(val_labels)})")

    train_dataset = SpamDataset(
        data_dir=data_dir,
        transform=get_train_transforms(img_size),
        indices=train_indices,
    )
    val_dataset = SpamDataset(
        data_dir=data_dir,
        transform=get_val_transforms(img_size),
        indices=val_indices,
    )

    sample_weights = get_sample_weights(train_labels)
    sampler = WeightedRandomSampler(
        weights=sample_weights,
        num_samples=len(sample_weights),
        replacement=True,
    )

    workers = NUM_WORKERS if os.name != "nt" else 0  # Safe default on Windows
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
# Training epoch
# ---------------------------------------------------------------------------

def train_one_epoch(
    model: nn.Module,
    loader: DataLoader,
    criterion: nn.Module,
    optimizer: torch.optim.Optimizer,
    scaler: GradScaler,
    device: torch.device,
) -> Tuple[float, Dict[str, float]]:
    model.train()
    total_loss: float = 0.0
    all_targets: List[int] = []
    all_logits: List[float] = []

    use_cuda = device.type == "cuda"

    for images, targets in loader:
        images = images.to(device, non_blocking=use_cuda)
        targets = targets.to(device, non_blocking=use_cuda)

        optimizer.zero_grad()

        with autocast(enabled=use_cuda):
            logits = model(images).squeeze(-1)
            loss = criterion(logits, targets)

        scaler.scale(loss).backward()
        scaler.step(optimizer)
        scaler.update()

        total_loss += loss.item() * len(targets)
        all_targets.extend(targets.cpu().int().tolist())
        all_logits.extend(logits.detach().cpu().float().tolist())

    avg_loss = total_loss / len(all_targets) if all_targets else 0.0
    metrics = compute_metrics(all_targets, all_logits)
    return avg_loss, metrics


# ---------------------------------------------------------------------------
# Validation epoch
# ---------------------------------------------------------------------------

@torch.no_grad()
def validate(
    model: nn.Module,
    loader: DataLoader,
    criterion: nn.Module,
    device: torch.device,
) -> Tuple[float, Dict[str, float]]:
    model.eval()
    total_loss: float = 0.0
    all_targets: List[int] = []
    all_logits: List[float] = []

    use_cuda = device.type == "cuda"

    for images, targets in loader:
        images = images.to(device, non_blocking=use_cuda)
        targets = targets.to(device, non_blocking=use_cuda)

        with autocast(enabled=use_cuda):
            logits = model(images).squeeze(-1)
            loss = criterion(logits, targets)

        total_loss += loss.item() * len(targets)
        all_targets.extend(targets.cpu().int().tolist())
        all_logits.extend(logits.detach().cpu().float().tolist())

    avg_loss = total_loss / len(all_targets) if all_targets else 0.0
    metrics = compute_metrics(all_targets, all_logits)
    return avg_loss, metrics


# ---------------------------------------------------------------------------
# Main training routine
# ---------------------------------------------------------------------------

def train(args: argparse.Namespace) -> None:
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

    os.makedirs(args.output_dir, exist_ok=True)
    csv_log_path = os.path.join(args.output_dir, "training_log.csv")

    print("\n[1/4] Preparing datasets...")
    train_loader, val_loader, train_labels = build_dataloaders(
        data_dir=args.data_dir,
        img_size=args.img_size,
        batch_size=args.batch_size,
        seed=RANDOM_SEED,
    )

    pos_weight = get_pos_weight(train_labels, device=device)
    print(f"  pos_weight: {pos_weight.item():.3f} (heavier penalty for missing spam)")
    criterion = nn.BCEWithLogitsLoss(pos_weight=pos_weight)

    print("\n[2/4] Building model (EfficientNet-B4)...")
    model = build_model(force_cpu=args.force_cpu)
    model = model.to(device)

    print("\n[3/4] Starting Phase 1: Classifier head training (base frozen)...")
    freeze_base(model)
    print(f"  Trainable parameters: {count_trainable_params(model):,}")

    optimizer = AdamW(
        filter(lambda p: p.requires_grad, model.parameters()),
        lr=args.lr,
        weight_decay=1e-4,
    )
    scheduler = CosineAnnealingLR(optimizer, T_max=PHASE1_EPOCHS, eta_min=1e-6)
    scaler = GradScaler(enabled=(device.type == "cuda"))

    best_val_f1: float = -1.0
    phase2_started: bool = False

    print("\n[4/4] Training loop...")
    print("=" * 75)

    for epoch in range(1, args.epochs + 1):
        if epoch > PHASE1_EPOCHS and not phase2_started:
            phase2_started = True
            print("\n" + "=" * 75)
            print("[Phase 2] Unfreezing last 2 EfficientNet blocks + head...")
            unfreeze_last_blocks(model, n_blocks=2)
            print(f"  Trainable parameters: {count_trainable_params(model):,}")

            remaining_epochs = args.epochs - PHASE1_EPOCHS
            optimizer = AdamW(
                filter(lambda p: p.requires_grad, model.parameters()),
                lr=PHASE2_LR,
                weight_decay=1e-4,
            )
            scheduler = CosineAnnealingLR(optimizer, T_max=remaining_epochs, eta_min=1e-7)

        epoch_start = time.time()
        phase_label = "Phase 2" if phase2_started else "Phase 1"

        train_loss, train_metrics = train_one_epoch(
            model, train_loader, criterion, optimizer, scaler, device
        )
        val_loss, val_metrics = validate(
            model, val_loader, criterion, device
        )
        scheduler.step()

        elapsed = time.time() - epoch_start
        print(f"\nEpoch {epoch:02d}/{args.epochs:02d} [{phase_label}] ({elapsed:.1f}s) — LR: {scheduler.get_last_lr()[0]:.2e}")
        print(format_metrics_str("Train", train_loss, train_metrics))
        print(format_metrics_str("Val  ", val_loss, val_metrics))
        print_gpu_memory(f"Epoch {epoch}")

        val_f1 = val_metrics["f1"]
        if val_f1 > best_val_f1:
            best_val_f1 = val_f1
            save_checkpoint(model, args.output_dir, epoch, val_f1)

        log_epoch(csv_log_path, {
            "epoch":          epoch,
            "phase":          phase_label,
            "lr":             scheduler.get_last_lr()[0],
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

    print("\n" + "=" * 75)
    print(f"[Done] Training complete. Best Val F1: {best_val_f1:.4f}")
    print(f"[Done] Best model saved → {os.path.join(args.output_dir, 'best_model.pt')}")
    print(f"[Done] Training log    → {csv_log_path}")


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    train(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())

