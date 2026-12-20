"""Bounded PDF -> page text. No model key, path, URL fetch, document actions or external references."""
import io
import json
import logging
import sys


def limit(memory=512,*,seconds=20):
    if sys.platform=="win32":
        import ctypes as c
        if c.sizeof(c.c_void_p)!=8:
            raise RuntimeError("architecture")
        k=c.WinDLL("kernel32",use_last_error=True)
        k.CreateJobObjectW.restype=c.c_void_p
        handle=c.c_void_p(k.CreateJobObjectW(None,None))
        limits=c.create_string_buffer(144)
        c.c_uint32.from_buffer(limits,16).value=0x102
        c.c_uint64.from_buffer(limits,0).value=seconds*10_000_000
        c.c_uint64.from_buffer(limits,112).value=memory*1024**2
        if not (handle.value and k.SetInformationJobObject(handle,9,c.byref(limits),144)
                and k.AssignProcessToJobObject(handle,c.c_void_p(-1))):
            raise RuntimeError("job limit")
    else:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU,(seconds,seconds+1))
        resource.setrlimit(resource.RLIMIT_AS,(memory*1024**2,memory*1024**2))


def main():
    limit()
    from pypdf import PdfReader
    logging.disable(logging.CRITICAL)
    def guard(event,args):
        if event.startswith(("socket.","subprocess.","os.system","os.spawn","ctypes.")):
            raise PermissionError()
        if event=="open" and (len(args)<3 or not isinstance(args[2],int) or args[2]&3):
            raise PermissionError()
    sys.addaudithook(guard)
    buf=sys.stdin.buffer.read(6*1024**2+1)
    if not buf.startswith(b"%PDF-") or len(buf)>6*1024**2:
        raise ValueError()
    doc=PdfReader(io.BytesIO(buf),strict=False)
    if doc.is_encrypted or not 1<=len(doc.pages)<=200:
        raise ValueError()
    pages=[]
    for i in range(min(24,len(doc.pages))):
        text=doc.pages[i].extract_text() or ""
        pages.append(" ".join(text.replace("\x00"," ").split())[:6500])
    if sum(map(len,pages))<500:
        raise ValueError()
    sys.stdout.buffer.write(json.dumps(dict(n=len(doc.pages),pages=pages),ensure_ascii=False).encode())


if __name__=="__main__":
    try:
        main()
    except Exception:
        sys.exit(2)
