"""Optional single-attempt sign-in. Never log field values or page URLs."""
from pathlib import Path
import time

CREDENTIALS = Path(__file__).with_name('credentials.txt')
ORIGINS = ('https://login.photobox.co.uk', 'https://myaccount.photobox.co.uk',
           'https://login.photobox.com', 'https://login.albelli.com')

def read_login(path):
    lines = path.read_text(encoding='utf-8-sig').splitlines()
    if len(lines) != 2 or not lines[0].strip() or not lines[1]:
        raise ValueError('Expected two nonempty lines')
    return lines[0].strip(), lines[1]


# Check origin and form destination in the same document as the input event.
FILL = """(el, [origins, value]) => {
    if (window !== top || !origins.includes(location.origin)) return false;
    const form = el.form;
    if (form && (!origins.includes(new URL(form.action, document.baseURI).origin)
        || form.querySelector('[formaction]'))) return false;
    if (form && el.type === 'password') {
        form.addEventListener('submit', event => {
            if (form.method !== 'post' || !origins.includes(new URL(form.action, document.baseURI).origin))
                event.preventDefault();
        }, {once:true});
    }
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,value);
    el.dispatchEvent(new Event('input',{bubbles:true}));
    el.dispatchEvent(new Event('change',{bubbles:true}));
    return true;
}"""


def signed_in(page):
    try:
        return (page.url.split('?')[0].split('#')[0].rstrip('/') == ORIGINS[1]+'/my-photos/photos'
                and page.locator('a[href*="/my-photos/albums"]:visible').count() > 0)
    except Exception:
        return False


def sign_in(page, path=CREDENTIALS, timeout=40, tick=None, login=None):
    """Fill the sign-in form once. login is (email, password); otherwise credentials.txt is used."""
    if login:
        user, password = login
    else:
        if not path.is_file():
            return False
        try:
            user, password = read_login(path)
        except (OSError, ValueError):
            print('Cannot read credentials.txt. Expected two UTF-8 lines.')
            return False
    print('Checking Photobox sign-in. Complete any browser verification manually.', flush=True)
    deadline = time.monotonic() + timeout
    sent_user = submitted = False
    while time.monotonic() < deadline:
        try:
            if tick:
                tick(page)
            if page.url.split('?')[0].split('#')[0].rstrip('/') == ORIGINS[1]+'/my-photos/photos':
                if page.locator('a[href*="/my-photos/albums"]:visible').count():
                    return True
            if not submitted and page.evaluate('o=>o.includes(location.origin)', list(ORIGINS)):
                email = page.locator('input:is([type=email],[autocomplete=username],[name=email i],[name=username i],#email,#username):visible')
                secret = page.locator('input[type=password]:visible:not([autocomplete=new-password])')
                if email.count()==1 and not sent_user:
                    if not email.evaluate(FILL,[ORIGINS,user],timeout=2000):
                        return False
                    sent_user=True
                    if not secret.count():
                        email.press('Enter',timeout=2000)
                if sent_user and secret.count()==1:
                    submitted=True
                    if not secret.evaluate(FILL,[ORIGINS,password],timeout=2000):
                        return False
                    secret.press('Enter',timeout=2000)
            page.wait_for_timeout(500)
        except Exception as error:
            if 'Execution context was destroyed' not in str(error):
                break
            time.sleep(0.5)
    print('Automatic sign-in unconfirmed. No automatic resubmission.',flush=True)
    return False

