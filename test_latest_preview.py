from latest_preview import *
import tempfile
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    item=dict(notebook='Example',native_id='example',pdf_path='a.pdf',pages=3,status='current',source_modified='2026-12-06T01:15:02Z')
    assert newest([item,dict(item)]) is None
    assert newest([item,dict(item,source_modified='2026-12-06T01:15:01.999Z')])==item
    def make(*texts):
        with fitz.open() as d:
            for x in texts:
                d.new_page().insert_text((30,50),x)
            d.save(root/'a.pdf')
    make('a','b','c')
    data,c=render(item,root,{})
    assert c['selected_pages']==[3,2]
    pix=fitz.Pixmap(data)
    assert pix.width>pix.height and b'"selected_pages": [3, 2]' in data
    make('a edited','b','c')
    data,c=render(item,root,c)
    assert c['selected_pages']==[1,3]
    make('a edited again','b','c')
    data,c=render(item,root,c)
    assert c['selected_pages']==[1,3]
    make('a edited again','b edited','c')
    data,c=render(item,root,c)
    assert c['selected_pages']==[2,1]
    make('a edited again','b edited again','c edited')
    data,c=render(item,root,c)
    assert c['selected_pages']==[3,2]
    data,c=render(dict(item,status='previous_version'),root,c)
    assert 'page' not in c and fitz.Pixmap(data).height==140
    data,c=render(item,root,c)
    assert c['selected_pages']==[3,2]
    make('a')
    data,c=render(dict(item,pages=1),root,c)
    assert c['selected_pages']==[1]
    print('PASS: ties, initial fallback, earlier-page edit, repeated edit, two distinct pages, same-revision tie, stale placeholder, recovery, one-page notebook and embedded metadata')
