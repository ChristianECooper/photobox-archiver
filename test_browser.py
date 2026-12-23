from photobox import key,scan
from urllib.parse import quote
import pytest

@pytest.fixture(autouse=True)
def synthetic_account(monkeypatch):
    """The tests use a made-up account of 23891 photos and 100 albums; the module no longer assumes one."""
    import photobox
    monkeypatch.setattr(photobox,'N',23891)
    monkeypatch.setattr(photobox,'M',100)

def test_key():
    src='https://example.albelli.com/'+'a'*32+'/thumbnails/300/'+'b'*32+'.jpg'
    assert key(src)==key('https://example.com/editByUrlEncodedOperation?url='+quote(src+'?Signature=secret'))
    with pytest.raises(ValueError): key(src.replace('/300/','/1300/'))

def test_overlap(monkeypatch):
    import photobox
    from unittest.mock import MagicMock
    p=MagicMock()
    p.url='example'
    monkeypatch.setattr(photobox.time,'sleep',lambda s:None)
    batches=iter([[('a',),('b',)],[('b',),('c',)]])
    monkeypatch.setattr(photobox,'rows',lambda p:next(batches))
    assert scan(p,3)==[('a',),('b',),('c',)]
    batches=iter([[('a',)]]+[[('c',)]]*6)
    with pytest.raises(ValueError): scan(p,3)


def test_full_resume(tmp_path,monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    p=MagicMock()
    p.url=pb.START
    monkeypatch.setattr(pb.time,'sleep',lambda _:None)
    monkeypatch.setattr(pb,'set_sort',lambda *_:None)
    a=pb.Archive(tmp_path,pb.N,pb.M)
    data=[(str(i),str(i%10000),'') for i in range(pb.N)]
    for i in range(100):
        album=data[i*139:min((i+1)*139,13770)] if i<99 else []
        a.record(str(i),album,str(i),len(album))
    batches=iter([data[:300]])
    monkeypatch.setattr(pb,'rows',lambda _:next(batches))
    with pytest.raises(StopIteration):
        pb.inventory_timeline(p,a)
    assert a.summary()['photos']==300
    batches=iter([[('0','renamed','')]+data[1:300]])
    with pytest.raises(ValueError,match='Timeline changed'):
        pb.inventory_timeline(p,a)
    assert a.summary()['photos']==300
    batches=iter(data[max(0,i-1):i+300] for i in range(0,pb.N,300))
    pb.inventory_timeline(p,a)
    assert a.summary()==dict(photos=23891,albums=100,memberships=13761,
        empty_albums=1,outside_albums=10130,repeated_names=10000)

def test_duplicate_and_expiry(monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    page=MagicMock()
    page.url=pb.START
    monkeypatch.setattr(pb,'rows',lambda _:[('a',),('a',)])
    with pytest.raises(ValueError,match='Duplicate'):
        scan(page,2)
    page.url='https://login.example.org'
    with pytest.raises(PermissionError):
        scan(page,2)

def test_browser_counts_and_cards(monkeypatch):
    import photobox as pb
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser=pw.chromium.launch()
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip('Chromium unavailable')
            raise
        p=browser.new_page()
        p.route('**/*',lambda route:route.fulfill(content_type='text/html',body='<a>Photos23,891</a><button>My Albums (100)</button>'))
        p.goto(pb.START)
        pb.ready(p)
        p.set_content('<a>Photos <span>23891</span></a><a>Albums 100</a>' +
                      '<button>1 Created 12 Jan 2020</button>'*100)
        pb.ready(p)
        pb.load_cards(p)
        monkeypatch.setattr(p,'wait_for_timeout',lambda _:None)
        p.set_content('<a>Photos 23,892</a><a>Albums 100</a>')
        with pytest.raises(TimeoutError):
            pb.ready(p)
        browser.close()

def test_signin_retry(tmp_path,monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    from playwright.sync_api import Error
    a=pb.Archive(tmp_path,1,0)
    context=MagicMock()
    tab=MagicMock()
    tab.url=pb.START
    tab.is_closed.return_value=False
    context.pages=[tab]
    ready=MagicMock(side_effect=[Error('test failure secret'),None])
    inventory=MagicMock()
    monkeypatch.setattr(pb,'ready',ready)
    monkeypatch.setattr(pb,'inventory',inventory)
    monkeypatch.setattr('builtins.input',lambda prompt:'')
    pb.run_inventory(context,a)
    inventory.assert_called_once_with(tab,a)
    assert 'run_inventory:' in a.log.read_text()
    assert 'secret' not in a.log.read_text()

def test_album_scroll(monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    p=MagicMock()
    p.url=pb.START
    monkeypatch.setattr(pb.time,'sleep',lambda _:None)
    data=[(str(i),'same.jpg','tooltip') for i in range(512)]
    batches=iter([data[:240],data[:360],data[:480],data[480:]+data[:480]])
    monkeypatch.setattr(pb,'rows',lambda _:next(batches))
    assert scan(p,512)==data[480:]+data[:480]
    batches=iter([data[:480],data[480:],[(k,n,'changed') for k,n,t in data[470:]]])
    assert scan(p,512)[:480]==data[:480]
    batches=iter([data[:480]]+[data[1:]+[('other','same.jpg','')]]*6)
    with pytest.raises(ValueError,match='overlap'):
        scan(p,512)

def test_login(tmp_path):
    from signin import sign_in,read_login,ORIGINS
    from playwright.sync_api import sync_playwright
    path=tmp_path/'dummy.txt'

    path.write_text('dummy@example.invalid\n dummy pass \n',encoding='utf-8-sig')
    assert read_login(path)==('dummy@example.invalid',' dummy pass ')
    with sync_playwright() as pw:
        try:
            b=pw.chromium.launch()
        except Exception as e:
            if "Executable doesn't exist" in str(e):
                pytest.skip('Chromium unavailable')
            raise
        p=b.new_page()
        def serve(route):
            html="""<form method="post" onsubmit="event.preventDefault();if(this.elements[1].value===' dummy pass ')location.href='https://myaccount.photobox.co.uk/my-photos/photos'">
            <input type=email><input type=password><button>Sign in</button></form>"""
            if '/my-photos/photos' in route.request.url:
                html='<a href="/my-photos/albums">Albums</a>'
            if '/unsafe' in route.request.url:
                html=html.replace('<form ','<form action="https://example.invalid/" ')
            route.fulfill(content_type='text/html',body=html)
        p.route('**/*',serve)
        p.goto(ORIGINS[0]+'/unsafe')
        assert not sign_in(p,path,1)
        assert p.locator('input[type=email]').input_value()==''
        p.goto('https://example.invalid/')
        assert not sign_in(p,path,1)
        assert p.locator('input[type=password]').input_value()==''
        p.goto(ORIGINS[0]+'/login')
        assert sign_in(p,path,5)
        b.close()

def test_recycled_grid(monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    page=MagicMock()
    page.url=pb.START
    monkeypatch.setattr(pb.time,'sleep',lambda _:None)
    data=[(str(i),'same.jpg','date') for i in range(512)]
    grid=data[:120]+data[480:]+data[360:480]
    batches=iter([data[:240],data[:360],data[:480],grid])
    monkeypatch.setattr(pb,'rows',lambda _:next(batches))
    assert scan(page,512)==data
    for bad in [grid[:-1]+[grid[0]], [('0','changed','date')]+grid[1:],
                grid+[('extra','same.jpg','date')]]:
        batches=iter([data[:480]]+[bad]*6)
        with pytest.raises(ValueError,match='overlap'):
            scan(page,512)
    batches=iter([data[:480],grid])
    assert scan(page,512,checkpoint=lambda rows:None)==data
    for kwargs in [dict(visit=lambda i,r:None)]:
        batches=iter([data[:480]]+[grid]*6)
        with pytest.raises(ValueError,match='overlap'):
            scan(page,512,**kwargs)

def test_reload_scanner(monkeypatch,tmp_path):
    import photobox as pb
    from unittest.mock import MagicMock
    context=MagicMock()
    tab=MagicMock()
    tab.url=pb.START
    tab.is_closed.return_value=False
    context.pages=[tab]
    archive=pb.Archive(tmp_path,1,0)
    updated=pb.reload_scanner()
    updated.ready=MagicMock()
    updated.inventory=MagicMock()
    monkeypatch.setattr(pb,'reload_scanner',lambda:updated)
    monkeypatch.setattr(pb,'ready',MagicMock(side_effect=ValueError()))
    monkeypatch.setattr('builtins.input',lambda prompt:'R')
    pb.run_inventory(context,archive)
    updated.inventory.assert_called_once_with(tab,archive)

def test_virtual_album_626(monkeypatch):
    import photobox as pb
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser=pw.chromium.launch()
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip('Chromium unavailable')
            raise
        page=browser.new_page()
        page.set_content("""<div id="grid" style="height:400px;overflow:auto">
          <div style="height:20000px;position:relative">
          <button style="position:absolute;top:19900px"><img width="30" height="30"></button>
          <button style="position:absolute;top:0"><img width="30" height="30"></button>
          </div></div>""")
        data=[(str(i),'same.jpg','date') for i in range(626)]
        positions=[]
        def virtual_rows(p):
            y=p.eval_on_selector('#grid','e=>e.scrollTop')
            positions.append(y)
            if y<12000:
                return data[:360 if len(positions)%2 else 240]
            if y<15200:
                return data[360:480]+data[120:360]
            if y<18400:
                return data[240:600]
            return data[600:]+data[360:600]
        monkeypatch.setattr(pb,'rows',virtual_rows)
        monkeypatch.setattr(pb.time,'sleep',lambda _:None)
        assert pb.scan(page,626)==data
        assert all(b>a for a,b in zip(positions,positions[1:]))
        browser.close()

def test_bottom_recovery():
    import photobox as pb
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser=pw.chromium.launch()
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip('Chromium unavailable')
            raise
        page=browser.new_page()
        page.set_content('<style>button,img{display:block;height:100px;width:100px}body{margin:0}</style>'+
                         '<button><img></button>'*100+
                         '<script>window.addEventListener("wheel",()=>document.body.dataset.loaded="yes")</script>')
        page.evaluate('scrollTo(0,document.body.scrollHeight)')
        pb.grid_status(page,626)
        assert pb.advance_grid(page,100000)[1]==0
        page.evaluate('scrollTo(0,document.body.scrollHeight)')
        pb.recover_bottom(page,2)
        assert page.locator('body').get_attribute('data-loaded')=='yes'
        page.set_content('<button onclick="this.remove()">Load more photos</button><button>Next</button>')
        pb.recover_bottom(page,6)
        assert page.locator('button').all_inner_texts()==['Next']
        browser.close()

def test_reverse_album_626(monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    p=MagicMock()
    p.url=pb.START
    data=[(str(i),'same.jpg','date') for i in range(626)]
    batches=iter([data[266:]]+[data[386:]]*5+[data[146:506],data[26:386],data[:266]])
    monkeypatch.setattr(pb,'rows',lambda _:next(batches))
    monkeypatch.setattr(pb.time,'sleep',lambda _:None)
    monkeypatch.setattr(pb,'recover_bottom',lambda *_:None)
    def move(page,back):
        return [9443,8643 if back else 9443,9443]
    monkeypatch.setattr(pb,'advance_grid',move)
    assert set(scan(p,626))==set(data)


def test_fetch_error(monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    page=MagicMock()
    page.url='https://myaccount.photobox.co.uk/my-photos/albums/123'
    delays=[]
    monkeypatch.setattr(pb.time,'sleep',delays.append)
    failed=MagicMock(side_effect=[True,False,False])
    monkeypatch.setattr(pb,'fetch_failed',failed)
    monkeypatch.setattr(pb,'advance_grid',lambda *args:None)
    monkeypatch.setattr(pb,'scan',lambda *args:[('key','name','date')])
    assert pb.read_album(page,'123',1)==[('key','name','date')]
    assert delays==[5]
    delays.clear()
    monkeypatch.setattr(pb,'fetch_failed',lambda p:True)
    with pytest.raises(pb.AlbumFetchError):
        pb.read_album(page,'123',1)
    assert delays==[5,15,45]

def test_thumbnail_variants(capsys):
    import photobox as pb
    from unittest.mock import MagicMock
    src='https://x.albelli.com/'+'a'*32+'/thumbnails/300/'+'b'*32+'.jpg?Signature=secret'
    wrap='https://example.com/editByUrlEncodedOperation?URL='
    assert key(wrap+quote(quote(src,safe=''),safe=''))==key(src)
    assert key(wrap+quote(wrap+quote(src,safe=''),safe=''))==key(src)
    assert pb.image_key(['data:image/jpeg;base64,secret',src])==key(src)
    with pytest.raises(ValueError,match='Conflicting'):
        pb.image_key([src,src.replace('b'*32,'c'*32)])
    p=MagicMock()
    ev=p.locator.return_value.evaluate_all
    bad=[[['https://example.org/private/secret.jpg?token=secret',''],'secret','secret']]
    ev.side_effect=[bad,[[[src,''],'name','date']]]
    assert pb.rows(p)==[(key(src),'name','date')]
    ev.side_effect=[bad]*5
    with pytest.raises(ValueError,match='Unrecognised'):
        pb.rows(p)
    output=capsys.readouterr().out
    assert 'Thumbnail format' in output and 'secret' not in output and 'private' not in output

def test_empty_album_without_select(tmp_path):
    import photobox as pb
    from unittest.mock import MagicMock
    page=MagicMock()
    page.url='https://myaccount.photobox.co.uk/my-photos/albums/25'
    page.get_by_text.return_value.first.is_visible.side_effect=[False,True,False]
    page.get_by_role.return_value.is_visible.return_value=False
    page.locator.return_value.count.return_value=0
    a=pb.Archive(tmp_path,0,1)
    a.record('25',pb.read_album(page,'25',0),'empty',0)
    assert a.summary()['empty_albums']==1
    page.wait_for_timeout.assert_not_called()
    page.get_by_text.return_value.first.is_visible.side_effect=[False,True]
    page.locator.return_value.count.return_value=1
    with pytest.raises(ValueError,match='Zero-count'):
        pb.read_album(page,'25',0)

def test_album_banner_refresh(monkeypatch):
    import photobox as pb
    from playwright.sync_api import sync_playwright
    delays=[]
    monkeypatch.setattr(pb.time,'sleep',delays.append)
    with sync_playwright() as pw:
        try:
            browser=pw.chromium.launch()
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip('Chromium unavailable')
            raise
        page=browser.new_page()
        url='https://myaccount.photobox.co.uk/my-photos/albums/123'
        src='https://example.albelli.com/'+'a'*32+'/thumbnails/300/'+'b'*32+'.jpg'
        responses=iter(['<div>Unable to display album photos. Please refresh the page or try again later.</div>',
                        f'<button>Select</button><button><img alt="test.jpg" src="{src}"></button>'])
        page.route('**/*',lambda r:r.fulfill(content_type='text/html',body=next(responses)) if r.request.url==url else r.abort())
        page.goto(url)
        assert pb.read_album(page,'123',1)==[(pb.key(src),'test.jpg','')]
        assert delays==[5]
        page.set_content('<div>FETCH_ERROR</div>')
        assert pb.fetch_failed(page)
        browser.close()

def test_alternate_timeline_host():
    import photobox as pb
    from unittest.mock import MagicMock
    src='https://example.albelli.com/'+'a'*32+'/thumbnails/300/'+'b'*32+'.jpg'
    alt=src.replace('example.albelli.com','cdn.example.org')+'?signature=private'
    p=MagicMock()
    p.url=pb.START
    p.locator.return_value.evaluate_all.return_value=[[[alt,alt],'same.jpg','date']]
    assert pb.rows(p)==[(key(src),'same.jpg','date')]
    assert pb.image_key([src,alt],timeline=True)==key(src)
    for bad in [alt.replace('https:','http:'),alt.replace('/300/','/1300/'),alt.replace('.jpg','.exe')]:
        with pytest.raises(ValueError):
            pb.key(bad,timeline=True)
    p.url=pb.START.replace('/photos','/albums/123')
    with pytest.raises(ValueError):
        pb.rows(p)

def test_png_thumbnail_placeholder():
    import photobox as pb
    from unittest.mock import MagicMock
    p=MagicMock()
    p.url=pb.START
    src='https://cdn.example.org/'+'a'*32+'/thumbnails/300/'+'b'*32+'.png'
    p.locator.return_value.evaluate_all.return_value=[[[src,''],'photo.png','date']]
    expected=key(src.replace('cdn.example.org','example.albelli.com').replace('.png','.jpg'))
    assert pb.rows(p)==[(expected,'photo.png','date')]
    assert pb.key(src.replace('.png','.JPEG'),timeline=True)==expected
    with pytest.raises(ValueError):
        pb.key(src.replace('.png','.png.exe'),timeline=True)


def test_timeline_partial_893(tmp_path,monkeypatch):
    import photobox as pb
    from unittest.mock import MagicMock
    page=MagicMock()
    page.url=pb.START
    monkeypatch.setattr(pb.time,'sleep',lambda _:None)
    monkeypatch.setattr(pb,'set_sort',lambda *_:None)
    a=pb.Archive(tmp_path,1078,0)
    data=[(str(i),'same.jpg','date') for i in range(1078)]
    a.record('timeline',data[:893])
    batches=iter([data[:323],data[:563],data[:893],data[:1078]])
    monkeypatch.setattr(pb,'rows',lambda _:next(batches))
    pb.inventory_timeline(page,a)
    assert a.summary()['photos']==1078
    b=pb.Archive(tmp_path/'b',1078,0)
    b.record('timeline',data[:893])
    batches=iter([[('0','other.jpg','date')]+data[1:323]])
    with pytest.raises(ValueError,match='Timeline changed'):
        pb.inventory_timeline(page,b)
    assert b.summary()['photos']==893
