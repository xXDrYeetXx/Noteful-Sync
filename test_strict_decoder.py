"""Synthetic geometry, ink, deletion and fail-closed checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
import fitz
from synthetic_fixture import fixture,stroke,color
from noteful_to_pdf import convert
with TemporaryDirectory() as t:
    src=Path(t)/'note.noteful';out=Path(t)/'out.pdf'
    a=stroke(1,[(10,20),(40,20),(70,20)],width=2,tool=2,mask=[(0,0),(1,1)])
    b=color(1,0,0)+stroke(2,[(10,40),(90,40)],width=2)
    c=stroke(3,[(10,60,1.0),(90,60,2.0)],width=1,tool=1)
    fixture(src,streams=[a+b,c],shape=20,include_blank=True)
    assert convert(src,out)=={1:2,2:1,3:0}
    with fitz.open(out) as d:
        assert len(d)==3
        p=d[0].get_pixmap();q=d[1].get_pixmap();blank=d[2].get_pixmap()
        assert max(p.pixel(20,20))<40 and min(p.pixel(60,20))>240
        assert p.pixel(50,40)[0]>220 and p.pixel(50,40)[1]<40
        assert p.pixel(45,80)[2]>220 and p.pixel(45,80)[0]<40
        assert max(q.pixel(50,60))<50 and min(blank.samples)>240
    for stream,kind in [(stroke(99,[(10,10),(20,20)]),None),(b'\xf1\x03'+bytes(54),None),(stroke(1,[(10,10),(20,20)]),99),(color(1,1,0,style=1)+stroke(1,[(10,10),(20,20)]),None)]:
        fixture(src,streams=[stream],shape=kind);out.unlink(missing_ok=True)
        try:convert(src,out)
        except ValueError:pass
        else:raise AssertionError('Unsupported input accepted')
        assert not out.exists()
    print('PASS: page rank and tombstones, blank page, RGB state, erased segment, pressure width, shape geometry, unsupported object rejection')
