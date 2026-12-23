import hashlib, json, os, re, shutil, sqlite3, time
from pathlib import Path
from io import BytesIO
from datetime import datetime, timezone
from PIL import Image

def digest(data):
    return hashlib.sha256(data).hexdigest()

def gate(value):
    if value != 'APPROVED-BULK':
        raise ValueError('Bulk approval required')

def safe(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',name).strip().rstrip('. ')

class Archive:
    def __init__(self,root,photos,albums,media=None):
        self.root=Path(root)
        self.media=Path(media) if media else self.root
        self.on_saved=None      # optional callback(relative path) after a photo is verified and recorded
        self.root.mkdir(parents=True,exist_ok=True)
        self.log=self.root/'events.jsonl'
        self.db=sqlite3.connect(self.root/'inventory.sqlite')
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS scope(id INTEGER PRIMARY KEY,photos,albums);
        CREATE TABLE IF NOT EXISTS lists(id TEXT PRIMARY KEY,label,expected);
        CREATE TABLE IF NOT EXISTS items(list_id,position,k,name,taken,PRIMARY KEY(list_id,position));
        CREATE INDEX IF NOT EXISTS by_key ON items(k);
        CREATE TABLE IF NOT EXISTS files(k TEXT PRIMARY KEY,sha,bytes,info,model,exif_date);
        CREATE TABLE IF NOT EXISTS failures(k TEXT PRIMARY KEY,reason);
        CREATE TABLE IF NOT EXISTS placement(k TEXT PRIMARY KEY,rel TEXT UNIQUE);
        """)
        self.db.execute('INSERT OR IGNORE INTO scope VALUES(1,?,?)',(photos,albums))
        self.db.commit()
        if self.one('SELECT photos,albums FROM scope')!=(photos,albums):
            raise ValueError('Scope changed')
        self.photos,self.albums=photos,albums

    def one(self,q,*args):
        return self.db.execute(q,args).fetchone()

    def record(self,scope,rows,label='',expected=None):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO lists VALUES(?,?,?)',
                            (scope,label,self.photos if expected is None else expected))
            self.db.execute('DELETE FROM items WHERE list_id=?',(scope,))
            self.db.executemany('INSERT INTO items VALUES(?,?,?,?,?)',
                                ((scope,n,*r) for n,r in enumerate(rows)))

    def check(self):
        if self.one('SELECT count(*) FROM lists')[0]!=self.albums+1:
            raise ValueError('Incomplete album list')
        if self.one("SELECT count(*),count(distinct k) FROM items WHERE list_id='timeline'")!=(self.photos,self.photos):
            raise ValueError('Incomplete or ambiguous timeline')
        if self.one("""SELECT id FROM lists LEFT JOIN items ON id=list_id
                     GROUP BY id HAVING count(k)!=expected OR count(distinct k)!=expected"""):
            raise ValueError('Membership count mismatch')
        if self.one("""SELECT 1 FROM items a LEFT JOIN items t ON t.list_id='timeline'
                    AND a.k=t.k AND a.name=t.name WHERE t.k IS NULL"""):
            raise ValueError('Unresolved album reference')

    def summary(self):
        return dict(zip(('photos','albums','memberships','empty_albums',
                         'outside_albums','repeated_names'),self.one("""
            SELECT (SELECT count(*) FROM items WHERE list_id='timeline'),
                   (SELECT count(*) FROM lists WHERE id!='timeline'),
                   (SELECT count(*) FROM items WHERE list_id!='timeline'),
                   (SELECT count(*) FROM lists WHERE id!='timeline' AND expected=0),
                   (SELECT count(*) FROM items t WHERE t.list_id='timeline'
                    AND NOT EXISTS (SELECT 1 FROM items a WHERE a.list_id!='timeline' AND a.k=t.k)),
                   (SELECT count(*) FROM (SELECT name FROM items WHERE list_id='timeline'
                                          GROUP BY name HAVING count(*)>1))
        """)))

    def path(self,k):
        row=self.one('SELECT rel FROM placement WHERE k=?',k)
        return self.media/row[0] if row else self.root/(digest(k.encode())+'.jpg')

    def plan_layout(self):
        """Give every timeline photo a Photos/<year>/<month>/<name> path. Existing placements never change."""
        taken={r[0].lower() for r in self.db.execute('SELECT rel FROM placement')}
        rows=[]
        for k,name,when in self.db.execute("SELECT k,name,taken FROM items WHERE list_id='timeline' ORDER BY position"):
            if self.one('SELECT 1 FROM placement WHERE k=?',k):
                continue
            try:
                day=datetime.strptime(re.match(r'Taken on (\d+ \w+ \d{4})',when).group(1),'%d %B %Y')
                folder=f'{day.year}/{day.month:02d} {day:%B}' if day.year>=1990 else 'Unknown date'
            except (AttributeError,ValueError):
                folder='Unknown date'
            stem,dot,ext=safe(name).rpartition('.')
            if not dot:
                stem,ext=ext,'jpg'
            rel=f'Photos/{folder}/{stem}.{ext}'
            if rel.lower() in taken:
                rel=f'Photos/{folder}/{stem}_{digest(k.encode())[:8]}.{ext}'
            taken.add(rel.lower())
            rows.append((k,rel))
        with self.db:
            self.db.executemany('INSERT INTO placement VALUES(?,?)',rows)
        return len(rows)

    def link_albums(self):
        """Make Albums/<name>/ folders of hardlinks (copies where links are unsupported) to downloaded photos."""
        made=copied=0
        used=set()
        for aid,label in self.db.execute("SELECT id,label FROM lists WHERE id!='timeline' ORDER BY id"):
            lines=label.split(chr(10))
            title=safe(lines[1] if len(lines)>2 else lines[0]) or aid
            if title.lower() in used:
                title=f'{title} ({aid})'
            used.add(title.lower())
            folder=self.media/'Albums'/title
            names=set()
            for k,in self.db.execute('SELECT DISTINCT k FROM items WHERE list_id=? ORDER BY position',(aid,)):
                source=self.path(k)
                if not source.exists():
                    continue
                name=source.name
                if name.lower() in names:
                    name=f'{source.stem}_{digest(k.encode())[:8]}{source.suffix}'
                names.add(name.lower())
                target=folder/name
                if target.exists():
                    continue
                folder.mkdir(parents=True,exist_ok=True)
                try:
                    os.link(source,target)
                except OSError:
                    shutil.copy2(source,target)
                    copied+=1
                made+=1
        return made,copied

    def valid(self,k):
        row=self.one('SELECT sha FROM files WHERE k=?',k)
        if not row or not self.path(k).exists():
            return False
        if digest(self.path(k).read_bytes())!=row[0]:
            raise ValueError('Local checksum mismatch')
        return True

    def put(self,k,data,info):
        target=self.path(k)
        sha=digest(data)
        saved=self.one('SELECT sha FROM files WHERE k=?',k)
        if (saved and saved[0]!=sha) or (target.exists() and target.read_bytes()!=data):
            raise ValueError('Conflicting bytes')
        if data.startswith(b'\xff\xd8') and b'\xff\xd9' not in data[-65536:]:
            raise ValueError('Invalid JPEG boundaries')
        try:
            Image.open(BytesIO(data)).load()
        except (OSError,SyntaxError) as error:
            raise ValueError('Undecodable image') from error
        with Image.open(BytesIO(data)) as im:
            im.load()
            turned=im.getexif().get(274,1) in (5,6,7,8)
            shown=f'{im.height}x{im.width}px' if turned else f'{im.width}x{im.height}px'
            if im.format not in ('JPEG','PNG','GIF','WEBP','TIFF','BMP','MPO'):
                raise ValueError('Unsupported image format')
            if shown not in info:
                info=[*info,f'file is {im.width}x{im.height}px']
            exif=im.getexif()
            model=str(exif.get(272,'')).rstrip(chr(0))
            taken=str(exif.get_ifd(34665).get(36867,''))
        if not target.exists():
            import tempfile
            target.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent,suffix='.part',delete=False) as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            temp=Path(f.name)
            if os.name=='nt':
                os.rename(temp,target)
            else:
                os.link(temp,target)
                temp.unlink()
        if digest(target.read_bytes())!=sha:
            raise ValueError('Write verification failed')
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?)',
                            (k,sha,len(data),json.dumps(info),model,taken))
            self.db.execute('DELETE FROM failures WHERE k=?',(k,))
        if self.on_saved:
            try:
                self.on_saved(target.relative_to(self.media).as_posix())
            except Exception:
                pass        # a listener (live protection) must never make a verified save fail

    def verify_recent(self,count=200):
        """Re-hash the most recently written files. Damaged or missing ones are forgotten so they download again."""
        rows=[]
        for k,sha,size in self.db.execute('SELECT k,sha,bytes FROM files'):
            try:
                rows.append((self.path(k).stat().st_mtime,k,sha,size))
            except OSError:
                rows.append((float('inf'),k,sha,size))
        rows.sort(reverse=True)
        bad=0
        for _,k,sha,size in rows[:count]:
            try:
                data=self.path(k).read_bytes()
                good=len(data)==size and digest(data)==sha
            except OSError:
                good=False
            if not good:
                bad+=1
                try:
                    # Never discard data: set the damaged file aside, outside any protected folder.
                    kept=self.media/'_quarantine'/time.strftime('%Y%m%d-%H%M%S')/self.path(k).relative_to(self.media)
                    kept.parent.mkdir(parents=True,exist_ok=True)
                    os.replace(self.path(k),kept)
                except OSError:
                    pass
                with self.db:
                    self.db.execute('DELETE FROM files WHERE k=?',(k,))
        return min(count,len(rows)),bad

    def clean_temp(self):
        """Remove half-written files left by an interrupted run."""
        removed=0
        for f in (self.media/'Photos').rglob('*.part') if (self.media/'Photos').exists() else ():
            try:
                f.unlink()
                removed+=1
            except OSError:
                pass
        return removed

    def event(self,k,status):
        with self.log.open('a',encoding='utf8') as f:
            print(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(),
                                  key=digest(k.encode()),status=status)),file=f)

    def retry(self,k,fn,sleep=time.sleep):
        for n in range(3):
            try:
                return fn()
            except Exception as e:
                self.event(k,type(e).__name__)
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO failures VALUES(?,?)',(k,type(e).__name__))
                if n==2 or isinstance(e,(ValueError,PermissionError)):
                    raise
                sleep(5*2**n)

    def audit(self):
        self.check()
        seen=set()
        count=0
        with (self.root/'manifest.partial').open('w',encoding='utf8') as f:
            for k, in self.db.execute("SELECT k FROM items WHERE list_id='timeline' ORDER BY k"):
                if not self.valid(k):
                    raise ValueError('Missing file')
                sha=self.one('SELECT sha FROM files WHERE k=?',k)[0]
                seen.add(sha)
                count+=1
                print(sha,self.path(k).relative_to(self.media).as_posix(),sep='  ',file=f)
        os.replace(self.root/'manifest.partial',self.root/'manifest.sha256')
        return count,len(seen)

