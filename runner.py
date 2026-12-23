"""The whole job: sign in, inventory the account, download every original, build albums, verify.

Everything the window needs arrives through control.emit(). Recovery from the failures seen in real
runs (stalled page, session expiry, filling disks, an unplugged or failing drive) happens here.
"""
import hashlib, os, shutil, sqlite3, sys, tempfile, time, datetime
from dataclasses import dataclass
from pathlib import Path
import control
from control import emit, DriveError, Stopped

BYTES_PER_PHOTO = 3_000_000       # planning figure; real archives average about 2.6 MB
MIN_FREE_MEDIA = 500_000_000
MIN_FREE_TEMP = 2_000_000_000
LAYOUT_ERRORS = ('Account totals', 'Sort control not found', 'Unexpected album list',
                 'Unrecognised thumbnail', 'Album order changed')

class AppError(Exception):
    """A problem to show the user in plain words. The run cannot continue."""

@dataclass
class Settings:
    user: str = ''
    password: str = ''
    folder: str = ''
    hide_browser: bool = True
    albums: bool = True
    protect: bool = False
    protect_albums: bool = False

def app_data():
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'PhotoboxArchiver'

def work_dir(folder):
    tag = hashlib.sha1(str(Path(folder).resolve()).lower().encode()).hexdigest()[:12]
    return app_data() / 'archives' / tag

def free(path):
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free

def drive_name(path):
    return Path(path).resolve().drive or str(path)

class Log:
    """Engine output goes to a log file so the window can stay uncluttered."""
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 5_000_000:
            path.replace(path.with_suffix('.old.txt'))
        self.f = path.open('a', encoding='utf8', buffering=1)
    def write(self, text):
        self.pending = getattr(self, 'pending', '') + text
        *lines, self.pending = self.pending.split('\n')
        stamp = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        for line in lines:
            if line.strip():
                self.f.write(f'{stamp} {line}\n')
        return len(text)
    def flush(self):
        self.f.flush()

def friendly(error):
    text = f'{type(error).__name__} {error}'
    table = (('Periodic page reload', 'Reloaded the page to free browser storage'),
             ('Downloads stalled', 'Photobox stopped answering download requests; reloading the page'),
             ('Execution context was destroyed', 'The page reloaded itself; carrying on'),
             ('Session expired', 'Photobox signed you out; signing in again'),
             ('Sign in again', 'Photobox signed you out; signing in again'),
             ('Target page, context or browser has been closed', 'The browser window was closed; reopening it'),
             ('ERR_NAME_NOT_RESOLVED', 'No internet connection; waiting'),
             ('ERR_INTERNET_DISCONNECTED', 'No internet connection; waiting'),
             ('Timeout', 'Photobox was slow to respond; trying again'))
    for marker, message in table:
        if marker in text:
            return message
    return f'Something unexpected happened ({type(error).__name__}); trying again'

def is_drive_error(error):
    """True for failures of the disk itself. Timeouts and sign-in errors are OSErrors too but carry no errno."""
    if isinstance(error, (DriveError, sqlite3.Error)):
        return True
    return isinstance(error, OSError) and error.errno is not None and not isinstance(error, ConnectionError)

def layout_problem(error):
    return any(m in f'{error}' for m in LAYOUT_ERRORS)

def probe_folder(folder):
    """Raise OSError unless the folder can be written to."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    probe = folder / '.photobox-probe'
    probe.write_bytes(b'ok')
    if probe.read_bytes() != b'ok':
        raise OSError('Read-back failed')
    probe.unlink()

def scope_of(db_path):
    try:
        con = sqlite3.connect(db_path)
        try:
            return con.execute('SELECT photos,albums FROM scope').fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None

def publish_database(a, folder):
    """Keep a copy of the inventory with the photos so the folder can be resumed or checked elsewhere."""
    meta = Path(folder) / '_metadata'
    meta.mkdir(parents=True, exist_ok=True)
    temp = meta / 'inventory.sqlite.part'
    target = sqlite3.connect(temp)
    try:
        a.db.backup(target)
    finally:
        target.close()
    os.replace(temp, meta / 'inventory.sqlite')

def guard_template():
    """The installation template that provisioning copies. Bundled in the packaged app; built by release.py otherwise."""
    base = Path(getattr(sys, '_MEIPASS', '')) / 'guard-template' if getattr(sys, 'frozen', False) else None
    for candidate in (base, Path(__file__).resolve().parent / 'dist' / 'guard-release' / 'template'):
        if candidate and (candidate / 'integrity.manifest').is_file():
            return candidate
    return None

def guard_config(include_albums):
    from guard.layout import Config
    return Config(include_albums=include_albums, workers=2)

def run_protection(folder, include_albums, say, deep_final=True):
    """Provision Archive Guard in `folder` (resuming if it was started) and return a summary dict."""
    from guard import provision, engine
    from guard.layout import Layout, Config
    template = guard_template()
    if template is None:
        raise AppError('The protection package is missing from this copy of the app.')
    layout = Layout(folder)
    config = None if layout.config_path.exists() else guard_config(include_albums)

    def progress(**info):
        control.point()
        emit('protect', **info)
    result = provision.provision(folder, template, config, progress=progress, cancel=control.stopped,
                                 log=lambda text: say(text.split(' ', 3)[-1] if text[:4].isdigit() else text),
                                 deep_final=deep_final)
    report = result['report']
    return dict(healthy=report.counts[engine.HEALTHY], issues=sum(v for k, v in report.counts.items() if k != engine.HEALTHY),
                original_bytes=report.original_bytes, protection_bytes=report.protection_bytes,
                clean=report.clean, text=report.text())

class ProtectJob:
    """Protect an archive that is already downloaded: no browser or account involved."""
    def __init__(self, folder, include_albums=False):
        self.folder = Path(folder)
        self.include_albums = include_albums
        self.work = work_dir(folder)

    def run(self):
        control.reset()
        self.work.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = Log(self.work / 'log.txt')
        try:
            emit('status', step=1, of=1, text='Protecting the photos')
            summary = run_protection(self.folder, self.include_albums, lambda t: emit('say', text=t))
            emit('protected', folder=str(self.folder), protection=summary)
        except Stopped:
            emit('stopped')
        except AppError as error:
            emit('failed', text=str(error))
        except Exception as error:
            import traceback
            print(traceback.format_exc())
            emit('failed', text=f'{friendly(error)}. Details are in the log: {self.work / "log.txt"}')

class Job:
    def __init__(self, settings):
        self.s = settings
        self.folder = Path(settings.folder)
        self.work = work_dir(settings.folder)
        self.login = (settings.user, settings.password) if settings.password else None
        self.page = None
        self.browser = None
        self.started_browser = False
        self.a = None
        self.published_at = 0
        self.expiry = None
        self.live = None

    # ---- small helpers -------------------------------------------------------------------------
    def say(self, text):
        emit('say', text=text)

    def status(self, step, text):
        emit('status', step=step, of=5 if self.s.protect else 4, text=text)

    def guard(self):
        """Runs every few seconds from the engine. Waits while a disk is nearly full."""
        pairs = ((self.folder, MIN_FREE_MEDIA), (tempfile.gettempdir(), MIN_FREE_TEMP),
                 (self.work, 100_000_000))
        warned = False
        while True:
            low = [p for p, minimum in pairs if free(p) < minimum]
            if not low:
                break
            if not warned:
                self.say(f'Paused: {drive_name(low[0])} is almost full. Free some space and the run will carry on')
                emit('warn', text=f'{drive_name(low[0])} is almost full. Free up some space and the run will continue.')
                warned = True
            if control.stopped():
                raise Stopped
            time.sleep(5)
        if warned:
            emit('warn', text='')
            self.say('Disk space is back; carrying on')
        if self.live:
            emit('live', **self.live.summary())
        if self.a and self.a.one('SELECT COUNT(*) FROM files')[0] >= self.published_at + 500:
            self.publish()

    def publish(self):
        try:
            publish_database(self.a, self.folder)
            self.published_at = self.a.one('SELECT COUNT(*) FROM files')[0]
        except (OSError, sqlite3.Error):
            pass

    def clear_cookie_banner(self, seconds=6):
        """The consent pop-up can appear a moment after the page loads and blocks every click."""
        import photobox
        for _ in range(seconds):
            if photobox.accept_cookies(self.page):
                return
            self.page.wait_for_timeout(1000)

    def show_browser(self):
        try:
            import browser
            browser.window(self.page, 'normal')
            self.page.bring_to_front()
        except Exception:
            pass

    def hide_browser(self):
        if self.s.hide_browser:
            try:
                import browser
                browser.window(self.page, 'hidden')
            except Exception:
                pass

    # ---- sign-in -------------------------------------------------------------------------------
    def sign_in(self, patient=False):
        import photobox, signin
        p = self.page
        deadline = time.monotonic() + (900 if patient else 90)
        asked = False
        while time.monotonic() < deadline:
            control.point()
            photobox.accept_cookies(p)
            if signin.signed_in(p):
                return
            if self.login and not asked:
                self.say('Signing in to Photobox')
                signin.sign_in(p, timeout=60, tick=photobox.accept_cookies, login=self.login)
                asked = True
                continue
            if not self.login or asked:
                if 'login.' not in p.url and 'myaccount' not in p.url:
                    p.goto(photobox.START, wait_until='domcontentloaded')
                if not getattr(self, '_prompted', False):
                    self.show_browser()
                    emit('warn', text='Please sign in to Photobox in the browser window. The app will carry on when you have.')
                    self.say('Waiting for you to sign in in the browser window')
                    self._prompted = True
            time.sleep(1)
        raise AppError('Sign-in did not complete. Check your email and password, then try again.')

    def ensure_signed_in(self):
        import photobox, signin
        p = self.page
        if not signin.signed_in(p):
            p.goto(photobox.START, wait_until='domcontentloaded')
            self._prompted = False
            self.sign_in(patient=True)
            emit('warn', text='')
            self.hide_browser()

    # ---- drive trouble -------------------------------------------------------------------------
    def wait_for_drive(self, reason):
        name = drive_name(self.folder)
        emit('drive', ok=False, text=f'{name} is not responding')
        emit('warn', text=f'The save folder on {name} is not responding. Check the cable or reconnect the drive. The app will resume by itself.')
        self.say(f'Drive problem on {name}: {str(reason)[:60]}. Waiting for it to come back')
        while True:
            try:
                probe_folder(self.folder)
                break
            except OSError:
                control.sleep(10)
        self.say('The drive answers again; re-checking the most recent files')
        checked, bad = self.a.verify_recent(300)
        removed = self.a.clean_temp()
        emit('drive', ok=True, text=f'{name} OK')
        emit('warn', text='')
        self.say(f'Re-checked {checked} files: {bad} damaged ones will be downloaded again'
                 + (f', {removed} half-written files removed' if removed else ''))

    # ---- stages --------------------------------------------------------------------------------
    def prepare(self):
        self.status(1, 'Checking the save folder')
        lock = self.folder / '_protection' / 'state' / 'operation.lock'
        if lock.exists():
            from guard.fsutil import OperationLock, Busy
            try:
                with OperationLock(lock, 'download'):
                    pass
            except Busy as error:
                raise AppError(f'Archive Guard is working on this folder ({error}). Wait for it to finish.')
        try:
            probe_folder(self.folder)
        except OSError as error:
            raise AppError(f'Cannot write to {self.folder}: {error}')
        freed = __import__('browser').clear_stale_staging()
        if freed:
            self.say(f'Cleared {freed / 1e9:.1f} GB of leftover temporary files')
        self.work.mkdir(parents=True, exist_ok=True)

    def open_browser(self):
        import browser, photobox
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        self.status(1, 'Opening the browser')
        self.started_browser = browser.start(photobox.START, hidden=self.s.hide_browser and bool(self.login))
        self.browser, self.page = browser.connect(self.pw, photobox.START)
        self.page.set_default_timeout(30000)
        if 'photobox' not in self.page.url and 'albelli' not in self.page.url:
            self.page.goto(photobox.START, wait_until='domcontentloaded')
        self.status(1, 'Signing in')
        self.sign_in(patient=not self.login)
        emit('warn', text='')
        self.clear_cookie_banner()
        self.hide_browser()

    def open_archive(self):
        import photobox
        from archive import Archive
        self.status(1, 'Reading your account')
        photos, albums = photobox.discover(self.page)
        photobox.configure(photos, albums)
        self.expiry = photobox.expiry(self.page)
        emit('account', photos=photos, albums=albums, expiry=self.expiry)
        need = photos * BYTES_PER_PHOTO
        have = free(self.folder)
        done_bytes = sum(f.stat().st_size for f in (self.folder / 'Photos').rglob('*') if f.is_file()) if (self.folder / 'Photos').exists() else 0
        if have + done_bytes < need * 0.9:
            raise AppError(f'Not enough space: about {need / 1e9:.0f} GB is needed and {drive_name(self.folder)} has '
                           f'{(have + done_bytes) / 1e9:.0f} GB. Choose another folder.')
        db = self.work / 'inventory.sqlite'
        meta = self.folder / '_metadata' / 'inventory.sqlite'
        if not db.exists() and meta.exists():
            shutil.copy2(meta, db)
            self.say('Resuming from the inventory saved with the photos')
        old = scope_of(db) if db.exists() else None
        if old and tuple(old) != (photos, albums):
            stamp = time.strftime('%Y%m%d-%H%M%S')
            db.replace(self.work / f'inventory.{old[0]}photos.{stamp}.sqlite')
            self.say(f'Your account changed ({old[0]} → {photos} photos). Starting a fresh inventory; '
                     'photos already saved are kept and are not saved twice')
        self.a = Archive(self.work, photos, albums, media=self.folder)

    def inventory(self):
        import photobox
        a, p = self.a, self.page
        try:
            a.check()
            return
        except ValueError:
            pass
        self.status(2, 'Listing your albums and photos')
        failures = last = 0
        layout = 0
        while True:
            try:
                photobox.ready(p)
                photobox.inventory(p, a)
                return
            except (Stopped, KeyboardInterrupt):
                raise
            except Exception as error:
                if is_drive_error(error):
                    self.wait_for_drive(error)
                    continue
                saved = a.one("SELECT COUNT(*) FROM items")[0]
                failures = 0 if saved > last else failures + 1
                last = saved
                layout = layout + 1 if layout_problem(error) else 0
                if layout >= 3:
                    raise AppError('Photobox\'s page does not look the way this app expects, so it cannot continue safely. '
                                   'The site may have changed.')
                if failures > 12:
                    raise AppError('Listing your photos keeps failing. Please try again later.')
                self.say(friendly(error))
                control.sleep(min(30 * (failures + 1), 300))
                p.goto(photobox.START, wait_until='domcontentloaded')
                self.ensure_signed_in()

    def start_protection(self, total):
        """Protect each photo as it arrives, in the gaps while the next one downloads."""
        if not self.s.protect or self.live:
            return
        from guard.live import LiveProtector
        template = guard_template()
        if template is None:
            raise AppError('The protection package is missing from this copy of the app.')
        self.say('Protection will be made as each photo arrives')
        self.live = LiveProtector(self.folder, template, guard_config(self.s.protect_albums), total=total,
                                  cancel=control.stopped, log=lambda text: self.say(text.split(' ', 3)[-1] if text[:4].isdigit() else text))
        self.live.start()
        self.a.on_saved = self.live.submit

    def stop_protection(self):
        live, self.live = self.live, None
        if self.a:
            self.a.on_saved = None
        return live.close() if live else None

    def download(self):
        import photobox
        a, p = self.a, self.page
        total = photobox.N
        self.status(3, 'Downloading original photos')
        placed = a.plan_layout()
        a.clean_temp()
        self.start_protection(total)
        emit('download', saved=a.one('SELECT COUNT(*) FROM files')[0], total=total, name='', skipped=0, session=0)
        stalls = 0
        have0 = a.one('SELECT COUNT(*) FROM files')[0]
        order = 'dateTaken/asc' if total - have0 < 500 else 'dateTaken/desc'
        layout = 0
        while a.one('SELECT COUNT(*) FROM files')[0] < total:
            have = a.one('SELECT COUNT(*) FROM files')[0]
            try:
                self.clear_cookie_banner(2)
                photobox.ready(p)
                done, skipped = photobox.transfer(p, a, total, order)
                now = a.one('SELECT COUNT(*) FROM files')[0]
                if now >= total:
                    break
                stalls = 0 if now > have else stalls + 1
                if stalls > 12:
                    raise AppError('Some photos could not be downloaded after many tries. See the log for details.')
                order = 'dateTaken/asc' if order == 'dateTaken/desc' else 'dateTaken/desc'
                self.say(f'Pass finished with {total - now} photos still to save; going round again')
                control.sleep(30 * stalls)
                p.goto(photobox.START, wait_until='domcontentloaded')
            except (Stopped, KeyboardInterrupt, AppError):
                raise
            except Exception as error:
                if is_drive_error(error):
                    self.wait_for_drive(error)
                    continue
                routine = 'Periodic page reload' in str(error)
                now = a.one('SELECT COUNT(*) FROM files')[0]
                stalls = 0 if now > have else stalls + 1
                layout = layout + 1 if layout_problem(error) else 0
                if layout >= 3:
                    raise AppError('Photobox\'s page does not look the way this app expects, so it cannot continue safely. '
                                   'The site may have changed.')
                if stalls > 12:
                    raise AppError('Downloads keep failing. Please try again later.')
                self.say(friendly(error))
                control.sleep(3 if routine else min(30 * max(stalls, 1), 300))
                try:
                    p.goto(photobox.START, wait_until='domcontentloaded')
                    self.ensure_signed_in()
                except (Stopped, KeyboardInterrupt):
                    raise
                except Exception:
                    pass

    def finish(self):
        a = self.a
        if self.s.albums:
            self.status(4, 'Building album folders')
            made, copied = a.link_albums()
            self.say(f'Album folders ready ({made} entries)')
        self.status(4, 'Checking every file')
        for attempt in range(3):
            try:
                count, distinct = a.audit()
                break
            except ValueError as error:
                if 'Missing file' not in str(error) or attempt == 2:
                    raise
                self.say('A file went missing during the final check; downloading it again')
                self.download()
        meta = self.folder / '_metadata'
        meta.mkdir(parents=True, exist_ok=True)
        shutil.copy2(a.root / 'manifest.sha256', meta / 'manifest.sha256')
        self.publish()
        size = sum(r[0] for r in a.db.execute('SELECT bytes FROM files'))
        summary = a.summary()
        protection = None
        if self.s.protect:
            live = self.stop_protection()
            self.status(5, 'Finishing the protection' if live else 'Protecting the photos')
            protection = run_protection(self.folder, self.s.protect_albums, self.say, deep_final=not live)
        emit('done', photos=count, distinct=distinct, albums=summary['albums'], bytes=size,
             folder=str(self.folder), protection=protection)

    # ---- entry point ---------------------------------------------------------------------------
    def run(self):
        control.reset()
        sys.stdout = sys.stderr = Log(self.work / 'log.txt')
        control.guard = self.guard
        try:
            self.prepare()
            self.open_browser()
            self.open_archive()
            self.inventory()
            self.download()
            self.finish()
        except Stopped:
            emit('stopped')
        except AppError as error:
            emit('failed', text=str(error))
        except Exception as error:
            import traceback
            print(traceback.format_exc())
            emit('failed', text=f'{friendly(error)}. Details are in the log: {self.work / "log.txt"}')
        finally:
            control.guard = None
            self.close()

    def close(self):
        import browser
        try:
            self.stop_protection()
        except Exception:
            pass
        try:
            if self.a:
                self.publish()
        except Exception:
            pass
        try:
            if self.browser and self.started_browser:
                browser.quit_browser(self.browser)
            if getattr(self, 'pw', None):
                self.pw.stop()
        except Exception:
            pass
