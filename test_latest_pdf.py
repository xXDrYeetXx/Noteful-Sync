import json,hashlib,tempfile,types
from pathlib import Path
import fitz
from latest_preview import publish_latest_pdf, latest_pdf_bytes, PDF_NAME
with tempfile.TemporaryDirectory() as t:
    root=Path(t); state=root/'state';state.mkdir()
    temp=root/'tmp';temp.mkdir()
    doc=fitz.open()
    for i in range(3):doc.new_page().insert_text((40,40),f'Page {i+1}')
    doc.save(root/'source.pdf');doc.close()
    item=dict(notebook='Example',native_id='native-a',source_modified='2026-12-06T21:00:00Z',source_md5='a',status='current',pdf_path='source.pdf',pages=3)
    remote={}; uploads=[]
    def call(*parts,capture=False):
        if parts[0]=='copyto':
            data=Path(parts[1]).read_bytes(); uploads.append(data)
            remote[PDF_NAME]=dict(ID='fixed-pdf-id',Size=len(data),Hashes={'md5':hashlib.md5(data).hexdigest()})
        elif parts[0]=='lsjson':return types.SimpleNamespace(stdout=json.dumps(remote[PDF_NAME]))
        else:raise AssertionError(parts)
    record,changed=publish_latest_pdf(item,root,state,temp,'dest',remote,call)
    assert changed and uploads[-1]==(root/'source.pdf').read_bytes()
    assert record['pages']==3 and record['id']=='fixed-pdf-id'
    record,changed=publish_latest_pdf(item,root,state,temp,'dest',remote,call)
    assert not changed and len(uploads)==1
    for status in ('previous_version','unavailable'):
        bad=dict(item,status=status,source_md5=status)
        assert latest_pdf_bytes(bad,root)==latest_pdf_bytes(bad,root)
        record,changed=publish_latest_pdf(bad,root,state,temp,'dest',remote,call)
        assert changed and record['pages']==0 and record['status']==status and record['id']=='fixed-pdf-id'
        with fitz.open(stream=uploads[-1],filetype='pdf') as pdf:
            assert len(pdf)==1 and 'NOTEBOOK UNAVAILABLE' in pdf[0].get_text() and 'Page 1' not in pdf[0].get_text()
        _,changed=publish_latest_pdf(bad,root,state,temp,'dest',remote,call);assert not changed
    record,changed=publish_latest_pdf(item,root,state,temp,'dest',remote,call)
    assert changed and record['id']=='fixed-pdf-id' and uploads[-1]==(root/'source.pdf').read_bytes()
    try:publish_latest_pdf(item,root,state,temp,'dest',{},call)
    except ValueError as e:assert 'Missing pinned' in str(e)
    else:raise AssertionError('Missing pinned file recreated')
    try:publish_latest_pdf(item,root,state,temp,'dest',{PDF_NAME:dict(remote[PDF_NAME],ID='wrong')},call)
    except ValueError as e:assert 'Unrecognized' in str(e)
    else:raise AssertionError('Wrong file overwritten')
print('PASS exact byte reuse, no redundant uploads, stale/unavailable notice, recovery, stable ID and ID safeguards')
