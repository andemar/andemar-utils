import pytest
import torch
from spam_service.dataset import (
    CLASS_TO_IDX,
    SUPPORTED_EXTENSIONS,
    SpamDataset,
    get_sample_weights,
    get_train_transforms,
    get_val_transforms,
)


def test_supported_extensions_and_classes():
    assert "spam" in CLASS_TO_IDX
    assert "not_spam" in CLASS_TO_IDX
    assert CLASS_TO_IDX["spam"] == 1
    assert CLASS_TO_IDX["not_spam"] == 0
    assert ".jpg" in SUPPORTED_EXTENSIONS
    assert ".png" in SUPPORTED_EXTENSIONS


def test_spam_dataset_loading(sample_dataset_dir):
    transform = get_val_transforms(img_size=128)
    ds = SpamDataset(data_dir=sample_dataset_dir, transform=transform)

    # 3 spam + 5 not_spam = 8 total
    assert len(ds) == 8
    labels = ds.get_labels()
    assert sum(labels) == 3

    img, label = ds[0]
    assert isinstance(img, torch.Tensor)
    assert img.shape == (3, 128, 128)
    assert isinstance(label, torch.Tensor)
    assert label.item() in (0.0, 1.0)


def test_spam_dataset_subset_indices(sample_dataset_dir):
    ds_subset = SpamDataset(data_dir=sample_dataset_dir, indices=[0, 1])
    assert len(ds_subset) == 2


def test_spam_dataset_missing_folder(tmp_path):
    empty_dir = tmp_path / "incomplete"
    empty_dir.mkdir()
    (empty_dir / "spam").mkdir()
    # missing not_spam/
    with pytest.raises(FileNotFoundError):
        SpamDataset(data_dir=empty_dir)


def test_sample_weights():
    labels = [1, 0, 0, 0]
    weights = get_sample_weights(labels)
    assert len(weights) == 4
    # spam weight should be 1/1 = 1.0, not_spam should be 1/3 = 0.333...
    assert weights[0] == 1.0
    assert pytest.approx(weights[1], 0.01) == 1.0 / 3.0


def test_transforms_shapes():
    train_tf = get_train_transforms(img_size=160)
    val_tf = get_val_transforms(img_size=160)
    from PIL import Image

    dummy = Image.new("RGB", (200, 250), color=(100, 100, 100))
    t_out = train_tf(dummy)
    v_out = val_tf(dummy)

    assert t_out.shape == (3, 160, 160)
    assert v_out.shape == (3, 160, 160)


def test_spam_dataset_with_ham_alias(tmp_path, create_dummy_image):
    dataset_dir = tmp_path / "alias_dataset"
    spam_dir = dataset_dir / "spam"
    ham_dir = dataset_dir / "ham"  # using 'ham' alias instead of 'not_spam'

    create_dummy_image(spam_dir / "spam_0.jpg")
    create_dummy_image(ham_dir / "ham_0.jpg")

    ds = SpamDataset(data_dir=dataset_dir)
    assert len(ds) == 2
    assert ds.get_labels() == [0, 1]


def test_spam_dataset_separate_dirs(tmp_path, create_dummy_image):
    s_dir = tmp_path / "custom_spam"
    ns_dir = tmp_path / "custom_clean"

    create_dummy_image(s_dir / "s.jpg")
    create_dummy_image(ns_dir / "c.png")

    ds = SpamDataset(spam_dir=s_dir, not_spam_dir=ns_dir)
    assert len(ds) == 2


def test_spam_dataset_corrupt_image_skipped(tmp_path, create_dummy_image):
    dataset_dir = tmp_path / "corrupt_test"
    spam_dir = dataset_dir / "spam"
    not_spam_dir = dataset_dir / "not_spam"

    create_dummy_image(spam_dir / "valid_spam.jpg")
    create_dummy_image(not_spam_dir / "valid_clean.jpg")

    # Create a corrupted file
    corrupt_file = spam_dir / "corrupted.jpg"
    corrupt_file.write_bytes(b"NOT_A_VALID_JPEG_HEADER_CORRUPTED_BYTES")

    # With verify_images=True, the corrupt file should be skipped without throwing
    ds = SpamDataset(data_dir=dataset_dir, verify_images=True)
    assert len(ds) == 2

