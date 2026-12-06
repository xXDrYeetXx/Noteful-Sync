"""Read-only renderer for the newest verified native revision."""
import datetime as dt
import hashlib
import json
import struct
import zlib
from pathlib import Path
import fitz

NAME = 'latest-two.png'
META = 'recent.json'
PDF_NAME = 'latest_note.pdf'
VERSION = 4

def document_identity(path):
    # Read footer section names; the native document UUID survives Drive ID replacement.
    b=path.read_bytes()
    if b[:4]!=bytes.fromhex('aabbccde') or b[-16:-12]!=bytes.fromhex('aabbccde'):
        return None
    off,size=struct.unpack_from('>QI',b,len(b)-12)
    if off+size!=len(b)-16:return None
    f=b[off:off+size]
    pos=f.index(bytes.fromhex('000a0405'))+4
    n,=struct.unpack_from('>I',f,pos);pos+=4
    if n>10000:return None
    found=[]
    for _ in range(n):
        length,=struct.unpack_from('>I',f,pos);pos+=4
        name=f[pos:pos+length];pos+=length
        if name.startswith(b'd:') and len(name)==34 and all(c in b'0123456789ABCDEFabcdef' for c in name[2:]):
            found.append(name.decode())
    return found[0] if len(found)==1 else None

def newest(records):
    if not records:
        return None
    def stamp(r):
        return dt.datetime.fromisoformat(r['source_modified'].replace('Z','+00:00'))
    top = max(map(stamp, records))
    found = [r for r in records if stamp(r)==top]
    return found[0] if len(found)==1 else None

def encode(data, meta):
    # Include machine-readable provenance and a visible header.
    payload=b'Noteful\0'+json.dumps(meta,sort_keys=True).encode('ascii')
    chunk=b'tEXt'+payload
    return data[:-12]+struct.pack('>I',len(payload))+chunk+struct.pack('>I',zlib.crc32(chunk))+data[-12:]

def render(item, root, previous):
    info={k:item.get(k) for k in ('notebook','source_modified','source_md5','pdf_source_sha256','pdf_sha256','status','pdf_path','native_id','document_id','warnings')}
    info['preview_version']=VERSION
    # Native document UUID distinguishes duplicate names across Drive file replacements.
    identity=item.get('document_id') or item.get('native_id') or item['notebook']
    histories=dict(previous.get('histories',{}))
    old=histories.get(identity,{}) or histories.get(item.get('native_id'),{})
    if not old and previous.get('key',{}).get('native_id')==item.get('native_id') and previous.get('key',{}).get('notebook')==item['notebook']:
        old={'hashes':previous.get('hashes',[]),'order':[previous['page']-1] if previous.get('page') else []}
    cache={'key':info.copy(),'histories':histories}
    doc=fitz.open()
    if item['status'] in ('current','partial'):
        with fitz.open(root/item['pdf_path']) as src:
            if not len(src) or len(src)!=item['pages']:
                raise ValueError('Invalid preview page count')
            # Partial PDFs wrap content in Form XObjects; hash rendered pixels
            # rather than identical wrapper drawing commands.
            hashes=[hashlib.sha256(p.get_pixmap(matrix=fitz.Matrix(.5,.5),alpha=False).samples
                      if item['status']=='partial' else p.read_contents()).hexdigest() for p in src]
            prior=old.get('hashes',[])
            order=[i for i in old.get('order',[]) if isinstance(i,int) and 0<=i<len(src)]
            # Track distinct pages across observed revisions. Same-revision ties:
            # descending page number, not inferred chronological order.
            changed=[i for i,h in enumerate(hashes) if i>=len(prior) or h!=prior[i]] if prior else []
            if changed:
                order=sorted(changed,reverse=True)+[i for i in order if i not in changed]
                mode='changed page' if len(changed)==1 else 'changed pages (page-number tie break)'
            elif order:
                mode='retained recency'
            else:
                order=[len(src)-1]
                mode='initial last page fallback'
            left=order[0]
            right=order[1] if len(order)>1 else (left-1 if left>0 else left+1 if len(src)>1 else None)
            indices=[left]+([right] if right is not None else [])
            right_mode='tracked prior page' if len(order)>1 else 'adjacent fallback' if right is not None else 'single page'
            histories[identity]={'hashes':hashes,'order':order}
            cache.update(hashes=hashes,page=left+1,selected_pages=[i+1 for i in indices])
            info.update(page=left+1,pages=len(src),selected_pages=cache['selected_pages'],selection=mode,right_selection=right_mode)
            # Keep each pane at the original single-page render resolution.
            pixmaps=[]
            for i in indices:
                rect=src[i].rect
                scale=min(1800/rect.width,2500/rect.height)
                pixmaps.append(src[i].get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False))
            gap=24 if len(pixmaps)>1 else 0
            widths=[max(1550,p.width) for p in pixmaps]
            width=sum(widths)+gap
            page=doc.new_page(width=width,height=max(p.height for p in pixmaps)+116)
            x=0
            for j,(i,pix,w) in enumerate(zip(indices,pixmaps,widths)):
                page.insert_text((x+18,105),f"{'Latest' if j==0 else 'Context'}: page {i+1}/{len(src)} | {mode if j==0 else right_mode}",fontsize=20)
                px=x+(w-pix.width)/2
                page.insert_image(fitz.Rect(px,116,px+pix.width,116+pix.height),pixmap=pix)
                x+=w+gap
            title='Two-page preview | newest on left' if right is not None else 'Single-page notebook'
            if item['status']=='partial':title='PARTIAL CONVERSION - content may be missing; do not grade'
    else:
        page=doc.new_page(width=1550,height=140)
        title='UNAVAILABLE - no verified current handwriting'
    label=str(item['notebook']).encode('ascii','replace').decode().replace('\n',' ')[:75]
    page.insert_text((18,30),label,fontsize=21)
    page.insert_text((18,58),title,fontsize=19,color=(.65,.2,0) if item['status']=='partial' else (0,0,0))
    page.insert_text((18,82),f"Native revision: {item.get('source_modified','unknown')}   MD5: {item.get('source_md5','unknown')}",fontsize=16)
    data=encode(page.get_pixmap().tobytes('png'),info)
    doc.close()
    cache['provenance']=info
    return data,cache

def publish_checked(name,data,remote,known_id,temp,destination,call):
    md5=hashlib.md5(data).hexdigest()
    def valid(r):
        return r and r.get('ID') and r.get('Size')==len(data) and r.get('Hashes',{}).get('md5')==md5
    if remote and remote.get('ID')!=known_id and not (known_id is None and valid(remote)):
        raise ValueError('Unrecognized '+name+' ID, refusing overwrite')
    if known_id and not remote:
        raise ValueError('Missing pinned '+name+'; refusing to create replacement ID')
    changed=not valid(remote)
    if changed:
        tmp=temp/name
        tmp.write_bytes(data)
        call('copyto',str(tmp),destination+'/'+name,'--checksum')
        check=json.loads(call('lsjson',destination+'/'+name,'--stat','--hash',capture=True).stdout)
        if not valid(check) or (remote and check['ID']!=remote['ID']):
            raise RuntimeError(name+' identity or checksum mismatch')
        remote=check
    return remote['ID'],md5,changed

def latest_pdf_bytes(item,root):
    """Reuse verified PDF bytes, or produce a deterministic unavailable notice."""
    if item['status'] in ('current','partial'):
        data=(root/item['pdf_path']).read_bytes()
        # Current status is established by drive_publish against the manifest.
        with fitz.open(stream=data,filetype='pdf') as d:
            if not len(d) or len(d)!=item['pages']:
                raise ValueError('Invalid latest PDF page count')
        return data
    doc=fitz.open()
    page=doc.new_page(width=612,height=792)
    page.insert_text((42,65),'NOTEBOOK UNAVAILABLE',fontsize=22)
    page.insert_textbox(fitz.Rect(42,94,570,710),
        'No verified current PDF is available. Do not review this placeholder.\n\n'
        +str(item['notebook'])+'\nNative revision: '+str(item.get('source_modified') or 'unknown')
        +'\nNative MD5: '+str(item.get('source_md5') or 'unknown')
        +'\nConversion status: '+item['status'],fontsize=12)
    doc.set_metadata({'title':'Noteful - unavailable','subject':json.dumps({
        k:item.get(k) for k in ('native_id','source_modified','source_md5','status')
    },sort_keys=True)})
    data=doc.tobytes(garbage=4,deflate=True,no_new_id=True)
    doc.close()
    return data

def publish_latest_pdf(item,root,state,temp,destination,found,call):
    from worker import atomic_json
    path=state/'latest_pdf_publication.json'
    old=json.loads(path.read_text()) if path.exists() else {}
    data=latest_pdf_bytes(item,root)
    id,md5,changed=publish_checked(PDF_NAME,data,found.get(PDF_NAME),old.get('id'),temp,destination,call)
    record=dict(id=id,md5=md5,sha256=hashlib.sha256(data).hexdigest(),
                source_modified=item.get('source_modified'),source_md5=item.get('source_md5'),
                status=item['status'],pages=item.get('pages') if item['status'] in ('current','partial') else 0)
    if old!=record:
        atomic_json(path,record)
    return record,changed

def publish_preview(records,root,state,temp,destination,found,call):
    from worker import atomic_json
    item=newest(records) or dict(notebook='No unique latest notebook',status='unavailable')
    path=state/'latest_preview.json'
    old=json.loads(path.read_text()) if path.exists() else {}
    saved=state/NAME
    key=old.get('key',{})
    if (key.get('preview_version')==VERSION and all(item.get(k)==v for k,v in key.items() if k!='preview_version')
            and saved.is_file() and hashlib.md5(saved.read_bytes()).hexdigest()==old.get('md5')):
        data,cache=saved.read_bytes(),old.copy()
    else:
        data,cache=render(item,root,old)
    # Commit preview identity before metadata so a metadata failure is retryable.
    image_id,md5,changed=publish_checked(NAME,data,found.get(NAME),old.get('id'),temp,destination,call)
    published_at=old.get('published_at') if not changed and old.get('md5')==md5 else None
    cache.update(md5=md5,id=image_id,published_at=published_at or dt.datetime.now(dt.timezone.utc).isoformat())
    if cache!=old or not saved.exists() or hashlib.md5(saved.read_bytes()).hexdigest()!=md5:
        pending=state/(NAME+'.tmp')
        pending.write_bytes(data)
        pending.replace(saved)
        atomic_json(path,cache)
    pdf_record,pdf_changed=publish_latest_pdf(item,root,state,temp,destination,found,call)
    meta_path=state/'recent.json'
    pin_path=state/'recent_publication.json'
    pin=json.loads(pin_path.read_text()) if pin_path.exists() else {}
    meta=dict(cache['provenance'],preview_file=NAME,preview_drive_id=image_id,preview_md5=md5,published_at=cache['published_at'],
              recency_note='Observed notebook revisions only; simultaneous edits ordered by descending page number; context may be an adjacent fallback.')
    meta.update(latest_pdf_file=PDF_NAME,latest_pdf_drive_id=pdf_record['id'],latest_pdf_md5=pdf_record['md5'],latest_pdf_sha256=pdf_record['sha256'],latest_pdf_status=pdf_record['status'],latest_pdf_pages=pdf_record['pages'])
    payload=(json.dumps(meta,indent=2,sort_keys=True)+'\n').encode()
    meta_id,meta_md5,meta_changed=publish_checked(META,payload,found.get(META),pin.get('id'),temp,destination,call)
    if not meta_path.exists() or json.loads(meta_path.read_text())!=meta:
        atomic_json(meta_path,meta)
    if pin!={'id':meta_id,'md5':meta_md5}:
        atomic_json(pin_path,{'id':meta_id,'md5':meta_md5})
    return dict(id=image_id,uploaded=changed,status=item['status'],page=cache.get('page'),selected_pages=cache.get('selected_pages',[]),metadata_id=meta_id,metadata_uploaded=meta_changed,pdf_id=pdf_record['id'],pdf_uploaded=pdf_changed,pdf_status=pdf_record['status'])
