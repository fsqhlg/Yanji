"""Parse *data only* in a throwaway interpreter, fail closed without Linux seccomp."""

import ctypes
import errno
import json
import os
import re
import sys
import xml.etree.ElementTree as ET


def confine():
    import resource

    for key, limit in [
        (resource.RLIMIT_AS, 128 << 20),
        (resource.RLIMIT_CPU, 2),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
    ]:
        resource.setrlimit(key, (limit, limit))
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    ctx = lib.seccomp_init(0x00050000 | errno.EPERM)  # SCMP_ACT_ERRNO
    if not ctx:
        raise RuntimeError
    # No socket, open, exec, clone or process control. Only stdio is inherited.
    for name in (
        "read write close brk mmap mremap munmap madvise futex exit exit_group "
        "rt_sigreturn sigaltstack clock_gettime getpid gettid fstat lseek"
    ).split():
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr >= 0 and lib.seccomp_rule_add(ctx, 0x7FFF0000, nr, 0):
            raise RuntimeError
    if lib.seccomp_load(ctx):
        raise RuntimeError


def parse(source, blob):
    data = blob.decode("utf-8-sig")
    if "\x00" in data:
        raise ValueError
    if source == "arxiv":
        if "<!DOCTYPE" in data.upper() or "<!ENTITY" in data.upper():
            raise ValueError
        root = ET.fromstring(data)
        if root.tag != "{http://www.w3.org/2005/Atom}feed":
            raise ValueError
        for entry in root.findall("{*}entry")[:6]:
            match = re.fullmatch(
                r"https?://arxiv.org/abs/(\d{4}\.\d{4,5}|[\w.-]+/\d{7})(v\d+)?",
                entry.findtext("{*}id", "").strip(),
            )
            if not match:
                continue
            yield {
                "title": entry.findtext("{*}title", ""),
                "text": entry.findtext("{*}summary", ""),
                "url": "https://arxiv.org/abs/" + match.group(1) + (match.group(2) or ""),
            }
    elif source == "wiki":
        result = json.loads(data)
        if "error" in result or ("query" not in result and not result.get("batchcomplete")):
            raise ValueError
        pages = result.get("query", {}).get("pages", [])
        for page in sorted(pages, key=lambda p: p.get("index", 100))[:6]:
            if type(page.get("pageid")) is int and page.get("ns") == 0:
                yield {
                    "title": page["title"],
                    "text": page.get("extract", ""),
                    "url": "https://zh.wikipedia.org/?curid=" + str(page["pageid"]),
                }
    else:
        raise ValueError


if __name__ == "__main__":
    # Import codecs before locking down the filesystem. Never import content supplied by a tool.
    import encodings.utf_8_sig  # noqa: F401
    import socket

    try:
        confine()
    except Exception:
        os._exit(70)
    try:
        if sys.argv[1] == "probe":
            for check in [lambda: os.open("/dev/null", os.O_RDONLY), socket.socket]:
                try:
                    check()
                except PermissionError:
                    continue
                os._exit(71)
            os._exit(0)
        rows = []
        for row in parse(sys.argv[1], sys.stdin.buffer.read(1_048_577)):
            row["title"] = " ".join(row["title"].split())[:180]
            row["text"] = " ".join(row["text"].split())[:6000]
            if row["title"] and row["text"]:
                rows.append(row)
        sys.stdout.buffer.write(json.dumps(rows, ensure_ascii=False).encode())
        sys.stdout.buffer.flush()
    except Exception:
        os._exit(72)
    os._exit(0)
