"""Photobox Archiver: a small window that saves every original photo from a Photobox account."""
import collections, json, os, queue, sys, threading, time, tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import control, runner

TITLE = 'Photobox Archiver'
NOTICE = ('This app downloads the original photos from your own Photobox account to a folder on your computer.\n\n'
          'Use it only with an account you are entitled to use. Photobox\'s terms of use still apply, and the site '
          'may change at any time, which can stop this app working.\n\n'
          'Your password is used only to fill in the Photobox sign-in page. It is not saved unless you ask.')

ALBUMS_TIP = ('Why this is off by default\n\n'
              'The album folders only hold extra copies of photos that are already in Photos, so protecting Photos '
              'already protects every photo you own.\n\n'
              'On NTFS drives an album entry is a hard link to the very same file, so there is nothing extra to protect. '
              'On other drives (exFAT, FAT32) there are no hard links, so each album entry is a separate full copy. '
              'Protecting those copies as well adds recovery data and time, and no additional photo is protected; '
              'a damaged album copy can simply be rebuilt from Photos.\n\n'
              'Turn it on only if you want the album folders protected independently.')

class ToolTip:
    """A small pop-up shown while the pointer is over a widget (or focus is on it)."""
    def __init__(self, widget, text, wrap=380):
        self.widget, self.text, self.wrap, self.tip = widget, text, wrap, None
        widget.bind('<Enter>', self.show, add='+')
        widget.bind('<Leave>', self.hide, add='+')
        widget.bind('<FocusIn>', self.show, add='+')
        widget.bind('<FocusOut>', self.hide, add='+')

    def show(self, _event=None):
        if self.tip:
            return
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self.tip.wm_geometry(f'+{x}+{y}')
        tk.Label(self.tip, text=self.text, justify='left', wraplength=self.wrap, background='#ffffe1',
                 relief='solid', borderwidth=1, padx=8, pady=6).pack()

    def hide(self, _event=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None

def settings_path():
    return runner.app_data() / 'settings.json'

def load_settings():
    try:
        return json.loads(settings_path().read_text(encoding='utf8'))
    except (OSError, ValueError):
        return {}

def save_settings(data):
    try:
        settings_path().parent.mkdir(parents=True, exist_ok=True)
        settings_path().write_text(json.dumps(data), encoding='utf8')
    except OSError:
        pass

def filesystem(path):
    """Name of the file system holding path, e.g. NTFS or exFAT."""
    try:
        import ctypes
        probe = Path(path)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        root = probe.resolve().anchor
        name = ctypes.create_unicode_buffer(32)
        if ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, 32):
            return name.value
    except Exception:
        pass
    return ''

def size_text(n):
    return f'{n / 1e9:.1f} GB' if n >= 1e9 else f'{n / 1e6:.0f} MB'

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(TITLE)
        self.minsize(620, 520)
        self.settings = load_settings()
        self.events = queue.Queue()
        self.thread = None
        self.job = None
        self.samples = collections.deque()
        self.account = None
        self.total = 0
        self.saved = 0
        self.running = False
        style = ttk.Style(self)
        if 'vista' in style.theme_names():
            style.theme_use('vista')
        style.configure('Title.TLabel', font=('Segoe UI', 15, 'bold'))
        style.configure('Big.TLabel', font=('Segoe UI', 11, 'bold'))
        style.configure('Warn.TLabel', foreground='#b00020')
        style.configure('Note.TLabel', foreground='#555555')
        self.container = ttk.Frame(self, padding=18)
        self.container.pack(fill='both', expand=True)
        self.screens = {}
        self.build_setup()
        self.build_progress()
        self.build_finished()
        self.show('setup')
        self.protocol('WM_DELETE_WINDOW', self.on_close)
        self.after(200, self.poll)

    def show(self, name):
        for key, frame in self.screens.items():
            frame.pack_forget()
        self.screens[name].pack(fill='both', expand=True)

    # ---- setup screen --------------------------------------------------------------------------
    def build_setup(self):
        f = ttk.Frame(self.container)
        self.screens['setup'] = f
        ttk.Label(f, text='Photobox Archiver', style='Title.TLabel').pack(anchor='w')
        ttk.Label(f, text='Save every original photo from your Photobox account to a folder you choose.',
                  style='Note.TLabel').pack(anchor='w', pady=(0, 14))
        form = ttk.Frame(f)
        form.pack(fill='x')
        form.columnconfigure(1, weight=1)
        self.user = tk.StringVar(value=self.settings.get('user', ''))
        self.password = tk.StringVar()
        self.by_hand = tk.BooleanVar(value=False)
        self.folder = tk.StringVar(value=self.settings.get('folder', ''))
        self.hide = tk.BooleanVar(value=self.settings.get('hide', True))
        self.albums = tk.BooleanVar(value=self.settings.get('albums', True))
        self.protect = tk.BooleanVar(value=self.settings.get('protect', False))
        self.protect_albums = tk.BooleanVar(value=self.settings.get('protect_albums', False))
        ttk.Label(form, text='Photobox email').grid(row=0, column=0, sticky='w', pady=4)
        ttk.Entry(form, textvariable=self.user).grid(row=0, column=1, columnspan=2, sticky='ew', pady=4)
        ttk.Label(form, text='Password').grid(row=1, column=0, sticky='w', pady=4)
        self.password_entry = ttk.Entry(form, textvariable=self.password, show='•')
        self.password_entry.grid(row=1, column=1, columnspan=2, sticky='ew', pady=4)
        ttk.Checkbutton(form, text="I'll type it in the browser instead", variable=self.by_hand,
                        command=self.refresh_password).grid(row=2, column=1, columnspan=2, sticky='w')
        ttk.Label(form, text='Save to').grid(row=3, column=0, sticky='w', pady=(14, 4))
        ttk.Entry(form, textvariable=self.folder).grid(row=3, column=1, sticky='ew', pady=(14, 4))
        ttk.Button(form, text='Browse…', command=self.browse).grid(row=3, column=2, padx=(6, 0), pady=(14, 4))
        self.space = ttk.Label(form, text='', style='Note.TLabel', wraplength=520, justify='left')
        self.space.grid(row=4, column=1, columnspan=2, sticky='w')
        self.folder.trace_add('write', lambda *_: self.refresh_space())
        ttk.Separator(f).pack(fill='x', pady=14)
        ttk.Checkbutton(f, text='Keep the browser out of the way, to avoid focus stealing while you work on other things (never minimise it)',
                        variable=self.hide).pack(anchor='w')
        ttk.Checkbutton(f, text='Also make a folder for each album', variable=self.albums).pack(anchor='w')
        ttk.Checkbutton(f, text='Protect the photos as they download (recovery data, integrity checks and repair tools)',
                        variable=self.protect, command=self.refresh_protect).pack(anchor='w', pady=(6, 0))
        albums_row = ttk.Frame(f)
        albums_row.pack(anchor='w', padx=(22, 0))
        self.protect_albums_box = ttk.Checkbutton(albums_row, text='Include the album folders in the protection (not normally needed)',
                                                  variable=self.protect_albums)
        self.protect_albums_box.pack(side='left')
        self.albums_info = ttk.Label(albums_row, text=' \u24d8 ', foreground='#1a5fb4', cursor='question_arrow',
                                     font=('Segoe UI', 11, 'bold'), takefocus=True)
        self.albums_info.pack(side='left')
        self.albums_tip = ToolTip(self.albums_info, ALBUMS_TIP)
        self.problem = ttk.Label(f, text='', style='Warn.TLabel', wraplength=560, justify='left')
        self.problem.pack(anchor='w', pady=(12, 0))
        buttons = ttk.Frame(f)
        buttons.pack(fill='x', side='bottom')
        ttk.Button(buttons, text='Verify a backup…', command=self.verify_backup).pack(side='left')
        ttk.Button(buttons, text='Protect an existing archive…', command=self.protect_existing).pack(side='left', padx=6)
        ttk.Button(buttons, text='Start archiving', command=self.start).pack(side='right')
        self.refresh_password()
        self.refresh_space()
        self.refresh_protect()

    def refresh_protect(self):
        self.protect_albums_box.configure(state='normal' if self.protect.get() else 'disabled')

    def refresh_password(self):
        self.password_entry.configure(state='disabled' if self.by_hand.get() else 'normal')

    def refresh_space(self):
        path = self.folder.get().strip()
        if not path:
            self.space.configure(text='Choose a folder with plenty of room. Photos usually need about 3 MB each.')
            return
        try:
            kind = filesystem(path)
            text = f'{size_text(runner.free(path))} free on {runner.drive_name(path)}' + (f' ({kind})' if kind else '')
            if 'onedrive' in path.lower():
                text += '. This folder is inside OneDrive, which will try to upload every photo; a plain folder is better.'
            self.space.configure(text=text)
        except OSError:
            self.space.configure(text='This location is not available.')

    def browse(self):
        chosen = filedialog.askdirectory(title='Choose where to save the photos', mustexist=False)
        if chosen:
            self.folder.set(os.path.normpath(chosen))

    def start(self):
        user, folder = self.user.get().strip(), self.folder.get().strip()
        problems = []
        if not user:
            problems.append('Enter your Photobox email.')
        if not self.by_hand.get() and not self.password.get():
            problems.append('Enter your password, or tick the box to type it in the browser.')
        if not folder or not Path(folder).is_absolute():
            problems.append('Choose a folder to save the photos in.')
        if problems:
            self.problem.configure(text='  '.join(problems))
            return
        self.problem.configure(text='')
        if not self.settings.get('accepted'):
            if not messagebox.askokcancel(TITLE, NOTICE + '\n\nContinue?'):
                return
            self.settings['accepted'] = True
        self.settings.update(user=user, folder=folder, hide=self.hide.get(), albums=self.albums.get(),
                             protect=self.protect.get(), protect_albums=self.protect_albums.get())
        save_settings(self.settings)
        settings = runner.Settings(user=user, password='' if self.by_hand.get() else self.password.get(),
                                   folder=folder, hide_browser=self.hide.get(), albums=self.albums.get(),
                                   protect=self.protect.get(), protect_albums=self.protect_albums.get())
        self.password.set('')
        self.begin(settings)

    # ---- progress screen -----------------------------------------------------------------------
    def build_progress(self):
        f = ttk.Frame(self.container)
        self.screens['progress'] = f
        self.step = ttk.Label(f, text='', style='Title.TLabel')
        self.step.pack(anchor='w')
        self.banner = ttk.Label(f, text='', style='Warn.TLabel', wraplength=560, justify='left')
        self.banner.pack(anchor='w', pady=(4, 0))
        self.expiry_label = ttk.Label(f, text='', style='Note.TLabel', wraplength=560, justify='left')
        self.expiry_label.pack(anchor='w')
        self.bar = ttk.Progressbar(f, maximum=100, mode='indeterminate')
        self.bar.pack(fill='x', pady=(12, 4))
        self.count = ttk.Label(f, text='', style='Big.TLabel')
        self.count.pack(anchor='w')
        self.rate = ttk.Label(f, text='', style='Note.TLabel')
        self.rate.pack(anchor='w')
        self.now = ttk.Label(f, text='', style='Note.TLabel')
        self.now.pack(anchor='w')
        self.live = ttk.Label(f, text='', style='Note.TLabel')
        self.live.pack(anchor='w')
        self.drive = ttk.Label(f, text='', style='Note.TLabel')
        self.drive.pack(anchor='w', pady=(0, 8))
        ttk.Label(f, text='Activity').pack(anchor='w')
        box = ttk.Frame(f)
        box.pack(fill='both', expand=True)
        self.activity = tk.Text(box, height=9, wrap='word', state='disabled', relief='solid', borderwidth=1,
                                font=('Segoe UI', 9))
        scroll = ttk.Scrollbar(box, command=self.activity.yview)
        self.activity.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.activity.pack(side='left', fill='both', expand=True)
        buttons = ttk.Frame(f)
        buttons.pack(fill='x', pady=(10, 0))
        self.pause_button = ttk.Button(buttons, text='Pause', command=self.toggle_pause)
        self.pause_button.pack(side='left')
        ttk.Button(buttons, text='Open folder', command=self.open_folder).pack(side='left', padx=6)
        ttk.Button(buttons, text='Show browser', command=self.show_browser).pack(side='left')
        ttk.Button(buttons, text='Stop', command=self.stop).pack(side='right')

    def begin(self, settings):
        self.begin_job(runner.Job(settings))

    def protect_existing(self):
        folder = filedialog.askdirectory(title='Choose the archive folder to protect (the one that holds Photos)')
        if not folder:
            return
        if not self.settings.get('accepted'):
            if not messagebox.askokcancel(TITLE, NOTICE + '\n\nContinue?'):
                return
            self.settings['accepted'] = True
            save_settings(self.settings)
        albums = messagebox.askyesnocancel(TITLE, 'Also protect the Albums folder?\n\nAlbums are copies of photos already in Photos. '
                                           'Leaving them out saves space; they are still used to repair photos if needed.')
        if albums is None:
            return
        self.begin_job(runner.ProtectJob(folder, include_albums=albums))

    def begin_job(self, job):
        self.job = job
        self.samples.clear()
        self.saved = self.total = 0
        self.step.configure(text='Starting…')
        self.banner.configure(text='')
        self.expiry_label.configure(text='')
        self.count.configure(text='')
        self.rate.configure(text='')
        self.now.configure(text='')
        self.live.configure(text='')
        self.drive.configure(text='')
        self.bar.configure(mode='indeterminate')
        self.bar.start(12)
        self.activity.configure(state='normal')
        self.activity.delete('1.0', 'end')
        self.activity.configure(state='disabled')
        self.pause_button.configure(text='Pause')
        control.hook = lambda kind, **info: self.events.put((kind, info))
        self.running = True
        self.thread = threading.Thread(target=self.job.run, daemon=True)
        self.thread.start()
        self.show('progress')

    def log(self, text):
        self.activity.configure(state='normal')
        self.activity.insert('end', f'{time.strftime("%H:%M")}  {text}\n')
        self.activity.see('end')
        self.activity.configure(state='disabled')

    def determinate(self, done, total):
        if str(self.bar.cget('mode')) != 'determinate':
            self.bar.stop()
            self.bar.configure(mode='determinate')
        self.bar.configure(maximum=max(total, 1), value=done)

    def poll(self):
        try:
            while True:
                kind, info = self.events.get_nowait()
                self.handle(kind, info)
        except queue.Empty:
            pass
        self.after(200, self.poll)

    def handle(self, kind, info):
        if kind == 'status':
            self.step.configure(text=f'Step {info["step"]} of {info["of"]}: {info["text"]}')
        elif kind == 'say':
            self.log(info['text'])
        elif kind == 'warn':
            self.banner.configure(text=info['text'])
        elif kind == 'drive':
            self.drive.configure(text=f'Drive: {info["text"]}')
        elif kind == 'account':
            self.total = info['photos']
            if info.get('expiry'):
                self.expiry_label.configure(
                    text=f'Your Photobox account expires on {info["expiry"]}. Finish and back up your photos before then.')
            self.log(f'Found {info["photos"]:,} photos and {info["albums"]} albums')
        elif kind in ('inventory', 'timeline'):
            word = 'albums' if kind == 'inventory' else 'photos'
            self.determinate(info['done'], info['total'])
            self.count.configure(text=f'Listed {info["done"]:,} of {info["total"]:,} {word}')
        elif kind == 'download':
            self.saved, self.total = info['saved'], info['total']
            self.determinate(self.saved, self.total)
            self.count.configure(text=f'{self.saved:,} of {self.total:,} saved ({100 * self.saved // max(self.total, 1)}%)')
            skipped = f'    Skipped (will retry): {info["skipped"]}' if info['skipped'] else ''
            if info['name']:
                self.now.configure(text=f'Now: {info["name"]}{skipped}')
            self.update_rate()
        elif kind == 'live':
            self.live.configure(text=f'Protection: {info["protected"]:,} photos protected so far'
                                     + (f'  ({info["deferred"]} left for the final pass)' if info.get('deferred') else ''))
        elif kind == 'protect':
            done, total = info.get('bytes_done') or 0, info.get('bytes_total') or 0
            self.determinate(done, total)
            self.count.configure(text=f'{info.get("stage", "Protecting")}: {done / 1e9:.1f} of {total / 1e9:.1f} GB'
                                      f' ({100 * done // max(total, 1)}%)')
            rate = info.get('rate') or 0
            eta = info.get('eta')
            self.rate.configure(text=f'{rate / 1e6:.0f} MB/s' + (f'    About {int(eta // 60)} min left' if eta else ''))
            self.now.configure(text=f'Now: {info.get("current", "")}')
        elif kind in ('done', 'failed', 'stopped', 'protected'):
            self.running = False
            self.finish(kind, info)

    def update_rate(self):
        now = time.monotonic()
        self.samples.append((now, self.saved))
        while self.samples and now - self.samples[0][0] > 600:
            self.samples.popleft()
        if len(self.samples) > 3:
            t0, s0 = self.samples[0]
            if now - t0 > 30 and self.saved > s0:
                per_min = (self.saved - s0) / ((now - t0) / 60)
                left = (self.total - self.saved) / per_min
                eta = f'{int(left // 60)} h {int(left % 60)} min' if left >= 60 else f'{int(left)} min'
                self.rate.configure(text=f'Speed {per_min:.0f} photos/min    About {eta} left')

    def toggle_pause(self):
        if control.paused():
            control.set_paused(False)
            self.pause_button.configure(text='Pause')
            self.log('Resumed')
        else:
            control.set_paused(True)
            self.pause_button.configure(text='Resume')
            self.log('Paused')

    def stop(self):
        if self.running and messagebox.askyesno(TITLE, 'Stop archiving? You can start again later and it will carry on where it left off.'):
            control.request_stop()
            self.log('Stopping…')

    def show_browser(self):
        if self.job and hasattr(self.job, 'show_browser'):
            control.call_on_worker(self.job.show_browser)

    def open_folder(self):
        folder = self.job.folder if self.job else self.folder.get()
        if folder and Path(folder).exists():
            os.startfile(folder)

    # ---- finished screen -----------------------------------------------------------------------
    def build_finished(self):
        f = ttk.Frame(self.container)
        self.screens['finished'] = f
        self.result_title = ttk.Label(f, text='', style='Title.TLabel', wraplength=560, justify='left')
        self.result_title.pack(anchor='w')
        self.result_text = ttk.Label(f, text='', wraplength=560, justify='left')
        self.result_text.pack(anchor='w', pady=12)
        buttons = ttk.Frame(f)
        buttons.pack(anchor='w')
        ttk.Button(buttons, text='Open folder', command=self.open_folder).pack(side='left')
        ttk.Button(buttons, text='Verify a backup…', command=self.verify_backup).pack(side='left', padx=6)
        ttk.Button(buttons, text='Back', command=lambda: self.show('setup')).pack(side='left')

    def protection_text(self, p):
        if not p:
            return ''
        line = f'\n\nProtection: {p["healthy"]:,} images protected and verified'
        if p['issues']:
            line += f'; {p["issues"]} items need attention (run validate.bat for details)'
        return line + '. Use validate.bat in the folder at any time, and keep an independent backup too: protection stored on the same drive cannot help if the drive fails.'

    def finish(self, kind, info):
        self.bar.stop()
        if kind == 'protected':
            self.result_title.configure(text='Protection complete' if info['protection']['clean'] else 'Protection finished with items to check')
            self.result_text.configure(text=f'{info["folder"]}' + self.protection_text(info['protection']))
            self.show('finished')
            return
        if kind == 'done':
            self.result_title.configure(text=f'All {info["photos"]:,} photos saved and verified')
            self.result_text.configure(text=(
                f'{size_text(info["bytes"])} in {info["folder"]}\n\n'
                f'{info["albums"]} albums were found.\n'
                'Every file was read back and checked. _metadata\\manifest.sha256 lists each photo\'s fingerprint so '
                'you can check a backup on another drive or in the cloud with "Verify a backup".\n\n'
                'Keep the _metadata folder with the photos.' + self.protection_text(info.get('protection'))))
        elif kind == 'stopped':
            self.result_title.configure(text='Stopped')
            self.result_text.configure(text=f'{self.saved:,} of {self.total:,} photos are saved. '
                                            'Start again with the same folder to carry on.')
        else:
            self.result_title.configure(text='Could not finish')
            self.result_text.configure(text=info['text'] + f'\n\n{self.saved:,} of {self.total:,} photos are saved. '
                                                            'Start again with the same folder to carry on.')
        self.show('finished')

    # ---- backup verification -------------------------------------------------------------------
    def verify_backup(self):
        import verify
        folder = filedialog.askdirectory(title='Choose the copy to check (the folder that holds Photos and _metadata)')
        if not folder:
            return
        if not verify.find_manifest(folder):
            messagebox.showerror(TITLE, 'That folder has no _metadata\\manifest.sha256, so it cannot be checked.')
            return
        win = tk.Toplevel(self)
        win.title('Verifying backup')
        win.geometry('420x120')
        label = ttk.Label(win, text='Checking…')
        label.pack(pady=(18, 6))
        bar = ttk.Progressbar(win, maximum=100)
        bar.pack(fill='x', padx=18)
        state = {'cancel': False}
        ttk.Button(win, text='Cancel', command=lambda: state.update(cancel=True)).pack(pady=8)
        progress = queue.Queue()

        def work():
            try:
                progress.put(('result', verify.verify(folder, lambda d, t: progress.put(('p', (d, t))),
                                                      lambda: state['cancel'])))
            except Exception as error:
                progress.put(('error', str(error)))
        threading.Thread(target=work, daemon=True).start()

        def check():
            try:
                while True:
                    kind, value = progress.get_nowait()
                    if kind == 'p':
                        bar.configure(maximum=max(value[1], 1), value=value[0])
                        label.configure(text=f'Checked {value[0]:,} of {value[1]:,} files')
                    else:
                        win.destroy()
                        if kind == 'error':
                            messagebox.showerror(TITLE, value)
                        else:
                            total, missing, damaged = value
                            if state['cancel']:
                                messagebox.showinfo(TITLE, 'Check cancelled.')
                            elif not missing and not damaged:
                                messagebox.showinfo(TITLE, f'All {total:,} files match. This copy is complete.')
                            else:
                                report = Path(folder) / 'verify-report.txt'
                                try:
                                    report.write_text('Missing:\n' + '\n'.join(missing) + '\n\nDamaged:\n' + '\n'.join(damaged),
                                                      encoding='utf8')
                                    where = f'\n\nThe list is in {report}'
                                except OSError:
                                    where = ''
                                messagebox.showwarning(TITLE, f'{len(missing):,} files are missing and {len(damaged):,} are '
                                                              f'damaged out of {total:,}.{where}')
                        return
            except queue.Empty:
                pass
            win.after(200, check)
        check()

    def on_close(self):
        if self.running:
            if not messagebox.askyesno(TITLE, 'Archiving is still running. Stop and close?'):
                return
            control.request_stop()
            if self.thread:
                self.thread.join(timeout=20)
        self.destroy()

def selftest(report):
    """Check the packaged app without showing a window: Tk, Pillow, the Playwright driver and a browser."""
    lines = []
    try:
        window = App()
        window.withdraw()
        window.destroy()
        lines.append('window ok')
        import PIL.Image
        lines.append('pillow ok')
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        pw.stop()
        lines.append('playwright driver ok')
        import browser
        lines.append(f'browser {browser.find_browser()}')
        from guard import par2, install
        blob, info = par2.build_bytes(b'selftest data' * 1000, 't.bin')
        assert par2.check(par2.parse(blob), b'selftest data' * 1000).status == 'ok'
        lines.append('guard engine ok')
        import tempfile, shutil
        from guard.engine import Guard, HEALTHY
        from guard.layout import Config
        scratch = Path(tempfile.mkdtemp(prefix='guard-selftest-'))
        try:
            (scratch / 'Photos').mkdir()
            for n in range(6):
                PIL.Image.effect_noise((200, 150), 60).convert('RGB').save(scratch / 'Photos' / f'p{n}.jpg')
            g = Guard(scratch, Config(workers=2))
            protected = g.encode().counts[HEALTHY]
            lines.append(f'guard encode with worker processes: {protected} protected, validate {"clean" if g.validate().clean else "NOT CLEAN"}')
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        template = runner.guard_template()
        lines.append(f'guard template {"verified" if template and not install.verify(template) else "MISSING OR DAMAGED"}')
    except Exception as error:
        lines.append(f'FAILED {type(error).__name__}: {error}')
    Path(report).write_text('\n'.join(lines), encoding='utf8')

def main():
    import multiprocessing
    multiprocessing.freeze_support()          # worker processes of a packaged app must not open another window
    if len(sys.argv) == 3 and sys.argv[1] == '--selftest':
        return selftest(sys.argv[2])
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App().mainloop()

if __name__ == '__main__':
    main()
