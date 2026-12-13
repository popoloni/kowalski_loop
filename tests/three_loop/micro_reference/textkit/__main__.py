import sys

from textkit import slugify, wrap


def main(argv):
    if argv and argv[0] == "slug":
        print(slugify(" ".join(argv[1:])))
        return 0
    if argv and argv[0] == "wrap":
        args, width = argv[1:], 40
        if args[:1] == ["--width"] and len(args) >= 3:
            width, args = int(args[1]), args[2:]
        name = args[0] if args else "-"
        try:
            text = sys.stdin.read() if name == "-" else open(name, encoding="utf-8").read()
        except OSError:
            print(f"textkit: cannot read {name}", file=sys.stderr)
            return 2
        for line in wrap(text, width):
            print(line)
        return 0
    print("usage: textkit slug TEXT... | wrap [--width N] FILE", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
