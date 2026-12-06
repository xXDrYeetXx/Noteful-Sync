#!/usr/bin/env python3
"""Experimental converter for the Noteful AA BB CC DE export layout observed in one sample.
Requires PyMuPDF, NumPy and SciPy (pip install pymupdf numpy scipy). Preserves the embedded PDF's original page order.
Supports observed f1 01 pen strokes and type-20 straight-line shape objects.
Supports observed extended flag-2 pen strokes and decodes stored pen widths.
Other shape types and freehand colors are not verified. Uses shape-preserving
cubic interpolation as an approximation to Noteful’s proprietary ink outline.
Tested on one seven-page notebook against its official PDF export.
"""
import argparse
from pathlib import Path
import struct
import re
import math
import fitz
import numpy as np
from scipy.interpolate import PchipInterpolator

def unpack(fmt, data, pos):
    return struct.unpack_from('>' + fmt, data, pos)


def expect(data, pos, tag):
    if data[pos:pos+len(tag)] != tag:
        raise ValueError(f'Unexpected field at {pos}: expected {tag.hex()}')
    return pos+len(tag)

def shape_records(data, pos):
    """Decode the observed field-5 shape collection after stroke tombstones."""
    for tag in (b'\x00\x03\x04\x02', b'\x00\x04\x04\x02'):
        pos=expect(data,pos,tag)
        n,=unpack('I',data,pos); pos+=4+8*n
    pos=expect(data,pos,b'\x00\x05\x00\x07')
    length,=unpack('I',data,pos); pos+=4
    if pos+length != len(data): raise ValueError('Unexpected shape collection length')
    end=pos+length
    pos=expect(data,pos,b'\x00\x01\x04\x05')
    n,=unpack('I',data,pos); pos+=4
    ids=[]
    for _ in range(n):
        size,=unpack('I',data,pos); pos+=4
        ids.append(data[pos:pos+size]); pos+=size
    pos=expect(data,pos,b'\x00\x02\x04\x02')
    count,=unpack('I',data,pos); pos+=4
    if count!=n: raise ValueError('Shape timestamp count mismatch')
    pos+=8*count
    pos=expect(data,pos,b'\x00\x03\x04\x01')
    count,=unpack('I',data,pos); pos+=4
    if count!=n: raise ValueError('Shape flag count mismatch')
    flags=data[pos:pos+count]; pos+=count
    pos=expect(data,pos,b'\x00\x00\x04\x07')
    count,=unpack('I',data,pos); pos+=4
    if count!=n: raise ValueError('Shape object count mismatch')
    for _ in range(count):
        size,=unpack('I',data,pos); pos+=4
        if pos+size>end: raise ValueError('Truncated shape record')
        r=data[pos:pos+size]; pos+=size
        q=expect(r,0,b'\x00\x01\x00\x05')
        l,=unpack('I',r,q); q+=4
        id=r[q:q+l]; q+=l
        if id not in ids: raise ValueError('Unknown shape ID')
        yield id,flags[ids.index(id)],r,q
    if pos!=end: raise ValueError('Unexpected data after shape objects')

def render_shapes(page,data,end,sx,sy):
    count=0
    for id,flag,r,q in shape_records(data,end):
        # Outer geometry: page origin x/y, bounding width/height, rotation.
        q=expect(r,q,b'\x00\x02\x08\x07')
        size,=unpack('I',r,q); q+=4
        g=r[q:q+size]; j=expect(g,0,b'\x00\x01\x04\x20\x00\x00\x00\x05')
        x,y,w,h,rotation=unpack('5d',g,j)
        # Nested geometry field 6: version, shape type, size, style, endpoints.
        key=b'\x00\x06\x00\x07'; j=r.index(key,q+size)+4
        length,=unpack('I',r,j); j+=4
        g=r[j:j+length]
        j=expect(g,0,b'\x00\x16\x00\x02'); version,=unpack('Q',g,j); j+=8
        j=expect(g,j,b'\x00\x01\x00\x02'); kind,=unpack('Q',g,j); j+=8
        if flag!=1 or version!=288 or kind!=20 or abs(rotation)>1e-9:
            print(f'Warning: unsupported shape {id.decode(errors="replace")} type={kind} flag={flag} version={version} rotation={rotation}')
            continue
        j=expect(g,j,b'\x00\x02\x08\x21'); gw,gh=unpack('2d',g,j)
        if not all(math.isfinite(v) for v in (x,y,w,h,gw,gh)) or not (math.isclose(w,gw,abs_tol=1e-7) and math.isclose(h,gh,abs_tol=1e-7)):
            raise ValueError('Inconsistent line bounds')
        j=g.index(b'\x00\x0d\x08\x07',j+16)+4
        l,=unpack('I',g,j); j+=4
        e=g[j:j+l]; j=expect(e,0,b'\x00\x01\x04\x20\x00\x00\x00\x04')
        ax,ay,bx,by=unpack('4d',e,j)
        if not all(math.isfinite(v) for v in (ax,ay,bx,by)) or not all(-1e-6<=v<=limit+1e-6 for v,limit in ((ax,w),(bx,w),(ay,h),(by,h))):
            raise ValueError('Line endpoints outside shape bounds')
        # Position is the center of the geometry's bounding box, not its top-left.
        style_key=b'\x00\x02\x00\x20'
        sw,=unpack('d',g,g.index(style_key)+len(style_key))
        rgba_key=b'\x00\x00\x04\x03\x00\x00\x00\x04'
        rgba=unpack('4f',g,g.index(rgba_key)+len(rgba_key))
        page.draw_line(fitz.Point((x-w/2+ax)*sx,(y-h/2+ay)*sy),fitz.Point((x-w/2+bx)*sx,(y-h/2+by)*sy),color=rgba[:3],stroke_opacity=rgba[3],width=sw*sx,lineCap=1,overlay=True)
        count+=1
    return count

def render_ink(page, pts, width, ink=(0,0,0), batch=None):
    """Smooth the stored centerline with shape-preserving cubic vector paths.

    No reference PDF is used. Noteful's exact filled-outline algorithm remains
    unknown, so this reconstructs constant-radius ink from the original points.
    """
    if not math.isfinite(width) or width <= 0:
        raise ValueError('Invalid stored pen width')
    p=np.array([(pt.x,pt.y) for pt in pts])
    s=np.r_[0,np.cumsum(np.linalg.norm(np.diff(p,axis=0),axis=1))]
    keep=np.r_[True,np.diff(s)>1e-5]; p=p[keep]; s=s[keep]
    shape = batch if batch is not None else page.new_shape()
    if len(p)==1:
        shape.draw_circle(fitz.Point(*p[0]),width/2)
        shape.finish(color=None,fill=ink)
    elif len(p)<4:
        shape.draw_polyline([fitz.Point(*v) for v in p])
        shape.finish(color=ink,width=width,lineCap=1,lineJoin=1,closePath=False)
    else:
        d=PchipInterpolator(s,p,axis=0).derivative()(s)
        h=np.diff(s)[:,None]
        c1=p[:-1]+d[:-1]*h/3
        c2=p[1:]-d[1:]*h/3
        for a,b,c,e in zip(p[:-1],c1,c2,p[1:]):
            shape.draw_bezier(*(fitz.Point(*v) for v in (a,b,c,e)))
        shape.finish(color=ink,width=width,lineCap=1,lineJoin=1,closePath=False)
    if batch is None:
        shape.commit(overlay=True)


def repeated_blank_pages(meta, sections, doc):
    """One shared Blank background, one active layer, no secondary groups."""
    if len(doc) != 1 or meta[:8] != bytes.fromhex('0001000500000020'):
        return None
    if meta[40:44] != bytes.fromhex('00020007'):
        return None
    end = 48 + unpack('I', meta, 44)[0]
    collection = meta[48:end]
    if collection[:4] != bytes.fromhex('00010405'):
        return None
    count, = unpack('I', collection, 4)
    if not 2 <= count <= 1000:
        return None
    pos = 8
    ids = []
    for _ in range(count):
        pos = expect(collection, pos, bytes.fromhex('00000020'))
        ids.append(collection[pos:pos+32])
        pos += 32
    if len(set(ids)) != count:
        raise ValueError('Duplicate page IDs')
    size = struct.pack('>I', count)
    pos = expect(collection, pos, bytes.fromhex('00020402') + size) + 8*count
    pos = expect(collection, pos, bytes.fromhex('00030401') + size + b'\x01'*count)
    pos = expect(collection, pos, bytes.fromhex('00000407') + size)
    if meta[end:end+4] != bytes.fromhex('00030007') or meta[end+8:end+16] != bytes.fromhex('0001041200000001'):
        raise ValueError('Expected a single template layer')
    pdf_id = next(k for k,v in sections.items() if v.startswith(b'%PDF-'))
    pages = {}
    for page_id in ids:
        length, = unpack('I', collection, pos)
        rec = collection[pos+4:pos+4+length]
        pos += 4+length
        q = expect(rec, 0, bytes.fromhex('0001000500000020') + page_id + bytes.fromhex('00020007'))
        length, = unpack('I', rec, q)
        group = rec[q+4:q+4+length]
        expect(group, 0, bytes.fromhex('00000005'))
        n, = unpack('I', group, 4)
        gid = group[8:8+n]
        if n not in (0,32) or group[8+n:] != bytes.fromhex('00020405000000000003040500000000'):
            raise ValueError('Unsupported secondary annotations')
        if gid and (gid not in sections or not sections[gid].startswith(bytes.fromhex('00010002')) or sections[gid][12:16] != bytes.fromhex('00020006')):
            raise ValueError('Invalid template pen group')
        q = expect(rec, q+4+length, bytes.fromhex('00040807'))
        slen, = unpack('I', rec, q)
        style = rec[q+4:q+4+slen]
        w = expect(style, 0, bytes.fromhex('00000011000200010021'))
        cw,ch = unpack('dd',style,w)
        if not (0 < cw < 100000 and 0 < ch < 100000 and abs(cw/ch-doc[0].rect.width/doc[0].rect.height)<1e-5):
            raise ValueError('Invalid template dimensions')
        expect(style, w+16, bytes.fromhex('00020001000003000500000020') + pdf_id)
        if b'cb.simpleline' not in style or b'"name":"Blank"' not in style:
            raise ValueError('Unverified native paper')
        q = expect(rec, q+4+slen+8, bytes.fromhex('00050805'))
        n, = unpack('I',rec,q)
        rank = rec[q+4:q+4+n]
        if not rank or rank in pages or len(rank)!=n:
            raise ValueError('Ambiguous template page order')
        pages[rank]=(gid,cw,ch)
    if pos != len(collection):
        raise ValueError('Unexpected template page data')
    mapping = {}
    for index,rank in enumerate(sorted(pages)):
        gid,cw,ch = pages[rank]
        if gid:
            if gid in mapping:
                raise ValueError('Repeated pen group')
            mapping[gid]=(index,cw,ch)
    for k,v in sections.items():
        if k not in mapping and k != pdf_id and not k.startswith((b'd:',b'n:')) and not v.startswith(b'\xff\xd8\xff'):
            raise ValueError('Unrecognized template attachment')
    if not mapping:
        raise ValueError('No handwriting yet on repeated blank paper')
    for _ in range(count-1):
        doc.fullcopy_page(0)
    return mapping

def mixed_pdf_pages(meta, sections):
    """Strict observed layout: imported PDF pages and white Blank paper."""
    def field(data,p,tag):
        p=expect(data,p,bytes.fromhex(tag))
        n,=unpack('I',data,p)
        value=data[p+4:p+4+n]
        if len(value)!=n: raise ValueError('Truncated field')
        return value,p+4+n
    _,p=field(meta,0,'00010005')
    coll,p=field(meta,p,'00020007')
    q=expect(coll,0,bytes.fromhex('00010405'))
    count,=unpack('I',coll,q); q+=4
    if not 1<=count<=1000: raise ValueError('Invalid page count')
    ids=[]
    for _ in range(count):
        n,=unpack('I',coll,q);q+=4
        if n!=32: raise ValueError('Unexpected page ID size')
        ids.append(coll[q:q+n]);q+=n
    if len(set(ids))!=count: raise ValueError('Duplicate page IDs')
    q=expect(coll,q,bytes.fromhex('00020402')+struct.pack('>I',count))+8*count
    q=expect(coll,q,bytes.fromhex('00030401')+struct.pack('>I',count))
    flags=coll[q:q+count];q+=count
    if any(f not in (0,1) for f in flags): raise ValueError('Unknown page flags')
    active={id for id,f in zip(ids,flags) if f==1}
    q=expect(coll,q,bytes.fromhex('00000407')+struct.pack('>I',len(active)))
    if meta[p:p+4]!=bytes.fromhex('00030007') or meta[p+8:p+16]!=bytes.fromhex('0001041200000001'):
        raise ValueError('Unsupported mixed PDF layer layout')
    pdfs={k:fitz.open(stream=v,filetype='pdf') for k,v in sections.items() if v.startswith(b'%PDF-')}
    pages={}; used=set(); seen=set(); group_ids=set()
    for _ in range(len(active)):
        n,=unpack('I',coll,q);rec=coll[q+4:q+4+n];q+=4+n
        pid,j=field(rec,0,'00010005')
        if pid not in active or pid in seen: raise ValueError('Unverified active page ID')
        seen.add(pid)
        group,j=field(rec,j,'00020007')
        gid,g=field(group,0,'00000005')
        if group[g:]!=bytes.fromhex('00020405000000000003040500000000'): raise ValueError('Unsupported secondary annotations')
        if gid:
            if len(gid)!=32 or gid in group_ids or gid not in sections: raise ValueError('Invalid pen group')
            group_ids.add(gid)
        style,j=field(rec,j,'00040807')
        k=expect(style,0,bytes.fromhex('00000011000100010021')) if style.startswith(bytes.fromhex('00000011000100010021')) else expect(style,0,bytes.fromhex('00000011000200010021'))
        cw,ch=unpack('dd',style,k);k+=16
        k=expect(style,k,bytes.fromhex('0002000100'))
        if style[k:k+4]==bytes.fromhex('00030002'):
            idx,=unpack('Q',style,k+4)
            pdfid,k=field(style,k+12,'00040005')
            if style[k:k+4]!=bytes.fromhex('00050002') or len(style)!=k+12: raise ValueError('Unknown imported PDF style')
        else:
            pdfid,k=field(style,k,'00030005')
            _,k=field(style,k,'00040005')
            kind,k=field(style,k,'00050005')
            props,k=field(style,k,'00060005')
            import json
            props=json.loads(props)
            if kind!=b'cb.simpleline' or props.get('name')!='Blank' or props.get('pc')!=16777215 or props.get('type')!=0 or len(pdfs.get(pdfid,[]))!=1 or style[k:k+4]!=bytes.fromhex('00070002') or len(style)!=k+12:
                raise ValueError('Unverified mixed native paper')
            idx=0
        if pdfid not in pdfs or not 0<=idx<len(pdfs[pdfid]): raise ValueError('Invalid PDF reference')
        rect=pdfs[pdfid][idx].rect
        if not (0<cw<100000 and 0<ch<100000 and abs(cw/ch-rect.width/rect.height)<.003): raise ValueError('Canvas/PDF aspect mismatch')
        rank,j=field(rec,j+8,'00050805')
        if not rank or rank in pages: raise ValueError('Ambiguous page order')
        pages[rank]=(pdfid,idx,gid,cw,ch)
        used.add(pdfid)
    if q!=len(coll) or seen!=active or used!=set(pdfs): raise ValueError('Unmapped page or PDF')
    for k,v in sections.items():
        if k not in used and k not in group_ids and not k.startswith((b'd:',b'n:')) and not v.startswith(b'\xff\xd8\xff'):
            raise ValueError('Unrecognized mixed attachment')
    doc=fitz.open();mapping={}
    for i,rank in enumerate(sorted(pages)):
        pdfid,idx,gid,cw,ch=pages[rank]
        doc.insert_pdf(pdfs[pdfid],from_page=idx,to_page=idx)
        if gid: mapping[gid]=(i,cw,ch)
    for d in pdfs.values():d.close()
    return doc,mapping

def convert(source, destination):
    b = Path(source).read_bytes()
    if b[:4] != b'\xaa\xbb\xcc\xde' or b[-16:-12] != b'\xaa\xbb\xcc\xde':
        raise ValueError('Unrecognized Noteful signature')
    footer, footer_size = unpack('QI', b, len(b)-12)
    if footer + footer_size != len(b)-16:
        raise ValueError('Invalid footer range')
    f = b[footer:footer+footer_size]
    # Footer fields 10, 11, 12: matching names, offsets, lengths.
    pattern = b'\x00\x0a\x04\x05'
    pos = f.index(pattern)+4
    count, = unpack('I', f, pos); pos += 4
    names=[]
    for _ in range(count):
        size, = unpack('I', f, pos); pos += 4
        names.append(f[pos:pos+size]); pos += size
    if f[pos:pos+8] != b'\x00\x0b\x04\x02'+struct.pack('>I', count):
        raise ValueError('Unsupported footer offsets')
    pos += 8; offsets = unpack(f'{count}Q', f, pos); pos += 8*count
    if f[pos:pos+8] != b'\x00\x0c\x04\x02'+struct.pack('>I', count):
        raise ValueError('Unsupported footer lengths')
    pos += 8; lengths = unpack(f'{count}Q', f, pos)
    sections = {name:b[off:off+size] for name,off,size in zip(names,offsets,lengths)}
    pdfs=[v for v in sections.values() if v.startswith(b'%PDF-')]
    meta=next(v for k,v in sections.items() if k.startswith(b'd:'))
    if len(pdfs)>1:
        doc,mapping=mixed_pdf_pages(meta,sections)
        fallback=None
    elif len(pdfs)==1:
        doc=fitz.open(stream=pdfs[0],filetype='pdf')
        # Page metadata array in the document record (d:...).
        # Page collection is field 2 of the document, with an object-array field
        # 0. Use its full tag and count, not a three-byte substring.
        page_count=len(doc)
        key=b'\x00\x00\x04\x07'+struct.pack('>I',page_count)
        candidates=[]
        for m in re.finditer(re.escape(key),meta):
            pos=m.end(); candidate={}
            try:
                for page_number in range(page_count):
                    n,=unpack('I',meta,pos);pos+=4
                    r=meta[pos:pos+n];pos+=n
                    if len(r)!=n or not r.startswith(b'\x00\x01\x00\x05'):raise ValueError('Not page record')
                    q=r.index(b'\x00\x02\x00\x07')+8
                    if r[q:q+4]!=b'\x00\x00\x00\x05': raise ValueError('Unexpected stroke group field')
                    q+=4; length,=unpack('I',r,q);q+=4
                    ids=[r[q:q+length]] if length else []
                    key2=b'\x00\x01\x00\x21';q=r.index(key2)+len(key2)
                    cw,ch=unpack('dd',r,q)
                    if not (0<cw<100000 and 0<ch<100000):raise ValueError('Invalid canvas')
                    # Original PDF imports carry an explicit page index; generated
                    # paper templates use record order and an optional PDF ID.
                    marker=b'\x00\x03\x00\x02'
                    k=r.find(marker,q+16)
                    index=page_number if k<0 else unpack('Q',r,k+4)[0]
                    if not 0<=index<page_count:raise ValueError('Invalid PDF page index')
                    for id in ids:
                        if id not in sections:raise ValueError('Unknown group')
                        candidate[id]=(index,cw,ch)
                candidates.append(candidate)
            except (ValueError,struct.error):continue
        fallback = None
        if not candidates and len(doc)==1:
            fallback = repeated_blank_pages(meta,sections,doc)
            if fallback is not None:
                candidates.append(fallback)
        if len(candidates)!=1:raise ValueError(f'Page record array ambiguous or absent: {len(candidates)} candidates')
        mapping=candidates[0]
    else:
        raise ValueError('Expected an embedded PDF')
    stats={}
    shape_stats={}
    for id,data in sections.items():
        if not data.startswith(b'\x00\x01\x00\x02') or data[12:16]!=b'\x00\x02\x00\x06':continue
        if id not in mapping: raise ValueError('Unmapped pen stroke section')
        page_index,cw,ch=mapping[id]; page=doc[page_index]
        size,=unpack('I',data,16); pos=20; end=pos+size
        sx,sy=page.rect.width/cw,page.rect.height/ch
        strokes=0
        # Only the precise style prefix observed on the shared Blank template.
        prefix = bytes.fromhex('f102') + struct.pack('>4d',1,1,1,1) + bytes(10)
        ink = (0,0,0)
        if fallback is not None:
            if not data.startswith(prefix, pos):
                raise ValueError('Unverified pen style on shared paper')
            if max(page.get_pixmap(clip=fitz.Rect(10,10,600,780),matrix=fitz.Matrix(0.1,0.1),colorspace=fitz.csGRAY).samples)>32:
                raise ValueError('Expected dark paper for white ink')
            ink = (1,1,1)
            pos += len(prefix)
            if pos >= end:
                raise ValueError('Style prefix without pen strokes')
        batch=page.new_shape()
        while pos<end:
            if data[pos:pos+2]!=b'\xf1\x01':raise ValueError(f'Unsupported stroke at {pos}')
            flag,=unpack('H',data,pos+10)
            if flag not in (0,2): raise ValueError('Unknown stroke flag')
            n,=unpack('I',data,pos+52)
            if n<1:raise ValueError('Empty stroke')
            q=pos+56
            if flag==2:
                # Extended record: count of auxiliary 8-byte segment entries,
                # followed by those entries and two float parameters.
                count,=unpack('Q',data,q)
                if count!=n-1:raise ValueError('Unsupported extended stroke layout')
                q+=8+8*count
            if n<=4:
                coords=unpack(f'{2*n}f',data,q); points=list(zip(coords[::2],coords[1::2])); length=q-pos+8*n
            else:
                x,w,y,h=unpack('4f',data,q)
                coords=unpack(f'{2*n}H',data,q+16)
                points=[(x+w*u/65535,y+h*v/65535) for u,v in zip(coords[::2],coords[1::2])];length=q-pos+16+4*n
            if any(not math.isfinite(x) or not math.isfinite(y) or x < -5 or y < -5 or x>cw+5 or y>ch+5 for x,y in points):raise ValueError('Stroke points outside canvas')
            pts=[fitz.Point(x*sx,y*sy) for x,y in points]
            # Stored pen radius, in canvas units.
            radius,=unpack('d',data,pos+40)
            width=2*radius*sx
            render_ink(page,pts,width,ink,batch)
            pos+=length; strokes+=1
        if pos!=end: raise ValueError('Stroke section length mismatch')
        batch.commit(overlay=True)
        stats[page_index+1]=stats.get(page_index+1,0)+strokes
        shape_stats[page_index+1]=render_shapes(page,data,end,sx,sy)
    if not stats:raise ValueError('No supported annotation sections found')
    doc.save(destination,garbage=4,deflate=True)
    print('Recovered strokes by original PDF page:',stats)
    print('Recovered straight-line shapes by original PDF page:',shape_stats)
    return stats

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('source');p.add_argument('destination');a=p.parse_args();convert(a.source,a.destination)
