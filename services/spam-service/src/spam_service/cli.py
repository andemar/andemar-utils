"""
cli.py
------
Unified command-line interface entry point for spam-service.

Provides subcommands:
    spam-service train [options]
    spam-service scan  [options]
"""

import argparse
import sys
from typing import List, Optional

from spam_service.train import main as train_main
from spam_service.scan import main as scan_main


def main(argv: Optional[List[str]] = None) -> int:
    if argv is None:
        argv = sys.argv[1:]

    parser = argparse.ArgumentParser(
        prog="spam-service",
        description="Spam vs. Manga Binary Classifier CLI",
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Subcommand to execute")
    subparsers.add_parser("train", help="Train the classifier model")
    subparsers.add_parser("scan", help="Scan images for spam")

    if not argv or argv[0] in ("-h", "--help"):
        parser.print_help()
        return 0

    subcommand = argv[0]
    subargs = argv[1:]

    if subcommand == "train":
        return train_main(subargs)
    elif subcommand == "scan":
        return scan_main(subargs)
    else:
        parser.print_help()
        return 1


if __name__ == "__main__":
    sys.exit(main())

