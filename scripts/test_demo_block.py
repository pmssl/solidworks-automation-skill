"""Compatibility entry point for the native block demonstration. Safe to import."""

if __name__ == "__main__":
    from pathlib import Path
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.run_native_demo import main

    main()
