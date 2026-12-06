"""Partial export retains verified content and never hides missing content."""
from pathlib import Path
from tempfile import TemporaryDirectory
import fitz
from synthetic_fixture import fixture,stroke,color
from noteful_to_pdf import best_effort,convert
from latest_preview import render,latest_pdf_bytes

with TemporaryDirectory() as t:
    root=Path(t);src=root/'example.noteful';out=root/'a.pdf'
    a=stroke(1,[(10,20),(90,20)],width=2)
    b=stroke(2,[(10,60),(90,60)],width=2)
    fixture(src,streams=[a,b],shape=99,include_blank=True)
    result=best_effort(src,out)
    assert result['status']=='partial' and result['strokes']=={1:1,2:1,3:0},result
    assert any(w['page']==1 and 'Element omitted' in w['message'] for w in result['warnings'])
    with fitz.open(out) as d:
        assert len(d)==3 and all('PARTIAL CONVERSION' in p.get_text() and 'Do not grade' in p.get_text() for p in d)
        # The banner occupies a new margin, not the ink area.
        for p,y in [(d[0],20),(d[1],60)]:
            pix=p.get_pixmap();scale=(p.rect.height-52)/100
            assert max(pix.pixel(round(50*scale),round(52+y*scale)))<50
    item=dict(notebook='Example',native_id='example',pdf_path='a.pdf',pages=3,status='partial',source_modified='2026-01-01T00:00:00Z',warnings=result['warnings'])
    png,cache=render(item,root,{})
    assert b'"status": "partial"' in png and b'Element omitted' in png and cache['selected_pages']==[3,2]
    assert latest_pdf_bytes(item,root)==out.read_bytes()
    # Known unsupported color style can be skipped; subsequent supported ink recovered.
    fixture(src,streams=[a+color(1,1,0,style=1)+stroke(3,[(10,40),(90,40)])+color(0,0,0)+b])
    result=best_effort(src,out)
    assert result['status']=='partial' and result['strokes'][1]==2,result
    # Unknown byte boundary: keep validated prefix and other pages, not guessed strokes.
    fixture(src,streams=[a+b'\xf1\x03'+bytes(40)+b,b])
    result=best_effort(src,out)
    assert result['status']=='partial' and result['strokes']=={1:1,2:1},result
    # Deleted strokes remain omitted.
    fixture(src,streams=[stroke(99,[(10,10),(90,10)])+b])
    result=best_effort(src,out)
    assert result['status']=='partial' and result['strokes'][1]==1,result
    # Malformed container must fail without overwriting last good output.
    old=out.read_bytes();src.write_bytes(b'invalid')
    try:best_effort(src,out)
    except ValueError:pass
    else:raise AssertionError('Corrupt source accepted')
    assert out.read_bytes()==old
    fixture(src,streams=[a])
    result=best_effort(src,out)
    assert result['status']=='current' and not result['warnings']
    with fitz.open(out) as d:assert 'PARTIAL CONVERSION' not in d[0].get_text()
print('PASS: partial element and ink recovery, retained page order, visible warnings, metadata, deleted-ink protection, corrupt-source rejection, recovery')
