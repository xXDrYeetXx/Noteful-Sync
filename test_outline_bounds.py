"""Synthetic outline mapping and off-page ink regression."""
from pathlib import Path
from tempfile import TemporaryDirectory
import fitz
from synthetic_fixture import fixture,stroke,rec,f,coll
from noteful_reader.container import Container
from noteful_reader.tlv import serialize_record
from noteful_to_pdf import convert

with TemporaryDirectory() as t:
    src=Path(t)/'synthetic.noteful';out=Path(t)/'out.pdf'
    fixture(src,streams=[stroke(1,[(50,80),(50,100),(50,205)],width=2)],include_blank=True)
    c=Container.read(src);d=c.document
    pages=sorted(d.get(2).get(0),key=lambda p:p.get(5))
    bgid=pages[0].get(4).get(3)
    with fitz.open() as bg:
        bg.new_page(width=100,height=100);bg.new_page(width=100,height=100)
        bg.set_toc([[1,'Example section',1],[1,'Next section',2]])
        c.objects[bgid]=bg.tobytes()
    for i,page in enumerate(pages):
        page.set(4,rec(f(0,17,1),f(1,33,(100.,100.)),f(2,1,0),f(3,2,i),f(4,5,bgid),f(5,2,0)))
    def entry(i,title):
        return rec(f(1,5,'bookmark'+str(i)),f(2,5,pages[i].get(1)),f(3,5,'',8),f(4,5,title,8),f(5,5,str(i),8))
    d.set(5,coll([entry(1,'Next section'),entry(0,'Example section')]))
    c.put_record('d:'+c.doc_id,d);c.write(src)
    assert convert(src,out)=={1:1,2:0}
    with fitz.open(out) as pdf:
        assert pdf.get_toc()==[[1,'Example section',1],[1,'Next section',2]]
        p=pdf[0].get_pixmap();q=pdf[1].get_pixmap()
        assert max(p.pixel(50,90))<40 and min(p.pixel(25,90))>240
        assert min(q.samples)>240
    for changed in [entry(0,'Unknown title'),entry(0,'Example section')]:
        if changed.get(4)=='Example section':changed.set(3,'unknown-parent')
        d.set(5,coll([changed]));c.put_record('d:'+c.doc_id,d);c.write(src);out.unlink()
        try:convert(src,out)
        except ValueError:pass
        else:raise AssertionError('Unverified outline accepted')
        assert not out.exists()
        # recreate output so next iteration can unlink
        out.touch()
    fixture(src,streams=[stroke(1,[(50,80),(50,999999)])]);out.unlink()
    try:convert(src,out)
    except ValueError:pass
    else:raise AssertionError('Unbounded coordinates accepted')
    assert not out.exists()
print('PASS: verified imported outline, page rank mapping, crossing-edge ink clipping, unknown outline and extreme coordinate rejection')
