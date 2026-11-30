"""Embed one bundled material asset without platform resource APIs."""
from pathlib import Path
import sys


def main() -> None:
    source, output = map(Path, sys.argv[1:])
    data = source.read_bytes()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="ascii", newline="\n") as stream:
        stream.write('static constexpr char kFlowingIcePng[] =\n')
        for offset in range(0, len(data), 64):
            stream.write('"' + ''.join(f'\\x{value:02x}' for value in data[offset:offset + 64]) + '"\n')
        stream.write(';\n')


if __name__ == "__main__":
    main()
