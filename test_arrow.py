"""Synthetic regression for the observed filled end-arrow variant."""
import math
import fitz
from strict_decoder import render_line
from synthetic_fixture import line_element
with fitz.open() as d:
    p=d.new_page(width=100,height=100)
    e=line_element()
    b=e.get(6);b.get(7).get(8).set(0,1)
    render_line(p,b,(45.,80.,30.,0.,0.),1.,1.)
    head,shaft=p.get_drawings()
    assert head['type']=='f' and head['fill']==(0.,0.,1.) and len(head['items'])==3
    assert abs(head['rect'].width-9)<1e-5 and abs(head['rect'].height-9)<1e-5
    assert abs(head['rect'].x1-60)<1e-5
    assert shaft['lineCap']==(2,2,2) and abs(shaft['rect'].x1-51)<1e-5
    render_line(p,b,(45.,40.,30.,0.,math.pi/2),1.,1.)
    head,shaft=p.get_drawings()[-2:]
    assert abs(head['rect'].y1-55)<1e-5 and abs(shaft['rect'].y1-46)<1e-5
    b.get(7).get(8).set(0,2)
    try:render_line(p,b,(45.,80.,30.,0.,0.),1.,1.)
    except ValueError:pass
    else:raise AssertionError('unknown arrow type accepted')
print('PASS: end arrow triangle, square-capped shaft, rotation, unknown variant rejection')
