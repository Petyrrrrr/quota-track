"""Agent Usage: shows remaining Codex, Antigravity and Kimi Code quota.

macOS: menu bar app.  Windows: floating desktop widget.
Run with --probe to print the current quotas as JSON and exit.
"""
import argparse
import json
import sys

from providers import fetch_quotas


def probe():
    result = fetch_quotas()
    print(json.dumps(result, indent=2))
    return 1 if result["errors"] else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--probe", action="store_true", help="print quotas as JSON and exit")
    args = parser.parse_args()
    if args.probe:
        raise SystemExit(probe())
    if sys.platform == "darwin":
        from menu_bar import run_menu_bar
        run_menu_bar()
    elif sys.platform == "win32":
        from windows_widget import run_widget
        run_widget()
    else:
        raise SystemExit("Agent Usage supports macOS and Windows.")


if __name__ == "__main__":
    main()
