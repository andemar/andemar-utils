import pytest
import torch
from spam_service.model import (
    _require_gpu,
    build_model,
    count_trainable_params,
    freeze_base,
    unfreeze_all,
    unfreeze_last_blocks,
)


def test_require_gpu_with_force_cpu():
    # Should not raise when force_cpu is True
    _require_gpu(force_cpu=True)


def test_build_model_structure():
    # Use pretrained=False and force_cpu=True for fast unit testing
    model = build_model(pretrained=False, force_cpu=True)

    # Check classifier head replaced with 1 output unit
    assert model.classifier[1].out_features == 1
    assert model.classifier[1].in_features == 1792

    # Verify forward pass shape
    dummy_input = torch.randn(2, 3, 224, 224)
    output = model(dummy_input)
    assert output.shape == (2, 1)


def test_freezing_and_unfreezing():
    model = build_model(pretrained=False, force_cpu=True)

    # Freeze base
    freeze_base(model)
    head_params = count_trainable_params(model)
    # Head is Linear(1792, 1) -> 1792 weights + 1 bias = 1793 params
    assert head_params == 1793

    # Unfreeze last 2 blocks
    unfreeze_last_blocks(model, n_blocks=2)
    unfrozen_params = count_trainable_params(model)
    assert unfrozen_params > head_params

    # Unfreeze all
    unfreeze_all(model)
    assert all(p.requires_grad for p in model.parameters())
    assert count_trainable_params(model) > unfrozen_params

