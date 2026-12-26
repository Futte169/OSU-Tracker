"""Deprecated wrapper: use scanner.py --profile overall instead."""

from scanner import main

if __name__ == "__main__":
    main(["--profile", "overall"])
