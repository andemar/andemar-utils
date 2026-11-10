import pytest
from spam_service.cli import main as cli_main
from spam_service.train import parse_args as parse_train_args
from spam_service.scan import parse_args as parse_scan_args
from spam_service.refine import parse_args as parse_refine_args


def test_cli_help(capsys):
    ret = cli_main(["--help"])
    assert ret == 0
    captured = capsys.readouterr()
    assert "Spam vs. Manga Binary Classifier CLI" in captured.out
    assert "refine" in captured.out


def test_train_arg_parsing():
    args = parse_train_args([
        "--data_dir", "./custom_dataset",
        "--epochs", "15",
        "--batch_size", "16",
        "--force_cpu",
    ])
    assert args.data_dir == "./custom_dataset"
    assert args.epochs == 15
    assert args.batch_size == 16
    assert args.force_cpu is True


def test_scan_arg_parsing():
    args = parse_scan_args([
        "--folder", "./test_folder",
        "--threshold", "0.75",
        "--move_spam",
        "--force_cpu",
    ])
    assert args.folder == "./test_folder"
    assert args.threshold == 0.75
    assert args.move_spam is True
    assert args.force_cpu is True


def test_cli_refine_arg_parsing():
    args = parse_refine_args([
        "--base_model", "./output/best_model.pt",
        "--data_dir", "./refine_data",
        "--epochs", "8",
        "--lr", "3e-5",
        "--force_cpu",
    ])
    assert args.base_model == "./output/best_model.pt"
    assert args.data_dir == "./refine_data"
    assert args.epochs == 8
    assert args.lr == 3e-5
    assert args.force_cpu is True

