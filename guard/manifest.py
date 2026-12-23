"""Directory manifests: a plain-text, independently readable record of every protected file in one folder.

Format `photobox-guard-manifest 1` (UTF-8, LF line endings):

    #photobox-guard-manifest 1
    #directory Photos/2019/08 August
    #created 2026-12-22 14:03:11 GMT
    #columns sha256 size mtime_ns flag name
    <64 hex sha256> <size in bytes> <modified time, ns since 1970 UTC> <flag> <file name, to end of line>
    ...
    #entries <count>
    #manifest-sha256 <sha256 of every byte above this line>

Flags: `ok` (decoded cleanly when first recorded) or `undecodable` (already damaged when first recorded).
The last line lets a reader detect a damaged manifest without any other file. Established entries are never
replaced: adding files only appends entries, and a changed hash for a known name is refused.
"""
import hashlib
from dataclasses import dataclass, field

HEADER = 'photobox-guard-manifest 1'
FLAGS = ('ok', 'undecodable')

class ManifestError(Exception):
    pass

class BaselineConflict(ManifestError):
    """An attempt to replace an established checksum."""

@dataclass
class Entry:
    name: str
    size: int
    mtime_ns: int
    flag: str
    sha: str

@dataclass
class Manifest:
    directory: str
    created: str = ''
    entries: dict = field(default_factory=dict)
    trusted: bool = True
    problems: list = field(default_factory=list)

    def add(self, entry):
        old = self.entries.get(entry.name)
        if old is not None:
            if old.sha != entry.sha or old.size != entry.size:
                raise BaselineConflict(f'{entry.name}: refusing to replace an established checksum')
            return False
        self.entries[entry.name] = entry
        return True

def dumps(m):
    lines = [f'#{HEADER}', f'#directory {m.directory}', f'#created {m.created}',
             '#columns sha256 size mtime_ns flag name']
    for name in sorted(m.entries, key=str.lower):
        e = m.entries[name]
        lines.append(f'{e.sha} {e.size} {e.mtime_ns} {e.flag} {e.name}')
    lines.append(f'#entries {len(m.entries)}')
    body = ('\n'.join(lines) + '\n').encode('utf8')
    return body + f'#manifest-sha256 {hashlib.sha256(body).hexdigest()}\n'.encode('utf8')

def loads(data):
    """Parse manifest bytes. A damaged manifest is returned with trusted=False and a list of problems;
    lines that are individually well formed are still returned so a human can see them, but callers must not
    use an untrusted manifest as a baseline."""
    m = Manifest(directory='', trusted=True)
    try:
        text = data.decode('utf8')
    except UnicodeDecodeError:
        m.trusted = False
        m.problems.append('Not valid UTF-8')
        text = data.decode('utf8', 'replace')
    lines = text.split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    if not lines or lines[0] != f'#{HEADER}':
        m.trusted = False
        m.problems.append('Missing or unknown header')
    declared = None
    footer = None
    for n, line in enumerate(lines):
        if line.startswith('#directory '):
            m.directory = line[11:]
        elif line.startswith('#created '):
            m.created = line[9:]
        elif line.startswith('#entries '):
            declared = line[9:]
        elif line.startswith('#manifest-sha256 '):
            footer = (n, line[17:])
        elif line.startswith('#'):
            continue
        else:
            parts = line.split(' ', 4)
            if (len(parts) != 5 or len(parts[0]) != 64 or not parts[1].isdigit() or not parts[2].lstrip('-').isdigit()
                    or parts[3] not in FLAGS or not parts[4]):
                m.trusted = False
                m.problems.append(f'Line {n + 1} is malformed')
                continue
            if parts[4] in m.entries:
                m.trusted = False
                m.problems.append(f'Duplicate entry {parts[4]}')
                continue
            m.entries[parts[4]] = Entry(parts[4], int(parts[1]), int(parts[2]), parts[3], parts[0])
    if footer is None:
        m.trusted = False
        m.problems.append('Missing footer')
    else:
        position = len('\n'.join(lines[:footer[0]]).encode('utf8')) + 1
        if hashlib.sha256(data[:position]).hexdigest() != footer[1]:
            m.trusted = False
            m.problems.append('Footer checksum does not match')
    if declared is None or declared != str(len(m.entries)):
        m.trusted = False
        m.problems.append('Entry count does not match')
    return m

def sha256_of(data):
    return hashlib.sha256(data).hexdigest()

# ---------------------------------------------------------------------------------------------------------
# Archive-level master manifest
#
#     #photobox-guard-master 1
#     #created <timestamp>
#     D<TAB><directory manifest sha256><TAB><entries><TAB><created><TAB><directory>
#     F<TAB><sha256><TAB><size><TAB><mtime_ns><TAB><flag><TAB><relative path>
#     #directories <n>
#     #files <n>
#     #master-sha256 <sha256 of every byte above this line>
#
# It repeats every fact in every directory manifest, so a lost or damaged directory manifest can be rebuilt
# byte for byte from it. Several copies are kept in different places.

MASTER_HEADER = 'photobox-guard-master 1'

@dataclass
class Master:
    created: str = ''
    directories: dict = field(default_factory=dict)    # directory -> (manifest sha256, entries, created)
    files: dict = field(default_factory=dict)          # relative path -> Entry
    trusted: bool = True
    problems: list = field(default_factory=list)

def dumps_master(created, manifests):
    """`manifests` maps directory -> (Manifest, manifest sha256)."""
    lines = [f'#{MASTER_HEADER}', f'#created {created}']
    files = 0
    for directory in sorted(manifests, key=str.lower):
        m, sha = manifests[directory]
        lines.append(f'D\t{sha}\t{len(m.entries)}\t{m.created}\t{directory}')
    for directory in sorted(manifests, key=str.lower):
        m, _ = manifests[directory]
        for name in sorted(m.entries, key=str.lower):
            e = m.entries[name]
            rel = f'{directory}/{name}' if directory else name
            lines.append(f'F\t{e.sha}\t{e.size}\t{e.mtime_ns}\t{e.flag}\t{rel}')
            files += 1
    lines.append(f'#directories {len(manifests)}')
    lines.append(f'#files {files}')
    body = ('\n'.join(lines) + '\n').encode('utf8')
    return body + f'#master-sha256 {hashlib.sha256(body).hexdigest()}\n'.encode('utf8')

def loads_master(data):
    m = Master()
    try:
        text = data.decode('utf8')
    except UnicodeDecodeError:
        m.trusted = False
        m.problems.append('Not valid UTF-8')
        text = data.decode('utf8', 'replace')
    lines = text.split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    if not lines or lines[0] != f'#{MASTER_HEADER}':
        m.trusted = False
        m.problems.append('Missing or unknown header')
    footer = None
    counts = {}
    for n, line in enumerate(lines):
        if line.startswith('#created '):
            m.created = line[9:]
        elif line.startswith('#master-sha256 '):
            footer = (n, line[15:])
        elif line.startswith('#directories ') or line.startswith('#files '):
            key, _, value = line[1:].partition(' ')
            counts[key] = value
        elif line.startswith('#'):
            continue
        elif line.startswith('D\t'):
            parts = line.split('\t', 4)
            if len(parts) != 5 or len(parts[1]) != 64 or not parts[2].isdigit():
                m.trusted = False
                m.problems.append(f'Line {n + 1} is malformed')
                continue
            m.directories[parts[4]] = (parts[1], int(parts[2]), parts[3])
        elif line.startswith('F\t'):
            parts = line.split('\t', 5)
            if (len(parts) != 6 or len(parts[1]) != 64 or not parts[2].isdigit() or parts[4] not in FLAGS):
                m.trusted = False
                m.problems.append(f'Line {n + 1} is malformed')
                continue
            m.files[parts[5]] = Entry(parts[5].rpartition('/')[2], int(parts[2]), int(parts[3]), parts[4], parts[1])
        else:
            m.trusted = False
            m.problems.append(f'Line {n + 1} is not recognised')
    if footer is None:
        m.trusted = False
        m.problems.append('Missing footer')
    else:
        position = len('\n'.join(lines[:footer[0]]).encode('utf8')) + 1
        if hashlib.sha256(data[:position]).hexdigest() != footer[1]:
            m.trusted = False
            m.problems.append('Footer checksum does not match')
    if counts.get('directories') != str(len(m.directories)) or counts.get('files') != str(len(m.files)):
        m.trusted = False
        m.problems.append('Counts do not match')
    return m

def manifest_from_master(master, directory):
    """Rebuild one directory manifest from a trusted master. Its dumps() equals the original bytes."""
    sha, count, created = master.directories[directory]
    m = Manifest(directory=directory, created=created)
    prefix = f'{directory}/' if directory else ''
    for rel, e in master.files.items():
        if rel.startswith(prefix) and '/' not in rel[len(prefix):]:
            m.entries[e.name] = e
    return m
