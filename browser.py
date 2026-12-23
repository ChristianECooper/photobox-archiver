"""Start or reuse a private Chrome or Edge window that the app drives over the debugging port."""
import os, subprocess, tempfile, time, urllib.request, shutil
from pathlib import Path
import control

PORT = 9333
ENDPOINT = f'http://127.0.0.1:{PORT}'

def profile_dir():
    base = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'PhotoboxArchiver'
    return base / 'BrowserProfile'

def find_browser():
    names = (r'Google\Chrome\Application\chrome.exe', r'Microsoft\Edge\Application\msedge.exe')
    bases = [os.environ.get(v, '') for v in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA')]
    for name in names:
        for base in bases:
            if base and (Path(base) / name).is_file():
                return Path(base) / name
    return None

def listening():
    try:
        urllib.request.urlopen(ENDPOINT + '/json/version', timeout=1).close()
        return True
    except OSError:
        return False

def start(url, hidden=False):
    """Make sure the private browser is running. Returns True if this call started it."""
    if listening():
        return False
    exe = find_browser()
    if not exe:
        raise FileNotFoundError('Neither Google Chrome nor Microsoft Edge was found')
    profile_dir().mkdir(parents=True, exist_ok=True)
    args = [str(exe), f'--remote-debugging-port={PORT}', '--remote-debugging-address=127.0.0.1',
            f'--user-data-dir={profile_dir()}', '--no-first-run', '--no-default-browser-check',
            '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
            '--disable-background-timer-throttling', '--disable-features=CalculateNativeWinOcclusion']
    if hidden:
        args.append('--window-position=-24000,-24000')
    args.append(url)
    subprocess.Popen(args, creationflags=0x00000008 | 0x00000200, close_fds=True)
    for _ in range(40):
        if listening():
            return True
        time.sleep(1)
    raise TimeoutError('The browser did not start')

def connect(pw, url):
    """Attach Playwright. Returns (browser, page)."""
    browser = pw.chromium.connect_over_cdp(ENDPOINT)
    context = browser.contexts[0]
    pages = [t for t in context.pages if not t.is_closed()]
    page = next((t for t in pages if 'photobox' in t.url or 'albelli' in t.url), None)
    if not page:
        page = pages[0] if pages else context.new_page()
    return browser, page

def window(page, state):
    """state is 'hidden' or 'normal'. A minimised page stops rendering and downloads stall, so
    'hidden' moves the window far off-screen instead, where it keeps working without taking focus."""
    session = page.context.new_cdp_session(page)
    try:
        win = session.send('Browser.getWindowForTarget')['windowId']
        session.send('Browser.setWindowBounds', {'windowId': win, 'bounds': {'windowState': 'normal'}})
        bounds = ({'left': -24000, 'top': -24000, 'width': 1100, 'height': 900} if state == 'hidden'
                  else {'left': 60, 'top': 40, 'width': 1100, 'height': 800})
        session.send('Browser.setWindowBounds', {'windowId': win, 'bounds': bounds})
        session.send('Emulation.setFocusEmulationEnabled', {'enabled': True})
    finally:
        try:
            session.detach()
        except Exception:
            pass

def quit_browser(browser):
    try:
        session = browser.new_browser_cdp_session()
        session.send('Browser.close')
    except Exception:
        pass

def clear_stale_staging(older_than=600):
    """Playwright stages every download in the temp folder. A crashed run can leave gigabytes behind."""
    freed = 0
    now = time.time()
    for folder in Path(tempfile.gettempdir()).glob('playwright-artifacts-*'):
        try:
            if now - folder.stat().st_mtime > older_than:
                freed += sum(f.stat().st_size for f in folder.rglob('*') if f.is_file())
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass
    return freed
