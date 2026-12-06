"""Synthetic package 1.21 fixtures, no user data."""
from pathlib import Path
import struct
import fitz
from noteful_reader.tlv import Field,Record,serialize_record
from noteful_reader.container import Container

def f(k,t,v,flags=0):
    return Field(k,flags,t,v,bytes(8) if flags&8 else None)
def rec(*fields):return Record(list(fields))
def coll(records,ids=None,flags=None):
    ids=ids if ids is not None else [r.get(1) for r in records]
    flags=flags if flags is not None else [1]*len(ids)
    return rec(f(1,5,ids,4),f(2,2,[0]*len(ids),4),f(3,1,flags,4),f(0,7,records,4))
def stroke(sid,points,width=0.5,tool=0,mask=None):
    # Raw short point layout written independently of the imported decoder.
    assert 0<len(points)<=4
    b=b'\xf1\x01'+struct.pack('>QH',sid,tool)+bytes(28)+struct.pack('>dII',width,0,len(points))
    assert len(b)==56
    if tool&2:
        b+=struct.pack('>II',0,len(points)-1)
        b+=b''.join(struct.pack('>2f',*pair) for pair in mask)
    b+=b''.join(struct.pack('>'+str(len(p))+'f',*p) for p in points)
    return b
def color(r,g,b,a=1,style=0):
    return b'\xf1\x02'+struct.pack('>4dH',r,g,b,a,style)+bytes(8)
def line_element(kind=20):
    look=rec(f(7,7,rec(f(0,3,[0.,0.,1.,1.],4))),f(2,32,2.0),f(3,7,rec(f(0,2,0))),f(4,20,1),f(5,20,1),f(6,20,0),f(8,7,rec(f(0,2,0))))
    body=rec(f(22,2,288),f(1,2,kind),f(2,33,(30.,0.)),f(7,7,look,8),f(13,7,rec(f(1,32,[0.,0.,30.,0.],4),f(2,20,[0,1],4)),8))
    return rec(f(1,5,'line'),f(2,7,rec(f(1,32,[45.,80.,30.,0.,0.],4)),8),f(4,18,0,8),f(5,2,0,8),f(6,7,body),f(7,5,'',8),f(8,32,1.,8),f(9,17,0,8),f(10,2,0))
def fixture(path,x=50,*,streams=None,shape=None,deleted=True,include_blank=False):
    did='D'*32;bgid='B'*32;thumbid='T'*32
    with fitz.open() as bg:
        p=bg.new_page(width=100,height=100)
        pdf=bg.tobytes()
        jpg=p.get_pixmap().tobytes('jpeg')
    streams=streams if streams is not None else [stroke(1,[(10,10),(x,60)])]
    if include_blank:streams=list(streams)+[None]
    objects={bgid:pdf,thumbid:jpg}
    pages=[];groups=[]
    for i,stream in enumerate(streams):
        pid=f'P{i:031d}';gid=f'G{i:031d}' if stream is not None else ''
        style=rec(f(0,17,2),f(1,33,(100.,100.)),f(2,1,0),f(3,5,bgid),f(4,5,'paper'),f(5,5,'cb.simpleline'),f(6,5,'{}'),f(7,2,0))
        pages.append(rec(f(1,5,pid),f(2,7,rec(f(0,5,gid),f(2,5,[],4),f(3,5,[],4))),f(4,7,style,8),f(5,5,f'{i:04d}',8),f(6,5,''),f(7,1,0,8),f(9,1,0,8)))
        if gid:
            elements=[line_element(shape)] if shape is not None and i==0 else []
            groups.append(gid)
            objects[gid]=serialize_record(rec(f(1,2,1),f(2,6,stream),f(3,2,[99] if deleted else [],4),f(4,2,[1] if deleted else [],4),f(5,7,coll(elements))))
    # Input collection order is deliberately reversed; position strings determine page order.
    rev=list(reversed(pages));ids=[p.get(1) for p in rev]+['X'*32];flags=[1]*len(rev)+[0]
    layer=rec(f(1,5,'Layer 1',8),f(2,18,0),f(3,5,'',8),f(4,1,0,8),f(5,1,0,8),f(6,3,1.,8),f(7,1,0,8))
    doc=rec(f(1,5,did),f(2,7,coll(rev,ids,flags)),f(3,7,coll([layer],['L'*32],[1])),f(4,7,coll([])),f(5,7,coll([])),f(6,5,''),f(7,7,coll([])),f(8,18,0,8),f(9,2,0),f(10,7,coll([])))
    objects['d:'+did]=serialize_record(doc)
    objects['n:'+did]=serialize_record(rec(f(7,7,rec(f(1,5,thumbid)),8)))
    names=list(objects)
    footer=rec(f(1,3,1.21),f(2,5,[did],4),f(3,5,[bgid,thumbid],4),f(4,5,groups,4),f(10,5,names,4),f(11,2,[],4),f(12,2,[],4))
    Container(footer,objects,names).write(path)
