"""Conservative PDF adapter for native Noteful package 1.21.

Uses MIT-licensed structural/ink parsers (noteful_reader/NOTICE).
Never publishes partial pages when an active object is unrecognized.
"""
from contextlib import ExitStack
from pathlib import Path
import math, struct, json
import fitz
from noteful_reader.container import Container
from noteful_reader.tlv import Record, parse_record
from noteful_reader import ink

def require(ok,msg):
    if not ok: raise ValueError(msg)

def record(r, allowed=None):
    require(isinstance(r,Record) and not r.tail,'Unparsed record data')
    keys=[f.key for f in r.fields]
    require(len(set(keys))==len(keys),'Repeated record field')
    if allowed is not None:
        require(set(keys)<=set(allowed),'Unknown record field')
    for f in r.fields:
        v=f.value
        if isinstance(v,Record): record(v)
        elif isinstance(v,list):
            for item in v:
                if isinstance(item,Record):record(item)
    return r

def collection(r):
    record(r,(0,1,2,3))
    ids,clocks,flags,objects=(r.get(k) or [] for k in (1,2,3,0))
    require(len(ids)==len(clocks)==len(flags) and len(set(ids))==len(ids) and all(f in (0,1) for f in flags),'Invalid collection index')
    actual=[obj.get(1) for obj in objects]
    require(len(set(actual))==len(actual) and set(actual)=={i for i,f in zip(ids,flags) if f==1},'Active object mismatch')
    return objects

def container(path):
    b=Path(path).read_bytes()
    require(len(b)>=20 and b[:4]==b'\xaa\xbb\xcc\xde' and b[-16:-12]==b'\xaa\xbb\xcc\xde','Unrecognized package')
    off,n=struct.unpack('>QI',b[-12:])
    require(4<=off and off+n==len(b)-16,'Invalid footer bounds')
    footer=record(parse_record(b[off:off+n]),(1,2,3,4,10,11,12))
    require(abs(footer.get(1,0)-1.21)<1e-5,'Unsupported package version')
    ids,offsets,sizes=(footer.get(k) or [] for k in (10,11,12))
    require(len(ids)==len(offsets)==len(sizes) and len(set(ids))==len(ids) and len(ids)<100000,'Invalid object index')
    end=4
    for pos,size in sorted(zip(offsets,sizes)):
        require(pos==end and size>=0 and pos+size<=off,'Invalid object extent')
        end=pos+size
    require(end==off and len(footer.get(2) or [])==1,'Invalid document index')
    c=Container.parse(b)
    require(set(ids)==set(c.file_ids())|set(c.record_ids())|{'n:'+c.doc_id,'d:'+c.doc_id},'Unclassified package object')
    return c

def finite(vals):
    return all(isinstance(v,(int,float)) and math.isfinite(v) for v in vals)

def rgba(v):
    require(isinstance(v,(list,tuple)) and len(v)==4 and finite(v) and all(0<=x<=1 for x in v),'Invalid color')
    return tuple(v)

def decode_strokes(rec,w,h):
    record(rec,(1,2,3,4,5))
    data=rec.get(2)
    require(isinstance(data,bytes),'Missing ink stream')
    dead,clocks=rec.get(3) or [],rec.get(4) or []
    require(len(dead)==len(clocks) and len(set(dead))==len(dead),'Invalid stroke tombstones')
    # Validate the stream sequentially before calling the permissive upstream decoder.
    o=0; normalized=bytearray(); extended_ids=set()
    while o<len(data):
        tag=data[o:o+2]
        if tag==ink.COLOR:
            require(o+44<=len(data) and data[o+36:o+44]==bytes(8),'Unknown color record')
            rgba(struct.unpack_from('>4d',data,o+2))
            require(struct.unpack_from('>H',data,o+34)[0]==0,'Unsupported non-pen ink style')
            normalized.extend(data[o:o+44]);o+=44
            continue
        require(tag==ink.STROKE and o+56<=len(data),'Unknown or truncated stroke')
        tool=struct.unpack_from('>H',data,o+10)[0]
        require(tool in (0,1,2,3,18),'Unsupported stroke flags')
        extra=8 if tool==18 else 0
        require(o+56+extra<=len(data),'Truncated extended stroke')
        if extra:require(data[o+36:o+44]==bytes(8),'Unknown extended stroke parameters')
        n=struct.unpack_from('>I',data,o+52+extra)[0]
        require(1<=n<=100000,'Invalid stroke point count')
        require(data[o+36:o+40]==bytes(4) and data[o+48+extra:o+52+extra]==bytes(4),'Unknown stroke parameters')
        dims=3 if tool&1 else 2
        length=56+extra+(8*n if tool&2 else 0)+(4*dims*n if n<=4 else 8*dims+2*dims*n)
        require(o+length<=len(data),'Truncated stroke points')
        if tool&2:
            require(n>1 and struct.unpack_from('>II',data,o+56+extra)==(0,n-1),'Invalid eraser mask length')
        if extra:
            extended_ids.add(data[o+2:o+10])
            # Observed bit-4 variant: eight extra zero bytes before width.
            normalized.extend(data[o:o+10]+struct.pack('>H',2)+data[o+12:o+36]+data[o+44:o+length])
        else:normalized.extend(data[o:o+length])
        o+=length
    require(o==len(data),'Incomplete ink stream')
    out=[]
    ids=set()
    for s in ink.decode(bytes(normalized)):
        if isinstance(s,ink.Opaque):
            require(s.raw.startswith(ink.COLOR) and len(s.raw)==44,'Unrecognized ink record')
            continue
        sid=int.from_bytes(s.id,'big',signed=True)
        require(sid not in ids and sid not in dead,'Duplicate/deleted active stroke')
        ids.add(sid)
        require(finite([s.width]) and 0<s.width<=max(w,h),'Invalid pen width')
        rgba(s.color)
        # Finite off-page coordinates are legitimate; the PDF page boundary clips ink.
        # Retain the full path so boundary-crossing segments are not altered.
        require(s.style==0 and s.points and all(finite(p) and -4*w<=p[0]<=4*w and -4*h<=p[1]<=4*h and 0<=p[2]<=1000 for p in s.points),'Invalid stroke coordinates')
        if s.mask is not None:
            require(len(s.mask)==len(s.points)-1 and all(finite(pair) and all(0<=v<=1 for v in pair) for pair in s.mask),'Invalid eraser mask')
        if s.id in extended_ids:normalize_straightened(s)
        out.append(s)
    return out

def normalize_straightened(s):
    """Narrow support for observed flag 18, confirmed by native PDF vectors.

    Straightened paths remain continuous across interior masks. A terminal
    erased suffix trims the line at (1-b) within its boundary segment,
    with a residual dot for the observed first-segment boundary variant.
    Only the observed monotone, collinear, non-pressure variants are accepted.
    Other extended flag/mask combinations are rejected.
    """
    p=s.points; m=s.mask
    require(s.tool==2 and s.style==0 and m is not None and len(p)>=2
            and len(m)==len(p)-1,'Unsupported straightened stroke')
    dx,dy=p[-1][0]-p[0][0],p[-1][1]-p[0][1]
    length=math.hypot(dx,dy)
    require(length>0,'Degenerate straightened stroke')
    ts=[]
    for x,y,_ in p:
        u,v=x-p[0][0],y-p[0][1]
        require(abs(u*dy-v*dx)/length<=.0001*max(1,length),'Noncollinear extended stroke')
        ts.append((u*dx+v*dy)/length**2)
    require(all(a<=b for a,b in zip(ts,ts[1:])),'Nonmonotone extended stroke')
    cut=len(m)
    while cut>0 and m[cut-1]==(1.,1.):cut-=1
    if cut<len(m):
        require(cut>0 and m[cut-1][0]==1. and 0<m[cut-1][1]<1.
                and all(pair==(0.,0.) for pair in m[:cut-1]),'Unsupported extended suffix mask')
        a,b=p[cut-1],p[cut];t=1-m[cut-1][1]
        end=tuple(x+(y-x)*t for x,y in zip(a,b))
        if cut==1:
            # The native thumbnail for this observed layout shows a single
            # residual dot at the second point, not a partial line.
            s.points=[p[1]]
        else:
            s.points=[p[0],end]
    else:
        require(m[0]==(0.,0.) and m[-1]==(0.,0.) and all(pair==(0.,0.) or
                (0<pair[0]<1 and 0<pair[1]<1 and sum(pair)>=1) for pair in m),
                'Unsupported extended interior mask')
        s.points=[p[0],p[-1]]
    s.mask=None
    s.tool=0

def circle_style(body,frame):
    """Observed native circle records, checked against an official PDF export.

    Style 0: solid outline, explicit stroke RGBA. Style 1: dashed outline,
    RGBA in field 5, not a filled disc. Unknown variants fail closed.
    """
    _,_,w,h,_=frame
    require(w>0 and h>0 and math.isclose(w,h,abs_tol=1e-5,rel_tol=1e-7)
            and all(abs(a-b)<1e-5 for a,b in zip(body.get(2),(w,h))),
            'Unsupported circle geometry')
    look=record(body.get(7),(2,3,4,5,6,7,8))
    width=look.get(2)
    mode=record(look.get(3),(0,)).get(0)
    require(finite([width]) and 0<width<100000 and (look.get(4),look.get(5),look.get(6))==(1,1,0)
            and record(look.get(8),(0,)).get(0)==0,'Unsupported circle appearance')
    keys={f.key for f in body.fields}
    if mode==0:
        require(keys=={1,2,7,22} and look.get(7) is not None,'Unsupported solid circle')
        color=rgba(record(look.get(7),(0,)).get(0))
    elif mode==1:
        require(keys=={1,2,5,7,22} and look.get(7) is None,'Unsupported dashed circle')
        fill=record(body.get(5),(1,2,3))
        require(fill.get(2)==1 and fill.get(3)==0.0,'Unsupported circle dash style')
        color=rgba(record(fill.get(1),(0,)).get(0))
    else:raise ValueError('Unsupported circle stroke style')
    return width,color,mode

def render_circle(page,body,frame,sx,sy):
    width,color,mode=circle_style(body,frame)
    cx,cy,w,h,rot=frame
    rx,ry=w/2,h/2
    # Native export starts at the local rightmost point, proceeding clockwise.
    # Rotation matters for the dash phase even though the outline is circular.
    def xy(x,y):
        return fitz.Point((cx+x*math.cos(rot)-y*math.sin(rot))*sx,
                          (cy+x*math.sin(rot)+y*math.cos(rot))*sy)
    k=4*(math.sqrt(2)-1)/3
    shape=page.new_shape()
    for pts in [
        ((rx,0),(rx,k*ry),(k*rx,ry),(0,ry)),
        ((0,ry),(-k*rx,ry),(-rx,k*ry),(-rx,0)),
        ((-rx,0),(-rx,-k*ry),(-k*rx,-ry),(0,-ry)),
        ((0,-ry),(k*rx,-ry),(rx,-k*ry),(rx,0))
    ]:shape.draw_bezier(*(xy(x,y) for x,y in pts))
    dash=2*width*sx
    shape.finish(color=color[:3],width=width*sx,stroke_opacity=color[3],
                 dashes=f'[{dash:.9g} {dash:.9g}] 0' if mode else None,
                 lineCap=0 if mode else 1,lineJoin=1,closePath=True)
    shape.commit(overlay=True)

def solid_shape_style(body,frame):
    _,_,ew,eh,_=frame
    require(len(body.get(2) or [])==2 and all(abs(a-b)<1e-5 for a,b in zip(body.get(2),(ew,eh))), 'Unsupported shape dimensions')
    look=record(body.get(7),(2,3,4,5,6,7,8))
    color=rgba(record(look.get(7),(0,)).get(0));width=look.get(2)
    require((look.get(4),look.get(5),look.get(6))==(1,1,0) and record(look.get(8),(0,)).get(0)==0 and record(look.get(3),(0,)).get(0)==0 and finite([width]) and 0<width<100000,'Unsupported shape appearance')
    kind=body.get(1);keys={f.key for f in body.fields}
    if kind==3:
        require(keys=={1,2,7,20,22} and body.get(20)==3.0 and ew>0 and eh>0,'Unsupported rounded rectangle')
    else:
        require(keys=={1,2,7,13,22},'Unsupported path shape fields')
        geo=record(body.get(13),(1,2));pts=geo.get(1);cmd=geo.get(2)
        require(isinstance(pts,list) and finite(pts) and all(-1e-5<=v<=lim+1e-5 for v,lim in zip(pts,[ew,eh]*(len(pts)//2))), 'Invalid shape points')
        if kind==12:require(cmd in ([0,1,1,4],[0,1,1,1,4]) and len(pts)==2*(len(cmd)-1),'Unsupported closed polygon')
        elif kind==21:require(cmd==[0,3] and len(pts)==8,'Unsupported cubic path')
        else:raise ValueError('Unsupported path shape')
    return width,color

def draw_solid_shape(page,body,frame,sx,sy):
    width,color=solid_shape_style(body,frame)
    cx,cy,w,h,rot=frame
    def xy(x,y):
        dx,dy=x-w/2,y-h/2
        return fitz.Point((cx+dx*math.cos(rot)-dy*math.sin(rot))*sx,(cy+dx*math.sin(rot)+dy*math.cos(rot))*sy)
    sh=page.new_shape();kind=body.get(1)
    if kind==3:
        # Approximate the native continuous rounded corner with three cubic
        # segments, using the normalized control ratios from a reference export.
        r=min(w,h)*0.125
        corner=[((0,0),(.288,0),(.432,0),(.587,.049)),
                ((.587,.049),(.756,.110),(.890,.244),(.951,.413)),
                ((.951,.413),(1,.568),(1,.712),(1,1))]
        def cv(x,y,i):
            if i==0:return (w-r+x*r,y*r)
            if i==1:return (w-y*r,h-r+x*r)
            if i==2:return (r-x*r,h-y*r)
            return (y*r,r-x*r)
        starts=[(r,0),(w,r),(w-r,h),(0,h-r)]
        for i in range(4):
            sh.draw_line(xy(*starts[i]),xy(*cv(0,0,i)))
            for seg in corner:sh.draw_bezier(*(xy(*cv(x,y,i)) for x,y in seg))
    else:
        pts=body.get(13).get(1);pp=[xy(x,y) for x,y in zip(pts[::2],pts[1::2])]
        if kind==12:sh.draw_polyline(pp+[pp[0]])
        else:sh.draw_bezier(*pp)
    sh.finish(color=color[:3],width=width*sx,stroke_opacity=color[3],lineCap=1,lineJoin=1,closePath=False)
    sh.commit(overlay=True)

def crop_geometry(body,frame):
    geo=record(body.get(12),(1,2));pts=geo.get(1)
    require(geo.get(2)==[0,1,1,1,4] and len(pts)==8 and finite(pts),'Unsupported image crop path')
    x0,y0,x1,y1=pts[0],pts[1],pts[4],pts[5]
    w,h=body.get(2);iw,ih=body.get(11)
    require(finite((w,h,iw,ih)) and w>0 and h>0 and iw>0 and ih>0 and
            pts==[x0,y0,x1,y0,x1,y1,x0,y1] and 0<=x0<x1<=w and 0<=y0<y1<=h,'Invalid rectangular crop')
    require(abs(w/h-iw/ih)<.003 and abs(frame[2]/frame[3]-(x1-x0)/(y1-y0))<.003,'Image crop aspect mismatch')
    return fitz.Rect(x0,y0,x1,y1),w,h

def imported_outline(c,pages):
    """Preserve observed flat native outline records corroborated by embedded PDF TOCs."""
    entries=collection(c.document.get(5))
    if not entries:
        return []
    pages=sorted(pages,key=lambda p:p.get(5))
    byid={p.get(1):(i+1,p.get(4)) for i,p in enumerate(pages)}
    original={}
    ranks=set();targets=set();result=[]
    for entry in entries:
        record(entry,(1,2,3,4,5))
        require([(f.key,f.flags,f.type) for f in entry.fields]==
                [(1,0,5),(2,0,5),(3,8,5),(4,8,5),(5,8,5)],
                'Unsupported outline record fields')
        require(entry.get(3)=='' and entry.get(2) in byid,'Unsupported outline parent or target')
        title,rank=entry.get(4),entry.get(5)
        require(isinstance(title,str) and bool(title) and len(title)<=4096
                and isinstance(rank,str) and bool(rank) and rank not in ranks,
                'Invalid outline title or rank')
        ranks.add(rank)
        page,style=byid[entry.get(2)]
        require(style.get(0)==1,'Outline target is not an imported PDF page')
        bid,idx=style.get(4),style.get(3)
        require(bid in c.file_ids() and isinstance(idx,int) and idx>=0,'Invalid outline source')
        if bid not in original:
            with fitz.open(stream=c.objects[bid],filetype='pdf') as pdf:
                toc=pdf.get_toc()
                require(all(row[0]==1 for row in toc),'Unsupported nested imported outline')
                original[bid]={(row[1],row[2]) for row in toc}
        require((title,idx+1) in original[bid] and (title,page) not in targets,
                'Native outline does not match embedded PDF')
        targets.add((title,page));result.append((rank,[1,title,page]))
    return [row for _,row in sorted(result)]

def validate_element(c,e,w,h,image_refs):
    record(e,(1,2,4,5,6,7,8,9,10))
    require(e.get(4)==0 and e.get(8)==1.0 and e.get(9)==0,'Unsupported element flags')
    frame=record(e.get(2),(1,)).get(1)
    require(isinstance(frame,list) and len(frame)==5 and finite(frame),'Invalid element geometry')
    cx,cy,ew,eh,rotation=frame
    require(0<=ew<=2*w and 0<=eh<=2*h and abs(cx)<=2*w and abs(cy)<=2*h,'Element outside supported geometry')
    body=record(e.get(6),(1,2,5,7,10,11,12,13,20,21,22,24))
    ek=body.get(1)
    require(body.get(22)==288,'Unsupported element version')
    if ek==1:
        require(body.get(21) in (None,0) and body.get(24)==1 and abs(rotation)<1e-6 and ew>0 and eh>0,'Unsupported cropped/rotated image')
        file=body.get(10)
        require(file in image_refs and file in c.file_ids() and c.objects[file].startswith(b'\xff\xd8\xff'),'Invalid image reference')
        if body.get(12):crop_geometry(body,frame)
        return file
    elif ek in (3,12,21):
        solid_shape_style(body,frame)
    elif ek==6:
        circle_style(body,frame)
    elif ek==20:
        require(set(f.key for f in body.fields)=={22,1,2,7,13} and all(abs(a-b)<1e-6 for a,b in zip(body.get(2),(ew,eh))),'Unsupported line geometry')
        look=record(body.get(7),(2,3,4,5,6,7,8));color=rgba(record(look.get(7),(0,)).get(0))
        require((look.get(4),look.get(5),look.get(6))==(1,1,0) and record(look.get(8),(0,)).get(0) in (0,1) and record(look.get(3),(0,)).get(0)==0 and finite([look.get(2)]) and 0<look.get(2)<max(w,h),'Unsupported line appearance')
        geo=record(body.get(13),(1,2));require(geo.get(2)==[0,1],'Unsupported line path');pts=geo.get(1)
        require(len(pts)==4 and finite(pts) and all(-1e-5<=v<=lim+1e-5 for v,lim in zip(pts,(ew,eh,ew,eh))),'Invalid line points')
        if look.get(8).get(0)==1:
            require(math.hypot(pts[2]-pts[0],pts[3]-pts[1])>4.5*look.get(2),'Unsupported short arrow')
    else:
        raise ValueError('Unsupported active element kind '+str(ek))
    return None

def plan(source):
    c=container(source); d=record(c.document,(1,2,3,4,5,6,7,8,9,10))
    require(d.get(1)==c.doc_id,'Document identity mismatch')
    # Single visible layer only, no additional annotation collections.
    lr=record(d.get(3),(0,1,2,3)); layers=lr.get(0) or []
    require(len(lr.get(1))==len(lr.get(2))==len(lr.get(3))==1 and lr.get(3)==[1],'Unsupported layer index')
    require(len(layers)==1 and all(layers[0].get(k,0)==0 for k in (2,4,5,7)) and layers[0].get(6)==1.0,'Unsupported layer configuration')
    record(layers[0],(1,2,3,4,5,6,7))
    for k in (4,7,10):
        require(not collection(d.get(k)),'Unsupported document annotation collection')
    pages=collection(d.get(2))
    require(0<len(pages)<=1000,'Invalid page count')
    ranks=[p.get(5) for p in pages]
    require(all(isinstance(r,str) and r for r in ranks) and len(set(ranks))==len(ranks),'Ambiguous page order')
    imported_outline(c,pages)
    seen=set();used=set();out=[]
    for p in sorted(pages,key=lambda p:p.get(5)):
        record(p,(1,2,4,5,6,7,9))
        require(p.get(7)==0 and p.get(9)==0,'Unsupported page flags')
        style=record(p.get(4),(0,1,2,3,4,5,6,7))
        kind=style.get(0);w,h=style.get(1)
        require(kind in (1,2) and finite((w,h)) and 0<w<100000 and 0<h<100000,'Invalid page style')
        require(style.get(2) in (0,1),'Unknown page style flag')
        if kind==1:
            require(style.get(2)==0,'Unsupported imported page flag')
            bid,idx=style.get(4),style.get(3)
        else:
            require(style.get(5) in ('cb.simpleline','cb.cover'),'Unsupported native paper style')
            bid,idx=style.get(3),0
        require(bid in c.file_ids() and c.objects[bid].startswith(b'%PDF-') and isinstance(idx,int) and idx>=0,'Missing background PDF')
        used.add(bid)
        layer=record(p.get(2),(0,2,3));lid=layer.get(0)
        require(not layer.get(3),'Unsupported additional page objects')
        image_refs=set(layer.get(2) or [])
        strokes=[];elements=[]
        if lid:
            require(lid in c.record_ids() and lid not in seen,'Invalid page ink layer')
            seen.add(lid)
            rec=c.record(lid)
            strokes=decode_strokes(rec,w,h)
            elements=collection(rec.get(5))
        actual_images=set()
        for e in elements:
            file=validate_element(c,e,w,h,image_refs)
            if file is not None:actual_images.add(file);used.add(file)
        require(actual_images==image_refs,'Unmapped page image reference')
        out.append((bid,idx,kind,w,h,strokes,elements))
    require(seen==set(c.record_ids()),'Unmapped annotation records')
    # Each observed package has a separate JPEG thumbnail, not a page element.
    # Confirm that the unused JPEG is explicitly referenced by notebook info.
    unused=set(c.file_ids())-used
    info=record(c.info)
    thumb={record(info.get(7)).get(1)}
    require(unused==thumb and all(c.objects[k].startswith(b'\xff\xd8\xff') for k in unused),'Unmapped file objects')
    return c,out

def render_line(page,body,frame,sx,sy):
    cx,cy,ew,eh,rot=frame
    ax,ay,bx,by=body.get(13).get(1)
    def xy(x,y):
        dx,dy=x-ew/2,y-eh/2
        return fitz.Point((cx+dx*math.cos(rot)-dy*math.sin(rot))*sx,
                          (cy+dx*math.sin(rot)+dy*math.cos(rot))*sy)
    look=body.get(7);color=look.get(7).get(0);width=look.get(2)
    arrow=look.get(8).get(0)
    if arrow==1:
        # Verified native end arrow: filled triangle length 4.5 stroke
        # widths, base width 4.5 widths, square-capped shaft to base center.
        dx,dy=bx-ax,by-ay;length=math.hypot(dx,dy)
        require(length>4.5*width,'Unsupported short arrow')
        ux,uy=dx/length,dy/length
        mx,my=bx-4.5*width*ux,by-4.5*width*uy
        h=2.25*width
        points=[xy(mx-h*uy,my+h*ux),xy(mx+h*uy,my-h*ux),xy(bx,by)]
        sh=page.new_shape()
        sh.draw_polyline(points+[points[0]])
        sh.finish(color=None,fill=color[:3],fill_opacity=color[3],closePath=True)
        sh.commit(overlay=True)
        page.draw_line(xy(ax,ay),xy(mx,my),color=color[:3],stroke_opacity=color[3],
                       width=width*sx,lineCap=2,overlay=True)
    else:
        require(arrow==0,'Unsupported line style')
        page.draw_line(xy(ax,ay),xy(bx,by),color=color[:3],stroke_opacity=color[3],
                       width=width*sx,lineCap=1,overlay=True)

def convert_strict(source,destination):
    c,pages=plan(source)
    return render_planned(c,pages,destination,imported_outline(c,c.document.get(2).get(0)))

def render_planned(c,pages,destination,toc=None):
    from ink_render import render_ink
    stats={};counts={}
    with ExitStack() as stack:
        doc=stack.enter_context(fitz.open())
        pdfs={}
        for index,(bid,idx,kind,w,h,strokes,elements) in enumerate(pages):
            if bid not in pdfs:pdfs[bid]=stack.enter_context(fitz.open(stream=c.objects[bid],filetype='pdf'))
            bg=pdfs[bid]
            require(idx<len(bg) and (kind==1 or len(bg)==1),'Invalid background page index')
            rect=bg[idx].rect
            require(bg[idx].rotation==0,'Unsupported rotated PDF background')
            require(abs(w/h-rect.width/rect.height)<.003,'Background aspect mismatch')
            # Preserve the actual embedded PDF page, including searchable text.
            doc.insert_pdf(bg,from_page=idx,to_page=idx)
            page=doc[-1];sx,sy=page.rect.width/w,page.rect.height/h
            for e in elements:
                body=e.get(6)
                if body.get(1)!=1:continue
                cx,cy,ew,eh,rot=e.get(2).get(1)
                rect=fitz.Rect((cx-ew/2)*sx,(cy-eh/2)*sy,(cx+ew/2)*sx,(cy+eh/2)*sy)
                if body.get(12):
                    crop,iw,ih=crop_geometry(body,e.get(2).get(1))
                    with fitz.open() as image_doc:
                        ip=image_doc.new_page(width=iw,height=ih)
                        ip.insert_image(ip.rect,stream=c.objects[body.get(10)],keep_proportion=False)
                        page.show_pdf_page(rect,image_doc,0,clip=crop,keep_proportion=False,overlay=True)
                else:page.insert_image(rect,stream=c.objects[body.get(10)],keep_proportion=False,overlay=True)
            batch=page.new_shape()
            for s in strokes:
                for run in s.runs():
                    pts=[fitz.Point(x*sx,y*sy) for x,y,_ in run]
                    if not pts:continue
                    if s.tool&1 or s.color[3]!=1.0:
                        # Pressure-sensitive widths and opacity, approximating the
                        # native appearance while preserving all visible segments.
                        for i,(pt,(_,_,pressure)) in enumerate(zip(pts,run)):
                            width=(max(.5,2.1*pressure) if s.tool&1 else 2*s.width)*sx
                            if i:
                                batch.draw_line(pts[i-1],pt)
                                batch.finish(color=s.color[:3],width=width,lineCap=1,lineJoin=1,closePath=False,stroke_opacity=s.color[3])
                            else:
                                batch.draw_circle(pt,width/2)
                                batch.finish(color=None,fill=s.color[:3],fill_opacity=s.color[3])
                    else:render_ink(page,pts,2*s.width*sx,s.color[:3],batch)
            batch.commit(overlay=True)
            for e in elements:
                body=e.get(6)
                if body.get(1) in (3,12,21):
                    draw_solid_shape(page,body,e.get(2).get(1),sx,sy)
                    continue
                if body.get(1)==6:
                    render_circle(page,body,e.get(2).get(1),sx,sy)
                    continue
                if body.get(1)!=20:continue
                render_line(page,body,e.get(2).get(1),sx,sy)
            stats[index+1]=len(strokes)
            counts[index+1]=len(elements)
        if toc:doc.set_toc(toc)
        doc.save(destination,garbage=4,deflate=True)
    print('Decoded strokes by page:',stats)
    print('Decoded elements by page:',counts)
    return stats
