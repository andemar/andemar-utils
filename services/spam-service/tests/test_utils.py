import torch
import torch.nn as nn
from spam_service.utils import (
    compute_metrics,
    format_metrics_str,
    get_pos_weight,
    load_checkpoint,
    log_epoch,
    save_checkpoint,
)


def test_compute_metrics_perfect_prediction():
    y_true = [1, 1, 0, 0]
    # high logits for class 1, negative logits for class 0
    y_logits = [5.0, 4.0, -5.0, -4.0]
    metrics = compute_metrics(y_true, y_logits, threshold=0.5)

    assert metrics["accuracy"] == 1.0
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == 1.0
    assert metrics["f1"] == 1.0


def test_compute_metrics_all_negative_predictions():
    y_true = [1, 0]
    y_logits = [-5.0, -5.0]
    metrics = compute_metrics(y_true, y_logits, threshold=0.5)

    assert metrics["accuracy"] == 0.5
    assert metrics["precision"] == 0.0
    assert metrics["recall"] == 0.0
    assert metrics["f1"] == 0.0


def test_get_pos_weight():
    labels = [1, 0, 0, 0]  # 1 spam, 3 clean
    device = torch.device("cpu")
    pos_weight = get_pos_weight(labels, device)

    assert isinstance(pos_weight, torch.Tensor)
    assert pos_weight.item() == 3.0


def test_checkpoint_save_and_load(tmp_path):
    device = torch.device("cpu")
    model = nn.Sequential(nn.Linear(4, 1))
    output_dir = tmp_path / "checkpoints"

    save_checkpoint(
        model=model,
        output_dir=output_dir,
        epoch=5,
        val_f1=0.92,
        filename="test_model.pt",
    )

    ckpt_path = output_dir / "test_model.pt"
    assert ckpt_path.is_file()

    model_new = nn.Sequential(nn.Linear(4, 1))
    meta = load_checkpoint(model_new, ckpt_path, device)

    assert meta["epoch"] == 5
    assert meta["val_f1"] == 0.92
    for p1, p2 in zip(model.parameters(), model_new.parameters()):
        assert torch.allclose(p1, p2)


def test_log_epoch(tmp_path):
    csv_file = tmp_path / "training_log.csv"
    row1 = {"epoch": 1, "train_loss": 0.5, "val_f1": 0.8}
    row2 = {"epoch": 2, "train_loss": 0.3, "val_f1": 0.9}

    log_epoch(csv_file, row1)
    log_epoch(csv_file, row2)

    assert csv_file.is_file()
    lines = csv_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3  # header + 2 rows
    assert "epoch,train_loss,val_f1" in lines[0]


def test_format_metrics_str():
    metrics = {"accuracy": 0.95, "precision": 0.9, "recall": 0.92, "f1": 0.91}
    s = format_metrics_str("Train", 0.1234, metrics)
    assert "Train" in s
    assert "0.1234" in s
    assert "0.9500" in s
    assert "0.9100" in s

