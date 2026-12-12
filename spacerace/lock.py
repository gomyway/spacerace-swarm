"""One process per role on a machine (docs/DESIGN.md section 5, "one watcher").

single_instance('daemon') takes a non-blocking exclusive lock on ./data/<name>.lock and holds it for
the life of the process; a second process asking for the same name gets SystemExit with who holds it.
The OS drops the lock when the holder exits or crashes, so there is no stale-lock cleanup.
"""
import fcntl
import os

_HELD = {}


def single_instance(name, data_dir='data'):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, name + '.lock')
    f = open(path, 'a+')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        holder = f.read().strip() or 'unknown pid'
        f.close()
        raise SystemExit(f'{name} is already running here ({holder}); only one {name} may run. See docs/DESIGN.md section 5.')
    f.seek(0)
    f.truncate()
    f.write(f'pid {os.getpid()}\n')
    f.flush()
    _HELD[name] = f
    return f
