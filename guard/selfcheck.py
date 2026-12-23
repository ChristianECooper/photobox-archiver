"""`python -m guard.selfcheck <installation folder>`: exit 0 only if every file matches the integrity manifest."""
import sys
from . import install

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print('usage: python -m guard.selfcheck <installation folder>')
        return 2
    problems = install.verify(argv[0])
    for p in problems[:20]:
        print(p)
    if len(problems) > 20:
        print(f'... and {len(problems) - 20} more')
    return 1 if problems else 0

if __name__ == '__main__':
    sys.exit(main())
