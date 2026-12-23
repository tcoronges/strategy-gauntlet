"""Operating-system walls around strategy code, on top of the language allow-list.

The process may write only to its own temporary folder, may read only that folder and Python's own
libraries, and has no network. Linux uses Landlock, macOS uses sandbox-exec. Neither needs root.
If the walls cannot be put up, the strategy does not run.
"""

import ctypes
import os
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
