"""Best-effort rendering of structurally verified native packages.

Strict conversion is attempted first. The fallback never guesses object
boundaries or resurrects deleted ink. Unsupported or uncertain objects
are omitted with page-specific warnings. Every partial page has a visible
warning in a separate margin. Invalid package identity/order still fails.
"""
from io import BytesIO
import math,struct
import fitz
from noteful_reader import ink
from noteful_reader.tlv import Record,Field
from strict_decoder import (container,require,finite,record,collection,decode_strokes,
    validate_element,imported_outline,render_planned,convert_strict)

RECOVERABLE=(ValueError,RuntimeError,TypeError,AttributeError,KeyError,IndexError,struct.error)

def shallow(r,allowed=None):
    require(isinstance(r,Record) and not r.tail,'Unparsed record data')
    keys=[f.key for f in r.fields]
    require(len(set(keys))==len(keys),'Repeated record field')
    if allowed is not None:require(set(keys)<=set(allowed),'Unknown record field')
    return r

def active_records(r):
    shallow(r,(0,1,2,3))
    ids,clocks,flags,objects=(r.get(k) or [] for k in (1,2,3,0))
    require(all(isinstance(x,list) for x in (ids,clocks,flags,objects)),'Invalid collection')
    require(len(ids)==len(clocks)==len(flags) and len(set(ids))==len(ids)
            and all(f in (0,1) for f in flags),'Invalid collection index')
    actual=[shallow(o).get(1) for o in objects]
    require(len(set(actual))==len(actual) and set(actual)=={i for i,f in zip(ids,flags) if f==1},'Active object mismatch')
    return objects

def reason(exc):
    return ' '.join(str(exc).split())[:180] or type(exc).__name__

def recover_strokes(rec,w,h,warn):
    try:return decode_strokes(rec,w,h)
    except RECOVERABLE as exc:warn('Ink requires partial recovery: '+reason(exc))
    # The tombstone index must be valid before any active stroke is rendered.
    shallow(rec,(1,2,3,4,5))
    dead,clocks=rec.get(3) or [],rec.get(4) or []
    require(len(dead)==len(clocks) and len(set(dead))==len(dead),'Invalid stroke tombstones')
    data=rec.get(2)
    require(isinstance(data,bytes),'Missing ink stream')
    out=[];ids=set();o=0;color=b'';skipped=0
    while o<len(data):
        tag=data[o:o+2]
        if tag==ink.COLOR and o+44<=len(data):
            color=data[o:o+44];o+=44;continue
        if tag!=ink.STROKE or o+56>len(data):
            warn('Remaining ink omitted: unknown or truncated record boundary');break
        tool=struct.unpack_from('>H',data,o+10)[0]
        if tool not in (0,1,2,3,18):
            warn('Remaining ink omitted: unknown stroke layout');break
        extra=8 if tool==18 else 0
        if o+56+extra>len(data):warn('Remaining ink omitted: truncated header');break
        n=struct.unpack_from('>I',data,o+52+extra)[0]
        if not 1<=n<=100000:warn('Remaining ink omitted: invalid point count');break
        dims=3 if tool&1 else 2
        length=56+extra+(8*n if tool&2 else 0)+(4*dims*n if n<=4 else 8*dims+2*dims*n)
        if o+length>len(data):warn('Remaining ink omitted: truncated points');break
        raw=data[o:o+length];o+=length
        sid=raw[2:10]
        if sid in ids:
            out=[s for s in out if s.id!=sid];skipped+=1;continue
        ids.add(sid)
        single=Record([Field(f.key,f.flags,f.type,color+raw if f.key==2 else f.value,f.clock)
                       for f in rec.fields if f.key!=5])
        try:out.extend(decode_strokes(single,w,h))
        except RECOVERABLE:skipped+=1
    if skipped:warn(str(skipped)+' unsupported, deleted or ambiguous ink record(s) omitted')
    return out

def partial_plan(source):
    c=container(source)
    d=shallow(c.document)
    require(d.get(1)==c.doc_id,'Document identity mismatch')
    pages=active_records(d.get(2))
    require(0<len(pages)<=1000,'Invalid page count')
    ranks=[p.get(5) for p in pages]
    require(all(isinstance(r,str) and r for r in ranks) and len(set(ranks))==len(ranks),'Ambiguous page order')
    warnings=[]
    def warn(page,message):
        entry={'page':page,'message':message}
        if entry not in warnings:warnings.append(entry)
    try:shallow(d,(1,2,3,4,5,6,7,8,9,10))
    except RECOVERABLE as exc:warn(None,'Unknown document metadata: '+reason(exc))
    safe_layer=True
    try:
        lr=record(d.get(3),(0,1,2,3));layers=lr.get(0) or []
        require(len(lr.get(1))==len(lr.get(2))==len(lr.get(3))==1 and lr.get(3)==[1],'Unsupported layer index')
        require(len(layers)==1 and all(layers[0].get(k,0)==0 for k in (2,4,5,7)) and layers[0].get(6)==1.,'Unsupported layer configuration')
        record(layers[0],(1,2,3,4,5,6,7))
    except RECOVERABLE as exc:
        safe_layer=False;warn(None,'Ink and elements omitted: layer visibility cannot be established ('+reason(exc)+')')
    for k in (4,7,10):
        try:require(not active_records(d.get(k)),'Unsupported document annotation collection')
        except RECOVERABLE as exc:warn(None,reason(exc))
    try:toc=imported_outline(c,pages)
    except RECOVERABLE as exc:toc=[];warn(None,'Outline omitted: '+reason(exc))
    specs=[];seen=set();used=set()
    # Shared layer IDs are ambiguous; never render them onto guessed pages.
    counts={}
    for p in pages:
        l=p.get(2);lid=l.get(0) if isinstance(l,Record) else None
        if isinstance(lid,str) and lid:counts[lid]=counts.get(lid,0)+1
    for pn,p in enumerate(sorted(pages,key=lambda p:p.get(5)),1):
        note=lambda msg:warn(pn,msg)
        try:
            shallow(p,(1,2,4,5,6,7,9))
            require(p.get(7)==0 and p.get(9)==0,'Unsupported page flags')
            style=record(p.get(4),(0,1,2,3,4,5,6,7))
            kind=style.get(0);w,h=style.get(1)
            require(kind in (1,2) and finite((w,h)) and 0<w<100000 and 0<h<100000,'Invalid page style')
            require(style.get(2) in (0,1),'Unknown page style flag')
            if kind==1:
                require(style.get(2)==0,'Unsupported imported page flag')
                bid,idx=style.get(4),style.get(3)
            else:
                if style.get(5) not in ('cb.simpleline','cb.cover'):note('Unknown paper style; using embedded PDF background')
                bid,idx=style.get(3),0
            require(bid in c.file_ids() and c.objects[bid].startswith(b'%PDF-') and isinstance(idx,int) and idx>=0,'Missing background PDF')
            with fitz.open(stream=c.objects[bid],filetype='pdf') as bg:
                require(idx<len(bg) and (kind==1 or len(bg)==1),'Invalid background page index')
                rect=bg[idx].rect
                require(bg[idx].rotation==0 and abs(w/h-rect.width/rect.height)<.003,'Unsupported background geometry')
            used.add(bid)
        except RECOVERABLE as exc:
            specs.append(None);note('Page unavailable: '+reason(exc));continue
        strokes=[];elements=[]
        if safe_layer:
            try:
                l=shallow(p.get(2),(0,2,3));lid=l.get(0)
                if l.get(3):note('Additional page objects omitted')
                refs=set(l.get(2) or [])
                actual=set()
                if lid:
                    require(lid in c.record_ids() and counts.get(lid)==1,'Invalid or shared page ink layer')
                    seen.add(lid);rec=shallow(c.record(lid),(1,2,3,4,5))
                    try:strokes=recover_strokes(rec,w,h,note)
                    except RECOVERABLE as exc:note('Ink omitted: '+reason(exc))
                    try:
                        for e in active_records(rec.get(5)):
                            try:
                                file=validate_element(c,e,w,h,refs)
                                elements.append(e)
                                if file is not None:actual.add(file);used.add(file)
                            except RECOVERABLE as exc:note('Element omitted: '+reason(exc))
                    except RECOVERABLE as exc:note('Element collection omitted: '+reason(exc))
                if actual!=refs:note('Unmapped image references omitted')
            except RECOVERABLE as exc:note('Page layer omitted: '+reason(exc))
        specs.append((bid,idx,kind,w,h,strokes,elements))
    if seen!=set(c.record_ids()):warn(None,'Unmapped annotation records omitted')
    # No unreferenced file is rendered. Thumbnail is metadata only.
    try:thumb={record(c.info.get(7)).get(1)}
    except RECOVERABLE:thumb=set()
    if set(c.file_ids())-used-thumb:warn(None,'Unmapped embedded files omitted')
    return c,specs,toc,warnings

def best_effort(source,destination):
    try:
        stats=convert_strict(source,destination)
        return {'status':'current','warnings':[],'strokes':stats}
    except RECOVERABLE as exc:
        strict_reason=reason(exc)
    c,specs,toc,warnings=partial_plan(source)
    warnings.insert(0,{'page':None,'message':'Strict conversion did not pass: '+strict_reason})
    stats={}
    with fitz.open() as out:
        for pn,spec in enumerate(specs,1):
            data=None
            if spec is not None:
                try:
                    buf=BytesIO()
                    stats[pn]=render_planned(c,[spec],buf)[1]
                    data=buf.getvalue()
                except RECOVERABLE as exc:
                    warnings.append({'page':pn,'message':'Page render failed; trying background only: '+reason(exc)})
                    try:
                        buf=BytesIO();render_planned(c,[(*spec[:5],[],[])],buf);data=buf.getvalue()
                    except RECOVERABLE:pass
            if data is None:
                page=out.new_page(width=612,height=840)
                page.insert_text((24,90),'Page content unavailable.',fontsize=15)
            else:
                with fitz.open(stream=data,filetype='pdf') as d:
                    r=d[0].rect;scale=max(1.,min(612/r.width,792/r.height))
                    page=out.new_page(width=max(612,r.width*scale),height=r.height*scale+52)
                    if d[0].get_contents():
                        page.show_pdf_page(fitz.Rect(0,52,r.width*scale,52+r.height*scale),d,0)
            page.draw_rect(fitz.Rect(0,0,page.rect.width,52),color=None,fill=(1,.93,.72),overlay=True)
            page.insert_text((12,20),'PARTIAL CONVERSION - CONTENT MAY BE MISSING',fontsize=13,color=(.55,.18,0))
            page.insert_text((12,38),f'Page {pn}/{len(specs)} - Do not grade or assume complete handwriting. See conversion warnings.',fontsize=9,color=(.35,.12,0))
        if toc:out.set_toc(toc)
        out.set_metadata({'title':'Noteful - partial conversion','subject':'Incomplete rendering; do not use for grading. See revision metadata for warnings.'})
        out.save(destination,garbage=4,deflate=True)
    return {'status':'partial','warnings':warnings,'strokes':stats}
