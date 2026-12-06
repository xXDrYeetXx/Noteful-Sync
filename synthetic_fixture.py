"""Artificial fixture; no real notebooks or personal data."""
import struct
import fitz
P = lambda fmt, *v: struct.pack(">"+fmt,*v)
def fixture(path, x):
    doc=fitz.open()
    doc.new_page(width=100,height=100)
    pdf=doc.tobytes()
    group=b"g:test"
    meta_record=(b"\x00\x01\x00\x05"+P("I",4)+b"page"+b"\x00\x02\x00\x07"+P("I",8+len(group))+b"\x00\x00\x00\x05"+P("I",len(group))+group+
                 b"\x00\x01\x00\x01\x00\x21"+P("dd",100,100)+b"\x00\x03\x00\x02"+P("Q",0))
    meta=b"\x00\x00\x04\x07"+P("I",1)+P("I",len(meta_record))+meta_record
    stroke=bytearray(56)
    stroke[:2]=b"\xf1\x01"
    struct.pack_into(">d",stroke,40,0.5)
    struct.pack_into(">I",stroke,52,2)
    stroke+=P("4f",10,10,x,60)
    shape=(b"\x00\x01\x04\x05"+P("I",0)+b"\x00\x02\x04\x02"+P("I",0)+
           b"\x00\x03\x04\x01"+P("I",0)+b"\x00\x00\x04\x07"+P("I",0))
    section=(b"\x00\x01\x00\x02"+P("Q",1)+b"\x00\x02\x00\x06"+P("I",len(stroke))+stroke+
             b"\x00\x03\x04\x02"+P("I",0)+b"\x00\x04\x04\x02"+P("I",0)+b"\x00\x05\x00\x07"+P("I",len(shape))+shape)
    contents={b"pdf:test":pdf,b"d:test":meta,group:section}
    data=b"\xaa\xbb\xcc\xde"
    offsets=[]; lengths=[]
    for val in contents.values():
        offsets.append(len(data)); lengths.append(len(val)); data+=val
    n=len(contents)
    footer=(b"\x00\x0a\x04\x05"+P("I",n)+b"".join(P("I",len(k))+k for k in contents)+
            b"\x00\x0b\x04\x02"+P("I",n)+P(f"{n}Q",*offsets)+
            b"\x00\x0c\x04\x02"+P("I",n)+P(f"{n}Q",*lengths))
    path.write_bytes(data+footer+b"\xaa\xbb\xcc\xde"+P("QI",len(data),len(footer)))

