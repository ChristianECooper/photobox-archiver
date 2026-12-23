from archive import *
import pytest
from io import BytesIO

@pytest.fixture
def db(tmp_path):
    return Archive(tmp_path,2,2)

def photo(key):
    return (key,'IMG_0001.jpg','taken')

def seed(a):
    a.record('timeline',[photo('a'),photo('b')])
    for album in ('1','2'):
        a.record(album,[photo('a')],album,1)
    a.check()

def jpeg():
    f=BytesIO()
    Image.new('RGB',(10,20)).save(f,'JPEG')
    return f.getvalue()

def test_scope(db):
    with pytest.raises(ValueError): Archive(db.root,3,2)
    with pytest.raises(ValueError): gate(None)

def test_inventory(db):
    db.record('timeline',[photo('a')])
    with pytest.raises(ValueError): db.check()
    db.record('timeline',[photo('a'),photo('a')])
    with pytest.raises(ValueError): db.check()
    seed(db)
    db.record('2',[photo('z')],'2',1)
    with pytest.raises(ValueError): db.check()

def test_resume_collision_duplicates(db):
    seed(db)
    for k in 'ab':
        db.put(k,jpeg(),['10x20px','1970','uploaded'])
    assert db.check() is None
    assert db.path('a')!=db.path('b')
    assert db.path('a').read_bytes()==jpeg()
    assert db.audit()==(2,1)
    db.path('a').write_bytes(b'changed')
    with pytest.raises(ValueError): db.valid('a')
    with pytest.raises(ValueError): db.put('a',jpeg(),[])
    assert db.path('a').read_bytes()==b'changed'

def test_invalid(db):
    seed(db)
    for data,dim in [(jpeg()[:-3],'10x20px'),(b'html','10x20px'),(jpeg()[:len(jpeg())//2],'10x20px')]:
        with pytest.raises(ValueError): db.put('a',data,[dim])
    assert not db.valid('a')

def test_interruption(db):
    seed(db)
    db.path('a').write_bytes(jpeg())
    assert not db.valid('a')
    db.put('a',jpeg(),['10x20px'])
    assert db.valid('a')

def test_retry(db):
    def fail(): raise TimeoutError('secret')
    with pytest.raises(TimeoutError): db.retry('a',fail,lambda x:None)
    assert 'secret' not in db.log.read_text()
    assert len(db.log.read_text().splitlines())==3


def test_layout_and_album_links(tmp_path):
    a=Archive(tmp_path/'db',3,1,media=tmp_path/'media')
    a.record('timeline',[('a','IMG_1.jpg','Taken on 28 March 2014 at 14:50:44'),
                         ('b','IMG_1.jpg','Taken on 3 March 2014 at 09:00:00'),
                         ('c','x.jpg','')])
    a.record('9',[('a','IMG_1.jpg','t'),('c','x.jpg','')],'2\nHols: 2014/15\nCreated',2)
    assert a.plan_layout()==3 and a.plan_layout()==0
    assert a.path('a').relative_to(a.media).as_posix()=='Photos/2014/03 March/IMG_1.jpg'
    assert a.path('b').name.startswith('IMG_1_')
    assert a.path('c').parent.name=='Unknown date'
    for k in 'ac':
        a.path(k).parent.mkdir(parents=True,exist_ok=True)
        a.path(k).write_bytes(b'x')
    assert a.link_albums()[0]==2
    assert (a.media/'Albums'/'Hols_ 2014_15'/'IMG_1.jpg').read_bytes()==b'x'

def test_put_accepts_rotated_display_size(db):
    f=BytesIO()
    im=Image.new('RGB',(20,10)); ex=im.getexif(); ex[274]=6
    im.save(f,'JPEG',exif=ex)
    db.put('r',f.getvalue(),['10x20px','d','u'])
    db.put('s',jpeg(),['99x99px','d','u'])
    assert 'file is 10x20px' in db.one('SELECT info FROM files WHERE k=?','s')[0]
