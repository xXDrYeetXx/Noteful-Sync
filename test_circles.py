"""Synthetic verification of known solid/dashed circle appearance."""
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import fitz
from strict_decoder import circle_style,render_circle
from synthetic_fixture import f,rec
def body(mode,color=(0.,0.,0.,1.)):
    look=[f(2,32,1.5),f(3,7,rec(f(0,2,mode))),f(4,20,1),f(5,20,1),f(6,20,0),f(8,7,rec(f(0,2,0)))]
    fields=[f(1,2,6),f(22,2,288),f(2,33,(30.,30.))]
    if mode==0:
        look.append(f(7,7,rec(f(0,3,list(color),4))))
    else:
        fields.append(f(5,7,rec(f(1,7,rec(f(0,3,list(color),4))),f(2,2,1),f(3,32,0.))))
    return rec(*fields,f(7,7,rec(*look)))
with fitz.open() as d:
    p=d.new_page(width=100,height=100)
    render_circle(p,body(0,(0.,0.,1.,1.)),(25.,25.,30.,30.,0.),1.,1.)
    render_circle(p,body(1),(75.,75.,30.,30.,math.pi/3),1.,1.)
    a,b=p.get_drawings()
    assert a['color']==(0.,0.,1.) and a['dashes']=='[] 0'
    assert b['color']==(0.,0.,0.) and b['dashes']!='[] 0'
    for shape in (a,b):
        assert shape['fill'] is None and len(shape['items'])==4 and abs(shape['width']-1.5)<1e-5
    assert abs(b['items'][0][1].x-82.5)<1e-4
    for frame,mode in [((25.,25.,30.,20.,0.),0),((25.,25.,30.,30.,0.),2)]:
        try:circle_style(body(mode),frame)
        except ValueError:pass
        else:raise AssertionError('unknown circle variant accepted')
print('PASS: solid and dashed outlines, color, geometry, rotated dash origin, unsupported shape rejection')
