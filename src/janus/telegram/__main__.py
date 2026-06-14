import sys

try:
    from janus.telegram.bot import main
except ImportError as exc:
    print(
        f"Telegram dependencies missing ({exc}).\n"
        "Install them with: pip install 'janus-assistant[telegram]'",
        file=sys.stderr,
    )
    raise SystemExit(1)

if __name__ == "__main__":
    raise SystemExit(main())
