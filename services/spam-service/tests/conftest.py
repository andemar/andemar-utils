import os
from pathlib import Path
import pytest
from PIL import Image


@pytest.fixture(autouse=True)
def allow_cpu_for_tests(monkeypatch):
    """Enable CPU execution for all tests so tests run reliably anywhere."""
    monkeypatch.setenv("SPAM_SERVICE_ALLOW_CPU", "1")


@pytest.fixture
def create_dummy_image():
    """Factory fixture to create a valid synthetic image file."""
    def _create(path: Path, size: tuple[int, int] = (100, 100), color: tuple[int, int, int] = (255, 0, 0)) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", size, color=color)
        img.save(path)
        return path
    return _create


@pytest.fixture
def sample_dataset_dir(tmp_path: Path, create_dummy_image) -> Path:
    """Create a minimal valid dataset directory with spam and not_spam images."""
    dataset_dir = tmp_path / "dataset"
    spam_dir = dataset_dir / "spam"
    not_spam_dir = dataset_dir / "not_spam"

    for i in range(3):
        create_dummy_image(spam_dir / f"spam_{i}.jpg", color=(255, 0, 0))
    for i in range(5):
        create_dummy_image(not_spam_dir / f"clean_{i}.png", color=(0, 255, 0))

    return dataset_dir

