"""Windows CLI. Browser adapter requires live validation."""
import argparse, base64, re, time, json, sys
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote
from archive import Archive, gate, digest
import control
from control import emit, DriveError

START='https://myaccount.photobox.co.uk/my-photos/photos'
N=0
M=0

def configure(photos,albums):
    """Set the account totals. They are read from the account page, not fixed."""
    global N,M
    N,M=photos,albums

def thumbnail(url):
    parsed=urlsplit(url)
    for _ in range(3):
        if not parsed.path.rstrip('/').lower().endswith('/editbyurlencodedoperation'):
            break
        values=[v for k,vs in parse_qs(parsed.query).items() if k.lower()=='url' for v in vs]
        if len(values)!=1:
            break
        nested=values[0]
        if nested.lower().startswith(('https%3a','http%3a')):
            nested=unquote(nested)
        parsed=urlsplit(nested)
    return parsed

def on_timeline(page):
    url=page.url
    return isinstance(url,str) and url.split('?')[0].split('#')[0].rstrip('/')==START

def key(url,*,timeline=False):
    parsed=thumbnail(url)
    match=re.fullmatch(r'/([a-f0-9]{32})/thumbnails/300/([a-f0-9]{32})\.(?:jpe?g|png)',unquote(parsed.path),re.I)
    # Only parse rendered identifiers. Never request a thumbnail URL here.
    alternate=timeline and parsed.scheme=='https' and parsed.hostname and parsed.username is None
    if not match or not (alternate or (parsed.hostname or '').endswith('.albelli.com')):
        raise ValueError('Unrecognised thumbnail')
    return digest((':'.join(match.groups())).encode())

def shape(url):
    if not url or url.startswith(('blob:','data:')):
        return 'placeholder'
    try:
        parsed=thumbnail(url)
    except ValueError:
        return 'invalid'
    def token(part):
        if part.lower() in ('thumbnails','editbyurlencodedoperation','300','1300'):
            return part.lower()
        stem,_,ext=part.partition('.')
        suffix='.'+ext.lower() if ext.lower() in ('jpg','jpeg','png','webp','gif','heic') else ''
        return ('hex' if re.fullmatch('[a-fA-F0-9]+',stem) else 'text')+str(len(stem))+suffix
    host='albelli' if (parsed.hostname or '').endswith('.albelli.com') else 'other'
    return host+'/'+ '/'.join(token(x) for x in unquote(parsed.path).split('/')[:8] if x)

def image_key(sources,*,timeline=False):
    keys=set()
    for url in set(sources):
        if url:
            try:
                keys.add(key(url,timeline=timeline))
            except ValueError:
                pass
    if len(keys)>1:
        raise ValueError('Conflicting thumbnail keys')
    if not keys:
        raise ValueError('Unrecognised thumbnail')
    return keys.pop()

def rows(page):
    for attempt in range(5):
        data=page.locator('button img').evaluate_all("""imgs=>imgs.map(i=>[
          [i.src,i.currentSrc],i.alt,i.closest('button').title])""")
        timeline=on_timeline(page)
        result=[]
        for index,(sources,name,taken) in enumerate(data):
            try:
                result.append((image_key(sources,timeline=timeline),name,taken))
            except ValueError:
                if attempt==4:
                    print('Thumbnail format at grid position',index+1,
                          [shape(url) for url in sources],flush=True)
                    raise
                page.wait_for_timeout(500)
                break
        else:
            return result

def cards(page):
    return page.get_by_role('button').filter(has_text=re.compile(r'Created \d{2} \w+ \d{4}'))

def advance_grid(page,back=0):
    # Virtual grids may recycle DOM nodes above the current viewport.
    return page.evaluate("""back => {
        const images = [...document.querySelectorAll('button img')];
        const first = images.find(i => i.getClientRects().length);
        if (!first) return null;
        let box = first.parentElement;
        while (box && box !== document.scrollingElement &&
               !(box.scrollHeight > box.clientHeight &&
                 /auto|scroll|overlay/.test(getComputedStyle(box).overflowY))) {
            box = box.parentElement;
        }
        box = box || document.scrollingElement;
        const before = box.scrollTop, height = box.clientHeight;
        const edge = box === document.scrollingElement ? height : box.getBoundingClientRect().bottom;
        const bottom = images.reduce((y,i) => Math.max(y,i.getBoundingClientRect().bottom),edge);
        const step = Math.max(height * 0.8, Math.min(height * 2, bottom - edge));
        box.scrollTo({top:before+(back ? -back*height : step),behavior:'instant'});
        return [before,box.scrollTop,box.scrollHeight-height];
    }""",back)

def recover_bottom(page,idle):
    more=page.get_by_role('button',name=re.compile(
        r'^(?:load|show|see) more(?: photos| images)?$',re.I))
    next_page=page.get_by_role('button',name=re.compile(r'^next(?: page)?$',re.I))
    print('Grid bottom | images',page.locator('img').count(),
          '| load more',more.count(),'| next',next_page.count(),flush=True)
    if more.count()==1 and more.is_visible() and more.is_enabled():
        print('Loading more photos',flush=True)
        more.click(timeout=4000)
        return
    back=1.25 if idle==2 else 3
    print('Re-entering grid bottom from',back,'screens above',flush=True)
    advance_grid(page,back)
    page.wait_for_timeout(700)
    point=page.evaluate("""() => {
        for (const el of document.querySelectorAll('button img')) {
            const r=el.getBoundingClientRect(), x=r.left+r.width/2, y=r.top+r.height/2;
            if (r.width && r.height && el.closest('button').contains(document.elementFromPoint(x,y)))
                return [x,y,Math.max(200,innerHeight*0.65)];
        }
    }""")
    if point:
        page.mouse.move(*point[:2])
        for _ in range(3 if idle==2 else 6):
            page.mouse.wheel(0,point[2])
            page.wait_for_timeout(250)

def grid_status(page,total):
    status=page.evaluate(r"""total => {
        const text=document.body.innerText;
        const counts=[...text.matchAll(/\b([\d,]+)\s+(?:photos?|images?)\b/gi)]
            .map(m=>Number(m[1].replaceAll(',',''))).slice(0,6);
        const controls=[...document.querySelectorAll('a,button,[role=button]')]
            .filter(e=>e.getClientRects().length)
            .map(e=>(e.getAttribute('aria-label')||e.innerText||e.title||'').trim())
            .filter(t=>/^(?:\d{1,3}|(?:go to )?(?:page )?\d{1,3}|next(?: page)?|previous(?: page)?|more|show all|retry)$/i.test(t));
        const boxes=[...document.querySelectorAll('*')].filter(e=>e.clientHeight>100 &&
            e.scrollHeight>e.clientHeight+2 && (e===document.scrollingElement ||
            /auto|scroll|overlay/.test(getComputedStyle(e).overflowY)))
            .map(e=>[e.scrollTop,e.clientHeight,e.scrollHeight,e.querySelectorAll('button img').length]);
        return {counts,expectedVisible:new RegExp('\\b'+total+'\\b').test(text),
            controls:controls.slice(0,10),boxes:boxes.slice(0,6),
            pending:[...document.images].filter(i=>!i.complete).length};
    }""",total)
    print('Grid diagnostics',status,flush=True)

def scan(page,total,visit=None,checkpoint=None):
    result=[]
    pos={}
    idle=0
    furthest=-1
    reverse=False
    swept=False
    while len(result)<total:
        control.point()
        if 'login.' in page.url:
            raise PermissionError('Sign in again')
        for attempt in range(6):
            if not visit and not checkpoint and fetch_failed(page) is True:
                raise AlbumFetchError()
            batch=rows(page)
            if not result or not batch:
                offset=0
                break
            start=pos.get(batch[0][0])
            if not visit and not checkpoint and len(batch)==total and len({r[0] for r in batch})==total:
                # A complete album snapshot can supersede an in-progress scan.
                current={r[0]:r[:2] for r in batch}
                if all(r[0] for r in batch) and all(current.get(r[0])==r[:2] for r in result):
                    print('Verified full album after grid reorder',total,flush=True)
                    return batch
                issue='changed key or filename'
            elif not visit and (checkpoint or len(batch)<total):
                # Inventory records first-seen order. Virtual grids can recycle
                # blocks in DOM order. Transfers retain strict DOM indices.
                shared=[r for r in batch if r[0] in pos]
                fresh=[r for r in batch if r[0] not in pos]
                if not shared:
                    issue='no shared keys'
                elif len({r[0] for r in batch})!=len(batch) or not all(r[0] for r in batch):
                    issue='duplicate or missing grid key'
                elif any(result[pos[r[0]]][:2]!=r[:2] for r in shared):
                    issue='grid filename changed'
                elif len(result)+len(fresh)>total:
                    issue='grid count exceeded'
                else:
                    if fresh:
                        print('Timeline overlap verified:' if checkpoint else 'Album overlap verified:',len(shared),'shared,',len(fresh),'new',flush=True)
                    offset=len(shared)
                    batch=shared+fresh
                    break
            elif start is None:
                issue='no shared first key'
            elif len(batch)<len(result)-start:
                issue='partial grid'
            elif all(r[:2]==batch[j][:2] for j,r in enumerate(result[start:])):
                offset=len(result)-start
                break
            else:
                issue='key or filename order changed'
            if attempt in (0,5):
                print('Grid overlap:',issue,'saved',len(result),'visible',len(batch),
                      'shared',sum(r[0] in pos for r in batch),flush=True)
            if attempt<5:
                time.sleep(1)
        else:
            raise ValueError('Unverified scroll overlap')
        for i,row in enumerate(batch[offset:],offset):
            if len(result)>=total or not row[0] or row[0] in pos:
                raise ValueError('Duplicate key or unexpected count')
            pos[row[0]]=len(result)
            if visit:
                visit(i,row)
            result.append(row)
        idle=idle+1 if len(batch)==offset else 0
        if checkpoint and len(batch)>offset:
            checkpoint(result)
        if len(result)<total:
            movement=advance_grid(page,0.85 if reverse else 0) if batch else None
            if isinstance(movement,list):
                before,after,limit=movement
                if idle:
                    print('Grid scroll',before,'->',after,'of',limit,flush=True)
                if reverse:
                    if after<before:
                        idle=0
                    if after<=1 or after>=before:
                        reverse=False
                        furthest=-1
                        print('Rescanning down from',after,flush=True)
                elif after>before and after>furthest:
                    idle=0
                    furthest=after
                elif idle in (2,6,10) and after>=limit-1 and not visit:
                    recover_bottom(page,idle)
                elif idle>=4 and after>=limit-1 and not visit and not checkpoint and not swept:
                    grid_status(page,total)
                    print('Checking earlier grid windows from bottom to top',flush=True)
                    reverse=swept=True
                    idle=0
            if idle>=2 and page.locator('[data-message-id="get-photos-query-error"]').count()==1:
                raise ValueError('Photos query error')
            if idle>=12:
                raise ValueError('Scroll stalled or count changed')
            time.sleep(1.5 if idle else 0.6)
        print(len(result),total,flush=True)
    return result

def load_cards(p):
    last=-1
    for attempt in range(60):
        n=cards(p).count()
        if n!=last or attempt%5==0:
            print(f'Album cards loaded {n}/{M} ({attempt}s)',flush=True)
        if n>=M:
            if n!=M:
                raise ValueError('Unexpected album count')
            return
        if n and n!=last:
            cards(p).last.scroll_into_view_if_needed(timeout=5000)
        last=n
        p.wait_for_timeout(1000)
    raise TimeoutError('Album cards')

def fetch_failed(p):
    return p.get_by_text(re.compile(r'\bFETCH_ERROR\b|unable\s+to\s+display\s+album\s+photos\b',re.I)).first.is_visible()

class AlbumFetchError(RuntimeError):
    pass

def read_album(p,album,count):
    target=START.rsplit('/',1)[0]+'/albums/'+album
    for attempt,delay in enumerate((0,5,15,45)):
        if delay:
            print(f'Album load failed. Refreshing in in {delay}s ({attempt}/3)',flush=True)
            time.sleep(delay)
            if p.url.split('?')[0].split('#')[0].rstrip('/')!=target:
                raise ValueError('Album identity changed')
            p.reload(wait_until='domcontentloaded')
        try:
            select=p.get_by_role('button',name='Select',exact=True)
            for _ in range(120):
                if fetch_failed(p):
                    raise AlbumFetchError()
                if count==0:
                    empty=p.get_by_text(re.compile(r'\b(?:0\s*photos?|no photos|album is empty|empty album|add your first photo)\b',re.I))
                    if empty.first.is_visible() or p.get_by_role('link',name=re.compile('My albums')).first.is_visible():
                        if p.locator('button img').count():
                            raise ValueError('Zero-count album contains thumbnails')
                        print('Empty album (card count 0)',flush=True)
                        break
                elif select.is_visible() and p.locator('button img').count():
                    break
                p.wait_for_timeout(500)
            else:
                raise TimeoutError('Album controls')
            if count:
                initial=advance_grid(p,100000)
                if initial and initial[0]>0:
                    p.wait_for_timeout(1000)
            data=scan(p,count)
            if fetch_failed(p):
                raise AlbumFetchError()
            if p.url.split('?')[0].split('#')[0].rstrip('/')!=target:
                raise ValueError('Album identity changed')
            return data
        except AlbumFetchError:
            if attempt==3:
                raise

def inventory(p,a):
    print('Opening My albums',flush=True)
    p.goto(START.rsplit('/',1)[0]+'/albums',wait_until='domcontentloaded')
    load_cards(p)
    labels=cards(p).all_inner_texts()
    if len(labels)!=M or len(set(labels))!=M:
        raise ValueError('Unexpected album list')
    for n,label in enumerate(labels):
        count=int(label.splitlines()[0].replace(',',''))
        if a.one("SELECT 1 FROM lists WHERE label=? AND expected=?",label,count):
            continue
        control.point()
        emit('inventory',done=n,total=M)
        print('Opening album',n+1,M,flush=True)
        if cards(p).nth(n).inner_text()!=label:
            raise ValueError('Album order changed')
        cards(p).nth(n).click()
        p.wait_for_url(re.compile(r'/albums/\d+/?(?:[?#].*)?$'))
        album=urlsplit(p.url).path.rstrip('/').rsplit('/',1)[1]
        existing=a.one('SELECT label FROM lists WHERE id=?',album)
        if existing and existing[0]!=label:
            raise ValueError('Album identity changed')
        a.record(album,read_album(p,album,count),label,count)
        print('Album',n+1,M,flush=True)
        emit('inventory',done=n+1,total=M)
        print('Returning to My albums',flush=True)
        p.get_by_role('link',name=re.compile('My albums')).click()
        load_cards(p)
    p.goto(START)
    ready(p)
    inventory_timeline(p,a)

class TimelineComplete(Exception):
    pass

def set_sort(p,order):
    """Select the timeline sort order. The site remembers it across page loads."""
    select=p.locator(f'select:has(option[value="{order}"])')
    for attempt in range(30):
        if select.count()==1:
            break
        p.wait_for_timeout(1000)
    else:
        raise ValueError('Sort control not found')
    if select.input_value()==order:
        return
    before=rows(p)
    select.select_option(order)
    for attempt in range(60):
        try:
            now=rows(p)
        except Exception as error:
            if 'Execution context was destroyed' not in str(error):
                raise
            now=None
        if now and (not before or now[0][0]!=before[0][0]) and select.input_value()==order:
            print('Sort set to',order,flush=True)
            return
        p.wait_for_timeout(1000)
    raise TimeoutError('Sort order did not change')

def inventory_timeline(p,a):
    # Scan oldest first. Saved rows are kept as a lookup, so only photos not yet
    # saved need scrolling and the scan stops when every photo is accounted for.
    stored=list(a.db.execute("SELECT k,name,taken FROM items WHERE list_id='timeline' ORDER BY position"))
    saved={k:name for k,name,_ in stored}
    if len(saved)!=len(stored) or len(stored)>a.photos:
        raise ValueError('Invalid timeline checkpoint')
    needed=a.photos-len(stored)
    fresh=[]
    if needed>0:
        set_sort(p,'dateTaken/asc')
        checked=0
        recorded=0
        def checkpoint(result):
            nonlocal checked,recorded
            for row in result[checked:]:
                if row[0] in saved:
                    if saved[row[0]]!=row[1]:
                        raise ValueError('Timeline changed since checkpoint')
                else:
                    fresh.append(row)
            checked=len(result)
            emit('timeline',done=len(fresh)+len(stored),total=a.photos)
            if len(fresh)>=needed:
                raise TimelineComplete
            if len(fresh)>=recorded+250:
                a.record('timeline',fresh+stored)
                recorded=len(fresh)
        try:
            scan(p,a.photos,checkpoint=checkpoint)
        except TimelineComplete:
            pass
        else:
            raise ValueError('Timeline changed since checkpoint')
    a.record('timeline',fresh+stored)
    a.check()
    print('Inventory reconciled',a.summary())

def read_totals(p):
    """Return (photos, albums) shown in the account's navigation, or None."""
    try:
        texts=p.locator('a,button,[role="link"],[role="button"]').evaluate_all(
            "els=>els.filter(e=>e.getClientRects().length).map(e=>e.innerText||'').filter(t=>t.length<60)")
    except Exception as error:
        if 'Execution context was destroyed' not in str(error):
            raise
        return None
    found={}
    for text in texts:
        match=re.fullmatch(r'(?:my)?(photos|albums)\(?(\d+)\)?',re.sub(r'[\s,]','',text.lower()))
        if match:
            found.setdefault(match[1],set()).add(int(match[2]))
    if len(found.get('photos',()))==1 and len(found.get('albums',()))==1:
        return next(iter(found['photos'])),next(iter(found['albums']))

def discover(p,timeout=90):
    """Wait for the My photos page and read how many photos and albums the account holds."""
    if urlsplit(p.url).path.rstrip('/')!='/my-photos/photos' or urlsplit(p.url).netloc!=urlsplit(START).netloc:
        p.goto(START,wait_until='domcontentloaded')
    for attempt in range(timeout):
        control.point()
        totals=read_totals(p)
        if totals and totals[0]>0:
            return totals
        p.wait_for_timeout(1000)
    raise TimeoutError('Account totals')

def expiry(p):
    """Best effort: the account expiry date if the page shows one."""
    try:
        text=p.evaluate('document.body.innerText')
    except Exception:
        return None
    match=re.search(r'expir\w*[^\n\d]{0,40}(\d{1,2}\s+\w+\s+\d{4})',text,re.I)
    return match.group(1) if match else None

def ready(p):
    if urlsplit(p.url).path.rstrip('/')!='/my-photos/photos' or urlsplit(p.url).netloc!=urlsplit(START).netloc:
        print('Opening My photos in the signed-in browser',flush=True)
        p.goto(START,wait_until='domcontentloaded')
    for attempt in range(30):
        found={}
        try:
            texts=p.locator('a,button,[role="link"],[role="button"]').evaluate_all(
                "els=>els.filter(e=>e.getClientRects().length).map(e=>e.innerText||'').filter(t=>t.length<60)")
        except Exception as error:
            if 'Execution context was destroyed' not in str(error):
                raise
            p.wait_for_timeout(1000)
            continue
        for text in texts:
            match=re.fullmatch(r'(?:my)?(photos|albums)\(?(\d+)\)?',re.sub(r'[\s,]','',text.lower()))
            if match:
                found.setdefault(match[1],set()).add(int(match[2]))
        if attempt%5==0:
            print('Checking My photos',attempt,'s | Photos',found.get('photos','?'),
                  '| Albums',found.get('albums','?'),flush=True)
        if found=={'photos':{N},'albums':{M}} and urlsplit(p.url).netloc==urlsplit(START).netloc:
            print('Account totals verified',flush=True)
            return
        p.wait_for_timeout(1000)
    raise TimeoutError('Account totals')

def transfer(p,a,limit,order='dateTaken/desc'):
    a.check()
    done=skipped=0
    selectors={'Back':'[data-cy=go-back]','Info':'[data-action-id=photo-info]','Download':'[data-action-id=download-photo]'}
    def button(name):
        # Role lookups slow down with the page; these attributes are stable.
        return p.locator(selectors[name]).first
    spent={}
    def lap(name,start):
        spent[name]=spent.get(name,0)+time.perf_counter()-start
        return time.perf_counter()
    stalled=0
    def visit(i,row):
        nonlocal done,skipped,stalled
        control.point()
        k,name,_=row
        if not a.one("SELECT 1 FROM items WHERE list_id='timeline' AND k=? AND name=?",k,name):
            raise ValueError('Unknown item')
        try:
            if a.valid(k):
                return
        except OSError as error:
            raise DriveError(str(error)) from error
        def fetch():
            t=time.perf_counter()
            time.sleep(2)
            t=lap('sleep',t)
            if 'login.' in p.url:
                raise PermissionError('Session expired')
            if button('Back').is_visible():
                p.keyboard.press('Escape')
                button('Back').click()
            timeline=on_timeline(p)
            found=None
            sources=p.locator('button img').evaluate_all('l=>l.map(i=>[i.src,i.currentSrc])')
            # Search outward from the expected position; the grid window may have shifted.
            for j in sorted(range(len(sources)),key=lambda n:abs(n-i)):
                try:
                    if image_key(sources[j],timeline=timeline)==k:
                        found=j
                        break
                except ValueError:
                    pass
            if found is None:
                raise ValueError('Card not in grid')
            t=lap('find',t)
            img=p.locator('button img').nth(found)
            img.scroll_into_view_if_needed(timeout=10000)
            img.locator('xpath=ancestor::button[1]').click()
            t=lap('open',t)
            button('Info').click()
            p.get_by_text('Date uploaded',exact=True).wait_for()
            info=[s.strip() for s in p.locator('body').inner_text().splitlines() if s.strip()]
            def field(label):
                return info[info.index(label)+1]
            if ' '.join(field('File name').split())!=' '.join(name.split()):
                raise ValueError('Name mismatch')
            metadata=[field(x) for x in ('Resolution','Date taken','Date uploaded')]
            t=lap('info',t)
            p.keyboard.press('Escape')
            with p.expect_download(timeout=60000) as event:
                button('Download').click()
            download=event.value
            data=download.path().read_bytes()
            t=lap('download',t)
            try:
                download.delete()
            except Exception:
                pass
            try:
                a.put(k,data,metadata)
            except OSError as error:
                raise DriveError(str(error)) from error
            t=lap('save',t)
            a.event(k,'verified')
        try:
            a.retry(k,fetch)
        except (PermissionError,DriveError):
            raise
        except Exception as error:
            skipped+=1
            stalled=stalled+1 if 'expect_download' in str(error) else 0
            print('Skipped',name,type(error).__name__,str(error)[:80],f'({skipped} skipped, {done} verified)',flush=True)
            if skipped>=25 and skipped>done:
                raise
            if stalled>=2:
                raise RuntimeError('Downloads stalled; reloading the page')
            try:
                p.keyboard.press('Escape')
                if button('Back').is_visible():
                    button('Back').click()
            except Exception:
                pass
            return
        done+=1
        stalled=0
        print('Verified',done,flush=True)
        emit('download',saved=a.one('SELECT COUNT(*) FROM files')[0],total=N,name=name,skipped=skipped,session=done)
        if done%25==0:
            print('Seconds per photo:',{n:round(v/done,1) for n,v in spent.items()},flush=True)
        button('Back').click()
        if done>=limit:
            raise StopIteration
        if done%1200==0:
            # Chrome keeps each download's blob in its profile until the page reloads.
            raise RuntimeError('Periodic page reload to free browser storage')
    seen=set()
    idle=0
    # The oldest photos are saved first, so newest-first keeps the missing ones near the top
    # and avoids scrolling through thousands of saved cards.
    set_sort(p,order)
    try:
        while len(seen)<N and idle<40:
            control.point()
            if a.one('SELECT COUNT(*) FROM files')[0]>=min(limit,N):
                break
            if 'login.' in p.url:
                raise PermissionError('Sign in again')
            batch=rows(p)
            fresh=[r for r in batch if r[0] not in seen]
            index={r[0]:n for n,r in enumerate(batch)}
            for row in fresh:
                seen.add(row[0])
                if a.one('SELECT 1 FROM files WHERE k=?',row[0]) and a.path(row[0]).exists():
                    continue
                visit(index.get(row[0],0),row)
            idle=0 if fresh else idle+1
            movement=advance_grid(p,0)
            if idle>=2 and isinstance(movement,list) and movement[1]>=movement[2]-1:
                recover_bottom(p,idle if idle in (2,6,10) else 1)
            time.sleep(0.6 if fresh else 1.5)
    except StopIteration:
        pass
    return done,skipped

def report_failure(a,error):
    import traceback
    frames=[f'{f.name}:{f.lineno}' for f in traceback.extract_tb(error.__traceback__)
            if Path(f.filename).name in ('photobox.py','archive.py')]
    reason=type(error).__name__
    for marker in ('Execution context was destroyed','Target page, context or browser has been closed',
                   'strict mode violation','ERR_ABORTED','ERR_NAME_NOT_RESOLVED',
                   'Unexpected album list','Album order changed','Unrecognised thumbnail',
                   'invalid literal for int','Account totals','Album cards','Photos query error','interrupted by another navigation'):
        if marker in str(error):
            reason+=' '+marker
            break
    detail=reason+' at '+' > '.join(frames)
    print(detail,flush=True)
    try:
        a.event('inventory',detail)
    except OSError:
        print('Could not save diagnostic',flush=True)

def reload_scanner():
    import importlib.util
    spec=importlib.util.spec_from_file_location('photobox_retry',Path(__file__))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.configure(N,M)        # the account totals belong to this run, not to the file
    return module

AUTO=False

def run_inventory(context,a):
    scanner=sys.modules[__name__]
    failures=last_saved=0
    while True:
        try:
            pages=[tab for tab in context.pages if not tab.is_closed()]
            matches=[tab for tab in pages if tab.url.split('?')[0].split('#')[0].rstrip('/')==START]
            if len(matches)>1:
                print('Close duplicate My photos tabs.',flush=True)
            else:
                p=matches[0] if matches else pages[-1] if pages else context.new_page()
                print('Checking signed-in tab',flush=True)
                for attempt in range(3):
                    try:
                        scanner.ready(p)
                        break
                    except Exception as error:
                        if attempt==2 or 'Execution context was destroyed' not in str(error):
                            raise
                        print('Sign-in redirect in progress. Retrying...',flush=True)
                        time.sleep(2)
                scanner.inventory(p,a)
                return
        except Exception as error:
            report_failure(a,error)
            if not context.browser.is_connected():
                raise
        if AUTO:
            saved=a.one("SELECT COUNT(*) FROM items WHERE list_id='timeline'")[0]
            failures=0 if saved>last_saved else failures+1
            last_saved=saved
            if failures>12:
                raise SystemExit(3)
            wait=30 if not failures else min(60*failures,300)
            print(f'Retrying in {wait}s ({failures}/12, {saved} saved)',flush=True)
            time.sleep(wait)
            continue
        while True:
            choice=input('Paused. Enter retries, R reloads photobox.py and retries, Q stops. ').strip().lower()
            if choice=='q':
                raise SystemExit(1)
            if not choice:
                break
            if choice=='r':
                try:
                    updated=reload_scanner()
                    if (updated.N,updated.M,updated.START)!=(N,M,START):
                        raise ValueError('Scope changed')
                    scanner=updated
                    print('Scanner reloaded',flush=True)
                    break
                except Exception as error:
                    report_failure(a,error)

DEBUG_PORT=9222

def accept_cookies(p):
    """Click a visible cookie-consent accept button, if one is showing."""
    try:
        for target in [p]+list(p.frames):
            buttons=target.locator(r'[data-cy=cookie-consent-accept-all-button], #onetrust-accept-btn-handler, button:text-matches("^\s*(accept( all)?( cookies)?|allow all( cookies)?|agree|i agree)\s*$","i")')
            for i in range(buttons.count()):
                if buttons.nth(i).is_visible():
                    buttons.nth(i).evaluate('el=>el.click()',timeout=2000)
                    print('Accepted cookies',flush=True)
                    return True
    except Exception:
        pass
    return False

def attach_browser(pw,block_images=True):
    """Attach to a local Chrome that outlives this script, starting one if needed."""
    import os,subprocess,urllib.request
    endpoint=f'http://127.0.0.1:{DEBUG_PORT}'
    def listening():
        try:
            urllib.request.urlopen(endpoint+'/json/version',timeout=1).close()
            return True
        except OSError:
            return False
    if not listening():
        profile=Path(os.environ.get('LOCALAPPDATA',Path.home()))/'PhotoboxChromeProfile'
        exe=next((Path(base)/'Google/Chrome/Application/chrome.exe' for base in
                  (os.environ.get('ProgramFiles',''),os.environ.get('ProgramFiles(x86)',''),os.environ.get('LOCALAPPDATA',''))
                  if base and (Path(base)/'Google/Chrome/Application/chrome.exe').is_file()),None)
        if not exe:
            raise FileNotFoundError('Chrome not found')
        subprocess.Popen([str(exe),f'--remote-debugging-port={DEBUG_PORT}','--remote-debugging-address=127.0.0.1',
                          f'--user-data-dir={profile}','--no-first-run','--disable-backgrounding-occluded-windows',
                          '--disable-renderer-backgrounding','--disable-background-timer-throttling',
                          '--disable-features=CalculateNativeWinOcclusion',START],
                         creationflags=0x00000008|0x00000200,close_fds=True)
        for _ in range(30):
            if listening():
                break
            time.sleep(1)
        else:
            raise TimeoutError('Chrome did not start')
    browser=pw.chromium.connect_over_cdp(endpoint)
    context=browser.contexts[0]
    # Keys come from thumbnail URLs, so serve a 1px image instead of downloading thumbnails.
    pixel=base64.b64decode('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7')
    if block_images:
      context.route('**/*',lambda route: route.fulfill(body=pixel,content_type='image/gif')
                    if route.request.resource_type=='image' else route.continue_())
    pages=[t for t in context.pages if not t.is_closed()]
    matches=[t for t in pages if t.url.split('?')[0].split('#')[0].rstrip('/')==START]
    return browser,(matches[0] if matches else pages[0] if pages else context.new_page())

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['inventory','audit','bulk'])
    parser.add_argument('directory',type=Path)
    parser.add_argument('--approval')
    parser.add_argument('--auto',action='store_true')
    parser.add_argument('--media',type=Path,help='Folder (e.g. the external drive) for Photos/ and Albums/')
    parser.add_argument('--photos',type=int,required=True,help='Number of photos your account reports')
    parser.add_argument('--albums',type=int,required=True,help='Number of albums your account reports')
    parser.add_argument('--limit',type=int,help='Stop bulk after this many verified photos (default: all)')
    args=parser.parse_args()
    configure(args.photos,args.albums)
    if args.limit is None:
        args.limit=N
    global AUTO
    AUTO=args.auto and args.action=='inventory'
    if args.action=='bulk':
        gate(args.approval)
    if not args.directory.is_absolute() or args.directory.resolve().is_relative_to(Path(__file__).resolve().parent):
        parser.error('Choose an absolute archive path outside the source tree')
    a=Archive(args.directory,N,M,media=args.media)
    if args.action=='audit':
        print(a.audit())
        return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        if AUTO or args.action=='bulk':
            browser,p=attach_browser(pw,block_images=AUTO)
        else:
            try:
                browser=pw.chromium.launch(channel='chrome',headless=False)
            except Exception as error:
                if 'not found' not in str(error).lower():
                    raise
                browser=pw.chromium.launch(headless=False)
            p=browser.new_page(accept_downloads=args.action=='bulk')
        if p.url.split('?')[0].split('#')[0].rstrip('/')!=START:
            p.goto(START)
        accept_cookies(p)
        from signin import sign_in
        if not sign_in(p,tick=accept_cookies):
            input('Confirm the intended account and open My photos. Press Enter here. ')
        if args.action=='inventory':
            return run_inventory(p.context,a)
        a.check()
        print('Placed',a.plan_layout(),'photos',flush=True)
        stalls=0
        # A few missing photos are the earlier skips, in the old part of the timeline. Many missing
        # photos are the newest ones, which are at the top of a newest-first grid.
        order='dateTaken/asc' if min(args.limit,N)-a.one('SELECT COUNT(*) FROM files')[0]<500 else 'dateTaken/desc'
        while True:
            have=a.one('SELECT COUNT(*) FROM files')[0]
            try:
                ready(p)
                done,skipped=transfer(p,a,args.limit,order)
                now=a.one('SELECT COUNT(*) FROM files')[0]
                if now>=min(args.limit,N):
                    break
                stalls=0 if now>have else stalls+1
                if stalls>12:
                    raise SystemExit(3)
                order='dateTaken/asc' if order=='dateTaken/desc' else 'dateTaken/desc'
                print('Pass ended with',min(args.limit,N)-now,'photos still missing',f'({skipped} skipped). Retrying',order,flush=True)
                time.sleep(30*stalls)
                p.goto(START)
            except KeyboardInterrupt:
                raise
            except Exception as error:
                print('Bulk interrupted:',type(error).__name__,str(error)[:100],flush=True)
                stalls=0 if a.one('SELECT COUNT(*) FROM files')[0]>have else stalls+1
                if stalls>12:
                    raise SystemExit(3)
                time.sleep(30 if not stalls else min(60*stalls,300))
                try:
                    p.goto(START)
                    accept_cookies(p)
                    sign_in(p,tick=accept_cookies)
                except Exception:
                    pass
        print('Album links',a.link_albums())
        if args.limit>=N:
            print(a.audit())

if __name__=='__main__':
    try:
        main()
    except Exception as error:
        print(type(error).__name__,'Stopped. Check session, counts and local state. Rerun to resume.',file=sys.stderr)
        sys.exit(1)

