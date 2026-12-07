"""Private local files on POSIX and Windows, with bounded handle-based reads.

Windows uses the current token SID and the object's actual DACL, not chmod's
read-only flag or fictitious POSIX uid/mode values. Reparse points are rejected.
"""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import stat

IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    import ctypes as C
    from ctypes import wintypes as W
    import msvcrt

    _kernel = C.WinDLL("kernel32", use_last_error=True)
    _advapi = C.WinDLL("advapi32", use_last_error=True)
    _ptr = C.c_void_p
    _kernel.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, _ptr, W.DWORD, W.DWORD, W.HANDLE]
    _kernel.CreateFileW.restype = W.HANDLE
    _kernel.CloseHandle.argtypes = [W.HANDLE]
    _kernel.GetCurrentProcess.restype = W.HANDLE
    _kernel.LocalFree.argtypes = [_ptr]
    _kernel.CreateDirectoryW.argtypes = [W.LPCWSTR, _ptr]
    _advapi.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, C.POINTER(W.HANDLE)]
    _advapi.GetTokenInformation.argtypes = [W.HANDLE, C.c_int, _ptr, W.DWORD, C.POINTER(W.DWORD)]
    _advapi.GetSecurityInfo.argtypes = [W.HANDLE, C.c_int, W.DWORD, C.POINTER(_ptr),
                                      _ptr, C.POINTER(_ptr), _ptr, C.POINTER(_ptr)]
    _advapi.GetAclInformation.argtypes = [_ptr, _ptr, W.DWORD, C.c_int]
    _advapi.GetAce.argtypes = [_ptr, W.DWORD, C.POINTER(_ptr)]
    _advapi.EqualSid.argtypes = [_ptr, _ptr]
    _advapi.ConvertSidToStringSidW.argtypes = [_ptr, C.POINTER(W.LPWSTR)]
    _advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        W.LPCWSTR, W.DWORD, C.POINTER(_ptr), C.POINTER(W.DWORD)]

    class _TokenUser(C.Structure):
        _fields_ = [("sid", _ptr), ("attributes", W.DWORD)]

    class _AclInfo(C.Structure):
        _fields_ = [("count", W.DWORD), ("used", W.DWORD), ("free", W.DWORD)]

    class _FileInfo(C.Structure):
        _fields_ = [("attributes", W.DWORD), ("created", W.FILETIME), ("accessed", W.FILETIME),
                    ("written", W.FILETIME), ("volume", W.DWORD), ("size_high", W.DWORD),
                    ("size_low", W.DWORD), ("links", W.DWORD), ("index_high", W.DWORD),
                    ("index_low", W.DWORD)]

    class _SecurityAttributes(C.Structure):
        _fields_ = [("length", W.DWORD), ("descriptor", _ptr), ("inherit", W.BOOL)]

    _kernel.GetFileInformationByHandle.argtypes = [W.HANDLE, C.POINTER(_FileInfo)]

    def _win_error():
        return C.WinError(C.get_last_error())

    def _identity():
        token = W.HANDLE()
        if not _advapi.OpenProcessToken(_kernel.GetCurrentProcess(), 8, C.byref(token)):
            raise _win_error()
        try:
            size = W.DWORD()
            _advapi.GetTokenInformation(token, 1, None, 0, C.byref(size))
            buffer = C.create_string_buffer(size.value)
            if not _advapi.GetTokenInformation(token, 1, buffer, size, C.byref(size)):
                raise _win_error()
            return buffer, C.cast(buffer, C.POINTER(_TokenUser)).contents.sid
        finally:
            _kernel.CloseHandle(token)

    def _check_acl(handle):
        identity_buffer, sid = _identity()  # Keep backing token buffer alive.
        owner, dacl, descriptor = _ptr(), _ptr(), _ptr()
        code = _advapi.GetSecurityInfo(handle, 1, 5, C.byref(owner), None,
                                       C.byref(dacl), None, C.byref(descriptor))
        if code:
            raise OSError(code, "Cannot inspect private file ACL")
        try:
            if not _advapi.EqualSid(owner, sid) or not dacl.value:
                raise ValueError("Private file must be owned by the current Windows identity with a DACL")
            info = _AclInfo()
            if not _advapi.GetAclInformation(dacl, C.byref(info), C.sizeof(info), 2):
                raise _win_error()
            current_allowed = False
            for index in range(info.count):
                ace = _ptr()
                if not _advapi.GetAce(dacl, index, C.byref(ace)):
                    raise _win_error()
                ace_type, ace_flags = C.cast(ace, C.POINTER(C.c_ubyte))[:2]
                if ace_flags & 8:  # INHERIT_ONLY_ACE does not authorize this object.
                    continue
                if ace_type == 1:  # Deny ACEs cannot grant access.
                    continue
                # Reject object/callback/unknown ACEs instead of guessing their semantics.
                if ace_type != 0 or not _advapi.EqualSid(ace.value + 8, sid):
                    raise ValueError("Private file ACL grants access beyond the current Windows identity")
                current_allowed = True
            if not current_allowed:
                raise ValueError("Private file ACL must grant the current Windows identity access")
        finally:
            _kernel.LocalFree(descriptor)

    def _open_windows(path, *, directory=False):
        handle = _kernel.CreateFileW(str(path), 0x20000 if directory else 0x80020000,
                                     1, None, 3, 0x02200000, None)
        if handle == W.HANDLE(-1).value:
            raise _win_error()
        try:
            info = _FileInfo()
            if not _kernel.GetFileInformationByHandle(handle, C.byref(info)):
                raise _win_error()
            if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory:
                raise ValueError("Reparse points and non-regular private files are forbidden")
            return handle, info
        except BaseException:
            _kernel.CloseHandle(handle)
            raise

    @contextmanager
    def _windows_parents(path):
        absolute = Path(os.path.abspath(path))
        # UNC/device paths bring remote identity/ACL semantics; credentials stay local.
        if not absolute.drive or str(absolute).startswith(("\\\\", "//")):
            raise ValueError("Private credentials require a local Windows drive")
        handles = []
        try:
            for parent in reversed(absolute.parents):
                handle, _ = _open_windows(parent, directory=True)
                handles.append(handle)
            yield absolute, handles[-1]
        finally:
            for handle in reversed(handles):
                _kernel.CloseHandle(handle)

    @contextmanager
    def _private_security():
        identity_buffer, sid = _identity()
        sid_text, descriptor = W.LPWSTR(), _ptr()
        if not _advapi.ConvertSidToStringSidW(sid, C.byref(sid_text)):
            raise _win_error()
        try:
            sddl = f"O:{sid_text.value}D:P(A;OICI;FA;;;{sid_text.value})"
            if not _advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    sddl, 1, C.byref(descriptor), None):
                raise _win_error()
            yield _SecurityAttributes(C.sizeof(_SecurityAttributes), descriptor, False)
        finally:
            if descriptor:
                _kernel.LocalFree(descriptor)
            _kernel.LocalFree(sid_text)


def read_private_bytes(path, *, max_bytes, label="private file", require_private_parent=False):
    """Read a bounded regular owner-only file without following a symlink/reparse point."""
    try:
        if IS_WINDOWS:
            with _windows_parents(path) as (absolute, parent):
                if require_private_parent:
                    _check_acl(parent)
                handle, info = _open_windows(absolute)
                try:
                    _check_acl(handle)
                    if (info.size_high << 32) + info.size_low > max_bytes or info.links != 1:
                        raise ValueError("Oversized or hard-linked private file")
                    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
                except BaseException:
                    _kernel.CloseHandle(handle)
                    raise
                with os.fdopen(fd, "rb") as stream:
                    raw = stream.read(max_bytes + 1)
        else:
            with ExitStack() as stack:
                parent_fd = None
                if require_private_parent:
                    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
                    parent_fd = os.open(Path(path).parent, flags)
                    stack.callback(os.close, parent_fd)
                    st = os.fstat(parent_fd)
                    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
                        raise ValueError("Unsafe private parent directory permissions")
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                target = Path(path).name if parent_fd is not None else path
                fd = os.open(target, flags, dir_fd=parent_fd)
                stream = stack.enter_context(os.fdopen(fd, "rb"))
                st = os.fstat(fd)
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                        or st.st_mode & 0o077 or st.st_size > max_bytes):
                    raise ValueError("Unsafe private file permissions, ownership, or size (require 0600 regular file)")
                raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("Oversized private file")
        return raw
    except (OSError, ValueError) as exc:
        # Do not include OS exception details containing private paths or secret text.
        raise ValueError(f"Unsafe {label}: require owner-only ACL on Windows or 0600 on POSIX, regular bounded file") from exc


def ensure_private_directory(path):
    """Create an owner-only state directory, or validate an existing one."""
    path = Path(path)
    if IS_WINDOWS:
        if not path.exists():
            with _windows_parents(path), _private_security() as attributes:
                if not _kernel.CreateDirectoryW(str(path.absolute()), C.byref(attributes)):
                    raise _win_error()
        with _windows_parents(path):
            handle, _ = _open_windows(path.absolute(), directory=True)
            try:
                _check_acl(handle)
            finally:
                _kernel.CloseHandle(handle)
    else:
        path.mkdir(mode=0o700, exist_ok=True)
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("State directory requires owner-only permissions")
    return path


def write_private_file(path, content):
    """Create a new file with its restricted ACL/mode in place before writing."""
    path = Path(path)
    ensure_private_directory(path.parent)
    if IS_WINDOWS:
        with _windows_parents(path), _private_security() as attributes:
            handle = _kernel.CreateFileW(str(path.absolute()), 0x40000000, 0, C.byref(attributes), 1, 0x80, None)
            if handle == W.HANDLE(-1).value:
                raise _win_error()
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
            except BaseException:
                _kernel.CloseHandle(handle)
                raise
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content.encode("utf-8") if isinstance(content, str) else content)
