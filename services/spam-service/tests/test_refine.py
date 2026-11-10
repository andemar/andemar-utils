from pathlib import Path
import pytest
import torch
import torch.nn as nn

from spam_service.model import (
    build_model,
    count_trainable_params,
    freeze_base,
    unfreeze_all,
)
from spam_service.refine import parse_args as parse_refine_args, refine
from spam_service.utils import (
    get_next_version,
    inspect_checkpoint_metadata,
    load_checkpoint,
    load_safetensors_pure_torch,
    remap_timm_weights_if_needed,
    save_checkpoint,
    save_refined_checkpoint,
    save_safetensors_pure_torch,
)
from spam_service.scan import parse_args as parse_scan_args, scan


def test_refine_cli_arg_parsing():
    args = parse_refine_args([
        "--base_model", "./output/best_model.pt",
        "--data_dir", "./custom_dataset",
        "--epochs", "5",
        "--batch_size", "8",
        "--lr", "2e-5",
        "--version_tag", "v2",
        "--force_cpu",
        "--verify_images",
    ])
    assert args.base_model == "./output/best_model.pt"
    assert args.data_dir == "./custom_dataset"
    assert args.epochs == 5
    assert args.batch_size == 8
    assert args.lr == 2e-5
    assert args.version_tag == "v2"
    assert args.force_cpu is True
    assert args.verify_images is True


def test_get_next_version_auto_increment(tmp_path: Path):
    out_dir = tmp_path / "ckpts"
    out_dir.mkdir()

    # Initial version should be v1
    tag1, path1 = get_next_version(out_dir, "best_model.pt")
    assert tag1 == "v1"
    assert path1.name == "best_model_refined_v1.pt"

    # Simulate existing v1 file
    path1.touch()

    # Next version should be v2
    tag2, path2 = get_next_version(out_dir, "best_model.pt")
    assert tag2 == "v2"
    assert path2.name == "best_model_refined_v2.pt"

    # Custom version tag
    tag_custom, path_custom = get_next_version(out_dir, "best_model.pt", version_tag="patch_01")
    assert tag_custom == "patch_01"
    assert path_custom.name == "best_model_refined_patch_01.pt"

    # Numeric version tag gets formatted as v<N>
    tag_num, path_num = get_next_version(out_dir, "best_model.pt", version_tag="5")
    assert tag_num == "v5"
    assert path_num.name == "best_model_refined_v5.pt"

    # Preserves .safetensors extension if base model is .safetensors
    tag_st, path_st = get_next_version(out_dir, "model.safetensors")
    assert tag_st == "v1"
    assert path_st.name == "model_refined_v1.safetensors"


def test_checkpoint_flexible_loading_and_module_strip(tmp_path: Path):
    device = torch.device("cpu")
    dummy_model = nn.Sequential(nn.Linear(4, 1))

    # Test 1: state dict with 'module.' prefix (e.g. from DDP / DataParallel)
    ddp_state_dict = {f"module.{k}": v for k, v in dummy_model.state_dict().items()}
    ckpt_path = tmp_path / "ddp_model.pt"
    torch.save({"model_state_dict": ddp_state_dict, "epoch": 3}, ckpt_path)

    target_model = nn.Sequential(nn.Linear(4, 1))
    meta = load_checkpoint(target_model, ckpt_path, device, strict=True)
    assert meta["epoch"] == 3

    # Test 2: bare state_dict (not nested in a dict)
    bare_path = tmp_path / "bare.pt"
    torch.save(dummy_model.state_dict(), bare_path)
    target_model_bare = nn.Sequential(nn.Linear(4, 1))
    load_checkpoint(target_model_bare, bare_path, device, strict=True)
    for p1, p2 in zip(dummy_model.parameters(), target_model_bare.parameters()):
        assert torch.allclose(p1, p2)


def test_architectures_and_unfreeze_all():
    # EfficientNet-B4
    eff = build_model(arch="efficientnet_b4", pretrained=False, force_cpu=True)
    assert eff.classifier[1].out_features == 1

    # MobileNetV3-Small
    mob_s = build_model(arch="mobilenet_v3_small", pretrained=False, force_cpu=True)
    assert mob_s.classifier[3].out_features == 1
    assert mob_s.classifier[3].in_features == 1024

    # MobileNetV3-Large
    mob_l = build_model(arch="mobilenet_v3_large", pretrained=False, force_cpu=True)
    assert mob_l.classifier[3].out_features == 1
    assert mob_l.classifier[3].in_features == 1280

    # Test unfreeze_all: freeze first, then unfreeze all
    freeze_base(mob_s)
    frozen_trainable = count_trainable_params(mob_s)
    unfreeze_all(mob_s)
    all_trainable = count_trainable_params(mob_s)
    assert all_trainable > frozen_trainable
    assert all(p.requires_grad for p in mob_s.parameters())


def test_save_refined_checkpoint_metadata(tmp_path: Path):
    model = nn.Sequential(nn.Linear(4, 1))
    output_dir = tmp_path / "refined_out"
    base_model = tmp_path / "base.pt"
    base_model.touch()

    saved_path = save_refined_checkpoint(
        model=model,
        output_dir=output_dir,
        base_model_path=base_model,
        version_tag="v1",
        epoch=2,
        epochs_trained=5,
        lr=1e-5,
        val_metrics={"accuracy": 0.9, "precision": 0.85, "recall": 0.95, "f1": 0.897},
        arch="efficientnet_b4",
    )

    assert saved_path.is_file()
    loaded_data = torch.load(saved_path, map_location="cpu", weights_only=False)
    assert loaded_data["arch"] == "efficientnet_b4"
    assert loaded_data["version"] == "v1"
    assert loaded_data["val_f1"] == 0.897
    assert loaded_data["lr"] == 1e-5
    assert loaded_data["class_to_idx"] == {"not_spam": 0, "spam": 1}
    assert "refined_at" in loaded_data


def test_refine_e2e_cpu(tmp_path: Path, sample_dataset_dir: Path):
    # 1. Prepare base model
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    base_model = build_model(arch="mobilenet_v3_small", pretrained=False, force_cpu=True)
    base_model_path = base_dir / "base_mobilenet.pt"
    save_checkpoint(base_model, base_dir, epoch=1, val_f1=0.75, filename="base_mobilenet.pt")

    base_stat_before = base_model_path.stat()

    # 2. Run refine on CPU
    output_dir = tmp_path / "refined_output"
    args = parse_refine_args([
        "--base_model", str(base_model_path),
        "--data_dir", str(sample_dataset_dir),
        "--epochs", "1",
        "--batch_size", "4",
        "--lr", "1e-4",
        "--output_dir", str(output_dir),
        "--arch", "mobilenet_v3_small",
        "--img_size", "64",
        "--force_cpu",
    ])

    saved_refined_path = refine(args)

    # 3. Verify base model unchanged
    base_stat_after = base_model_path.stat()
    assert base_stat_before.st_mtime_ns == base_stat_after.st_mtime_ns

    # 4. Verify refined checkpoint saved
    assert saved_refined_path.is_file()
    assert saved_refined_path.name == "base_mobilenet_refined_v1.pt"

    # 5. Verify refinement log
    log_file = output_dir / "refinement_log.csv"
    assert log_file.is_file()
    content = log_file.read_text(encoding="utf-8")
    assert "epoch,version,lr" in content
    assert "v1" in content

    # 6. Verify scan can load the refined model for inference
    scan_args = parse_scan_args([
        "--folder", str(sample_dataset_dir / "spam"),
        "--model", str(saved_refined_path),
        "--img_size", "64",
        "--force_cpu",
    ])
    scan_results = scan(scan_args)
    assert len(scan_results) == 3  # 3 spam sample images


def test_pure_torch_safetensors_roundtrip(tmp_path: Path):
    tensors = {
        "weight": torch.randn(4, 4, dtype=torch.float32),
        "bias": torch.tensor([1.0, 2.0, 3.0, 4.0], dtype=torch.float32),
    }
    metadata = {"arch": "mobilenet_v3_small", "version": "v1"}
    st_path = tmp_path / "test.safetensors"

    saved = save_safetensors_pure_torch(tensors, st_path, metadata=metadata)
    assert saved.is_file()

    loaded_tensors, loaded_meta = load_safetensors_pure_torch(st_path)
    assert loaded_meta["arch"] == "mobilenet_v3_small"
    assert torch.allclose(tensors["weight"], loaded_tensors["weight"])
    assert torch.allclose(tensors["bias"], loaded_tensors["bias"])


def test_inspect_checkpoint_metadata_safetensors(tmp_path: Path):
    tensors = {
        "conv_stem.weight": torch.randn(16, 3, 3, 3),
        "conv_head.weight": torch.randn(1024, 96, 1, 1),
    }
    st_path = tmp_path / "timm_model.safetensors"
    save_safetensors_pure_torch(tensors, st_path)

    # Automatically infers mobilenet_v3_small from tensor keys
    meta = inspect_checkpoint_metadata(st_path)
    assert meta["arch"] == "mobilenet_v3_small"


def test_remap_timm_weights():
    model = build_model(arch="mobilenet_v3_small", pretrained=False, force_cpu=True)
    timm_state_dict = {
        "conv_stem.weight": torch.randn(16, 3, 3, 3),
        "bn1.weight": torch.randn(16),
        "blocks.5.0.conv.weight": torch.randn(576, 96, 1, 1),
        "conv_head.weight": torch.randn(1024, 576, 1, 1),
    }
    remapped = remap_timm_weights_if_needed(timm_state_dict, model)
    assert "features.0.0.weight" in remapped
    assert "features.0.1.weight" in remapped
    assert "features.12.0.weight" in remapped
    assert "classifier.0.weight" in remapped
    assert remapped["classifier.0.weight"].shape == (1024, 576)


def test_refine_e2e_with_safetensors_base_model(tmp_path: Path, sample_dataset_dir: Path):
    # 1. Create a .safetensors base model
    base_dir = tmp_path / "safetensors_base"
    base_dir.mkdir()
    base_model = build_model(arch="mobilenet_v3_small", pretrained=False, force_cpu=True)
    base_st_path = base_dir / "best_model.safetensors"
    save_safetensors_pure_torch(base_model.state_dict(), base_st_path, metadata={"arch": "mobilenet_v3_small"})

    # 2. Run refine pointing to .safetensors file
    output_dir = tmp_path / "st_refined_output"
    args = parse_refine_args([
        "--base_model", str(base_st_path),
        "--data_dir", str(sample_dataset_dir),
        "--epochs", "1",
        "--batch_size", "4",
        "--lr", "1e-4",
        "--output_dir", str(output_dir),
        "--img_size", "64",
        "--force_cpu",
    ])

    saved_refined_path = refine(args)

    # 3. Verify primary refined checkpoint matches base format (.safetensors)
    assert saved_refined_path.is_file()
    assert saved_refined_path.name == "best_model_refined_v1.safetensors"

    # 4. Verify companion .pt checkpoint with training metadata is ALSO created
    pt_refined_path = output_dir / "best_model_refined_v1.pt"
    assert pt_refined_path.is_file()


