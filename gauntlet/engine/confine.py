"""Operating-system walls around strategy code, on top of the language allow-list.

The process may write only to its own temporary folder, may read only that folder and Python's own
libraries, and has no network. Linux uses Landlock and a system call filter, macOS uses sandbox-exec.
None of them needs root. If the walls cannot be put up, the strategy does not run.
"""

import ctypes
import errno
import os
import platform
import struct
import sys
from pathlib import Path

from gauntlet.config import VAR

CREATE_RULESET, ADD_RULE, RESTRICT_SELF = 444, 445, 446  # Landlock system calls
NO_NEW_PRIVILEGES = 38
READ = (1 << 2) | (1 << 3)          # read file, list folder
ALL_FILE_RIGHTS = (1 << 15) - 1     # every file right known to Landlock version 4
ALL_TCP_RIGHTS = 0b11               # bind, connect
PATH_RULE = 1
SET_SECCOMP, FILTER_MODE, X86_64 = 22, 2, 0xC000003E
FORBIDDEN_CALLS = (
    41, 42, 53,                     # socket, connect, socketpair
    59, 322,                        # execve, execveat
    62, 200, 234, 129, 297,         # kill, tkill, tgkill, and queued signals
    90, 91, 92, 93, 94, 260, 268, 452,  # chmod and chown in all forms
    101, 310, 311, 425, 434,        # ptrace, process memory, io_uring, pidfd_open
    141, 203, 302,                  # priority, processors and limits of other processes
    29, 30, 31, 250,                # shared memory, keys
)


class NoWalls(RuntimeError):
    pass


def macos_prefix(folder: Path) -> list[str]:
    """Command prefix that runs the child inside a macOS sandbox."""
    profile = f"""(version 1)(allow default)(deny network*)
(deny file-write*)(allow file-write* (subpath "{folder.resolve()}") (literal "/dev/null"))
(deny file-read* (subpath "{VAR.resolve()}") (subpath "{Path.home() / '.ssh'}"))"""
    return ["/usr/bin/sandbox-exec", "-p", profile]


def lock_linux(folder: Path) -> None:
    """Called by the child itself, before any strategy code runs. Cannot be undone."""
    libc = ctypes.CDLL(None, use_errno=True)

    def call(number: int, *arguments) -> int:
        result = libc.syscall(ctypes.c_long(number), *arguments)
        if result < 0:
            raise NoWalls(f"Landlock is unavailable: {os.strerror(ctypes.get_errno())}")
        return result

    rights = struct.pack("QQ", ALL_FILE_RIGHTS, ALL_TCP_RIGHTS)
    ruleset = call(CREATE_RULESET, rights, ctypes.c_size_t(len(rights)), 0)
    libraries = {sys.prefix, sys.base_prefix, "/usr/lib", "/lib", str(Path(os.__file__).parent)}
    for path, allowed in [(folder, ALL_FILE_RIGHTS), *((p, READ) for p in libraries)]:
        if not Path(path).exists():
            continue
        handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
        call(ADD_RULE, ruleset, PATH_RULE, struct.pack("<Qi", allowed, handle), 0)
        os.close(handle)
    if libc.prctl(NO_NEW_PRIVILEGES, 1, 0, 0, 0):
        raise NoWalls("could not drop privileges")
    call(RESTRICT_SELF, ruleset, 0)
    os.close(ruleset)
    _forbid_system_calls(libc)


def _forbid_system_calls(libc: ctypes.CDLL) -> None:
    """Landlock does not cover local sockets, signals or permissions, so refuse those calls outright."""
    if platform.machine() != "x86_64":
        raise NoWalls(f"system call numbers are only known for x86_64, not {platform.machine()}")
    load, equal, at_least, answer = 0x20, 0x15, 0x35, 0x06  # BPF instructions
    refuse, kill, allow = 0x00050000 | errno.EPERM, 0x80000000, 0x7FFF0000
    count = len(FORBIDDEN_CALLS)
    program = [
        (load, 0, 0, 4), (equal, 1, 0, X86_64), (answer, 0, 0, kill),       # only the native call table
        (load, 0, 0, 0), (at_least, count + 1, 0, 0x40000000),              # and not its 32-bit variant
        *((equal, count - i, 0, number) for i, number in enumerate(FORBIDDEN_CALLS)),
        (answer, 0, 0, allow), (answer, 0, 0, refuse),
    ]
    code = b"".join(struct.pack("HBBI", *line) for line in program)
    buffer = ctypes.create_string_buffer(code, len(code))
    header = ctypes.create_string_buffer(struct.pack("HxxxxxxQ", len(program), ctypes.addressof(buffer)))
    if libc.prctl(SET_SECCOMP, FILTER_MODE, header, 0, 0):
        raise NoWalls("could not install the system call filter")
