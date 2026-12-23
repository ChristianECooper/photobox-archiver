"""Command line for Archive Guard: encode, validate, recover, benchmark."""
import argparse, os, shutil, sys, time
from pathlib import Path
from . import __version__, engine
from .engine import Guard, Cancelled
from .fsutil import Busy, now_london
from .layout import Config, Layout

# Readable on light and dark terminals; red only ever means failure, and never magenta.
GREEN, YELLOW, RED, CYAN, DIM, RESET = '\033[32m', '\033[33m', '\033[31m', '\033[36m', '\033[2m', '\033[0m'

def enable_colour():
    if os.name == 'nt':
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            handle = kernel.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            kernel.GetConsoleMode(handle, ctypes.byref(mode))
            kernel.SetConsoleMode(handle, mode.value | 4)
        except Exception:
            return False
    return sys.stdout.isatty()

class Console:
    def __init__(self, colour):
        self.colour = colour
        self.started = time.monotonic()
        self.last = 0.0
        self.inline = False

    def paint(self, colour, text):
        return f'{colour}{text}{RESET}' if self.colour else text

    def say(self, text, colour=''):
        self.clear()
        print(f'{now_london()}  {self.paint(colour, text) if colour else text}', flush=True)

    def clear(self):
        if self.inline:
            sys.stdout.write('\r' + ' ' * (shutil.get_terminal_size().columns - 1) + '\r')
            self.inline = False

    @staticmethod
    def span(seconds):
        if seconds is None:
            return '--'
        seconds = int(seconds)
        h, rest = divmod(seconds, 3600)
        m, s = divmod(rest, 60)
        return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'

    def progress(self, **kw):
        now = time.monotonic()
        if now - self.last < 0.5 and kw.get('bytes_done') != kw.get('bytes_total'):
            return
        self.last = now
        width = shutil.get_terminal_size().columns - 1
        total = kw.get('bytes_total') or 0
        done = kw.get('bytes_done') or 0
        rate = kw.get('rate') or 0
        pct = f'{100 * done / total:5.1f}%' if total else '  --  '
        files = f'{kw["done"]}/{kw["total"]} files' if kw.get('total') else ''
        parts = [kw.get('stage', ''), pct, files,
                 f'{done / 1e9:.2f}/{total / 1e9:.2f} GB' if total else '',
                 f'{rate / 1e6:.1f} MB/s' if rate else '',
                 f'elapsed {self.span(now - self.started)}', f'left {self.span(kw.get("eta"))}',
                 f'warnings {kw.get("warnings", 0)}' if kw.get('warnings') else '',
                 f'protection {kw["overhead"] / 1e6:.0f} MB' if kw.get('overhead') else '',
                 kw.get('current', '')[-40:]]
        line = '  '.join(p for p in parts if p)[:width]
        sys.stdout.write('\r' + line.ljust(width))
        sys.stdout.flush()
        self.inline = True

def print_report(console, report, limit=40):
    console.clear()
    bad = report.counts
    console.say('Summary')
    order = [(engine.HEALTHY, 'healthy images', GREEN), (engine.UNPROTECTED, 'unprotected images', YELLOW),
             (engine.CORRUPTED, 'corrupted images', RED), (engine.MISSING, 'missing images', RED),
             (engine.RECOVERABLE, 'recoverable', GREEN), (engine.UNRECOVERABLE, 'UNRECOVERABLE', RED),
             (engine.PRE_EXISTING, 'already damaged when first recorded', YELLOW),
             (engine.PROTECTION_CORRUPTED, 'damaged protection data', YELLOW),
             (engine.PROTECTION_MISSING, 'missing protection data', YELLOW),
             (engine.UNTRUSTED, 'untrusted or inconsistent manifests', YELLOW),
             (engine.ORPHAN, 'orphaned protection data', YELLOW)]
    for key, label, colour in order:
        if bad[key]:
            print(f'    {console.paint(colour, f"{bad[key]:>7}")}  {label}')
    if report.original_bytes:
        print(f'    {report.original_bytes / 1e9:.2f} GB of images'
              + (f'; protection data {report.recovery_bytes / 1e9:.2f} GB written this run' if report.recovery_bytes else '')
              + (f'; {report.protection_bytes / 1e9:.2f} GB of recovery data on disk' if report.protection_bytes else ''))
    for item in report.items[:limit]:
        print(f'      {item.category}: {item.rel}  {item.detail}')
    if len(report.items) > limit:
        print(f'      ... and {len(report.items) - limit} more (see the log)')

def find_root(given):
    if given:
        return Path(given)
    here = Path(__file__).resolve()
    for parent in here.parents:                    # <root>/_protection/tools/<install>/app/guard/cli.py
        if parent.name == '_protection':
            return parent.parent
    return Path.cwd()

def main(argv=None):
    parser = argparse.ArgumentParser(prog='guard', description='Archive Guard: protect a photo archive.')
    parser.add_argument('command', choices=['encode', 'validate', 'recover', 'info', 'repair-tools', 'provision'])
    parser.add_argument('--root', help='Archive folder. Default: the archive this installation lives in.')
    parser.add_argument('--workers', type=int, help='Parallel workers (default from configuration).')
    parser.add_argument('--dry-run', action='store_true', help='Show what would happen; change nothing.')
    parser.add_argument('--deep', action='store_true', help='encode: re-read every image and compare with its baseline.')
    parser.add_argument('--quick', action='store_true', help='validate: compare sizes only, do not re-hash.')
    parser.add_argument('--yes', action='store_true', help='recover: do not ask before committing repairs.')
    parser.add_argument('--albums', action='store_true', help='Also protect the Albums folder.')
    parser.add_argument('--redundancy', type=float, help='PAR2 redundancy percent (first run only).')
    parser.add_argument('--limit', type=int, help='encode: stop after this many images.')
    parser.add_argument('--emergency-par2', help='provision: also keep this par2 executable as an optional repair tool.')
    parser.add_argument('--template', help='provision: a verified installation folder to copy for each installation.')
    args = parser.parse_args(argv)
    colour = enable_colour()
    console = Console(colour)
    root = find_root(args.root)
    if not root.is_dir():
        print(f'Archive folder not found: {root}')
        return 2
    layout = Layout(root)
    config = layout.config
    if args.workers:
        config.workers = args.workers
    if args.albums and not layout.config_path.exists():
        config.include_albums = True
    if args.redundancy and not layout.config_path.exists():
        config.redundancy = args.redundancy
    guard = Guard(root, config, progress=console.progress, log=None)
    console.say(f'Archive Guard {__version__}   archive: {root}', CYAN)
    try:
        if args.command == 'info':
            images = layout.images()
            total = sum(s for _, s in images)
            print(f'    {len(images)} images, {total / 1e9:.2f} GB; redundancy {config.redundancy}%, slice {config.slice_size} bytes')
            return 0
        if args.command == 'repair-tools':
            from . import install
            state, actions = install.repair_installations(layout.tools, apply=False)
            for name, s in state.items():
                status = 'healthy' if s['exists'] and not s['problems'] else ('missing' if not s['exists'] else 'DAMAGED')
                console.say(f'{name}: {status}' + (f' ({s["problems"][0]})' if s['problems'] and s['exists'] else ''),
                            GREEN if status == 'healthy' else RED)
            if not actions:
                console.say('All installations are healthy and identical.', GREEN)
                return 0
            for name, what in actions:
                console.say(f'{name}: {what}')
            if args.dry_run or not (args.yes or input('Apply these repairs? [y/N] ').strip().lower() == 'y'):
                return 1
            state, done = install.repair_installations(layout.tools, apply=True)
            after = install.survey(layout.tools)
            bad = [n for n, s in after.items() if not s['exists'] or s['problems']]
            console.say('Repaired.' if not bad else f'Still damaged: {", ".join(bad)}', GREEN if not bad else RED)
            return 0 if not bad else 1
        if args.command == 'provision':
            from . import provision
            if not args.template:
                print('provision needs --template <verified installation folder>')
                return 2
            result = provision.provision(root, args.template, config, progress=console.progress,
                                         log=lambda text: console.say(text), limit=args.limit,
                                         emergency_par2=args.emergency_par2)
            print_report(console, result['report'])
            return 0 if result['report'].clean else 1
        if args.command == 'encode':
            report = guard.encode(dry_run=args.dry_run, deep=args.deep, limit=args.limit)
            print_report(console, report)
            return 0 if not (report.counts[engine.CORRUPTED] or report.counts[engine.UNTRUSTED]) else 1
        if args.command == 'validate':
            report = guard.validate(deep=not args.quick)
            print_report(console, report)
            return 0 if report.clean else 1
        if args.command == 'recover':
            def confirm(plan):
                console.clear()
                for p in plan:
                    print(f'    {p["kind"]:<20} {p["rel"]}' + (f'  ({p["source"]})' if p.get('source') else ''))
                if args.yes:
                    return True
                return input('Commit these repairs? Damaged originals will be kept in quarantine. [y/N] ').strip().lower() == 'y'
            result = guard.recover(confirm=confirm, dry_run=args.dry_run)
            console.clear()
            for key in ('restored', 'rebuilt'):
                if result.get(key):
                    console.say(f'{len(result[key])} {key}', GREEN)
            for rel, why in result.get('failed', []):
                console.say(f'FAILED {rel}: {why}', RED)
            for rel in result.get('unrecoverable', []):
                console.say(f'Cannot recover {rel}: not enough valid recovery data and no identical copy', RED)
            if result.get('declined'):
                console.say('No changes were made.')
            return 1 if result.get('failed') or result.get('unrecoverable') else 0
    except Busy as error:
        console.say(f'Not started: {error}', YELLOW)
        return 2
    except Cancelled:
        console.say('Stopped. Run the same command again to resume.', YELLOW)
        return 2
    except KeyboardInterrupt:
        console.say('Interrupted. Run the same command again to resume.', YELLOW)
        return 2
    except OSError as error:
        console.say(f'Stopped: {error}', RED)
        return 2

if __name__ == '__main__':
    sys.exit(main())
