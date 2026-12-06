"""Synthetic tests for known shape, image-crop and straightened-ink variants."""
from pathlib import Path
from tempfile import TemporaryDirectory
import math,struct
import fitz
from strict_decoder import draw_solid_shape,crop_geometry,decode_strokes,solid_shape_style
from synthetic_fixture import rec,f,coll,stroke
from noteful_reader.ink import Stroke,encode_stroke

def look():
    return rec(f(7,7,rec(f(0,3,[0.,0.,0.,1.],4))),f(2,32,2.),f(3,7,rec(f(0,2,0))),
        f(4,20,1),f(5,20,1),f(6,20,0),f(8,7,rec(f(0,2,0))))
def body(kind,w,h,*extra):
    return rec(f(1,2,kind),f(22,2,288),f(2,33,(w,h)),f(7,7,look()),*extra)
with fitz.open() as d:
    p=d.new_page(width=120,height=120)
    b=body(3,30.,60.,f(20,32,3.))
    draw_solid_shape(p,b,(40.,25.,30.,60.,math.pi/2),1.,1.)
    a=p.get_drawings()[-1]
    assert len(a['items'])==16 and abs(a['rect'].width-60)<.001 and abs(a['rect'].height-30)<.001
    b=body(12,10.,10.,f(13,7,rec(f(1,32,[0.,0.,10.,0.,5.,10.],4),f(2,20,[0,1,1,4],4))))
    draw_solid_shape(p,b,(15.,80.,10.,10.,0.),1.,1.)
    a=p.get_drawings()[-1];assert len(a['items'])==3 and a['items'][-1][-1]==a['items'][0][1]
    b=body(21,30.,20.,f(13,7,rec(f(1,32,[0.,20.,10.,0.,20.,0.,30.,20.],4),f(2,20,[0,3],4))))
    draw_solid_shape(p,b,(80.,75.,30.,20.,0.),1.,1.)
    a=p.get_drawings()[-1];assert len(a['items'])==1 and a['items'][0][0]=='c'
    crop=rec(f(2,33,(100.,100.)),f(11,33,(200.,200.)),f(12,7,rec(f(1,32,[0.,20.,100.,20.,100.,60.,0.,60.],4),f(2,20,[0,1,1,1,4],4))))
    clip,w,h=crop_geometry(crop,(60.,60.,100.,40.,0.));assert clip==fitz.Rect(0,20,100,60)
    # The original JPEG is placed at the full uncropped extent; only its
    # requested source rectangle is visible on the destination page.
    with fitz.open() as im:
        q=im.new_page(width=100,height=100)
        q.draw_rect(fitz.Rect(0,0,100,20),fill=(1,0,0),color=None)
        q.draw_rect(fitz.Rect(0,20,100,60),fill=(0,1,0),color=None)
        q.draw_rect(fitz.Rect(0,60,100,100),fill=(0,0,1),color=None)
        p.show_pdf_page(fitz.Rect(10,100,110,140),im,0,clip=clip,keep_proportion=False)
        assert p.get_pixmap().pixel(60,110)==(0,255,0)
    for frame in [(0,0,90.,40.,0.),(0,0,100.,40.,0.)]:
        if frame[2]==100:
            crop.get(12).set(2,[0,1,1,3,4])
        try:crop_geometry(crop,frame)
        except ValueError:pass
        else:raise AssertionError('Invalid crop accepted')

def extended(points,mask,extra=bytes(8)):
    s=Stroke([(x,y,1.) for x,y in points],tool=2,mask=mask,id=bytes.fromhex('0000000000000001'),clocks=(bytes(8),)*3)
    b=encode_stroke(s)
    return b[:10]+struct.pack('>H',18)+b[12:36]+extra+b[36:]
def layer(data):
    return rec(f(1,2,1),f(2,6,data),f(3,2,[],4),f(4,2,[],4),f(5,7,coll([])))
pts=[(10.,10.),(20.,10.),(30.,10.),(40.,10.),(50.,10.)]
a=decode_strokes(layer(extended(pts,[(0.,0.),(.75,.5),(0.,0.),(0.,0.)])),100.,100.)[0]
assert a.points==[(10.,10.,1.),(50.,10.,1.)] and a.mask is None
a=decode_strokes(layer(extended(pts,[(0.,0.),(1.,.5),(1.,1.),(1.,1.)])),100.,100.)[0]
assert abs(a.points[-1][0]-25)<.001 and a.mask is None
# Same terminal suffix layout with its boundary at segment zero.
a=decode_strokes(layer(extended(pts,[(1.,.5),(1.,1.),(1.,1.),(1.,1.)])),100.,100.)[0]
assert len(a.points)==1 and abs(a.points[0][0]-20)<.001 and a.points[0][1:]==(10.,1.) and a.mask is None
for data in [extended(pts,[(0.,0.)]*4,extra=b'\x01'+bytes(7)),extended(pts,[(1.,1.)]*4),extended([(10.,10.),(20.,20.),(30.,10.),(40.,10.),(50.,10.)],[(0.,0.)]*4)]:
    try:decode_strokes(layer(data),100.,100.)
    except ValueError:pass
    else:raise AssertionError('Unverified extended variant accepted')
print('PASS: rounded rectangle, closed polygon, cubic path, image clipping, observed extended straightened-ink masks, invalid variant rejection')
