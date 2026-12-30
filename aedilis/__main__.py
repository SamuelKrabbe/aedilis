import sys


def main():
    if len(sys.argv) > 1:
        from .cli import main as command_line
        return command_line(sys.argv[1:])
    try:
        from .ui.app import main as window
    except (ImportError, ValueError) as error:
        print(f"The window needs GTK 4, libadwaita 1.7 and their Python bindings: {error}\nThese still work: aedilis --help", file=sys.stderr)
        return 2
    return window()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
