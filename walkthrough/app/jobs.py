"""Windows jobs: keep the desktop's entire process tree in one until process exit, and end a single program with
everything it started."""

from contextlib import contextmanager, suppress
import os
from time import monotonic, sleep


_job = None
# For subprocess.Popen: the program waits until own() has put it into its job, so it cannot start a helper before.
SUSPENDED = 0x4 if os.name == 'nt' else 0


def _create():
    """A kernel32 with the calls used here, and a new job that ends its processes when its last handle closes."""
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong),
                    ('PerJobUserTimeLimit', ctypes.c_longlong),
                    ('LimitFlags', wintypes.DWORD),
                    ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t),
                    ('ActiveProcessLimit', wintypes.DWORD),
                    ('Affinity', ctypes.c_size_t),
                    ('PriorityClass', wintypes.DWORD),
                    ('SchedulingClass', wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [('BasicLimitInformation', BasicLimits),
                    ('IoInfo', ctypes.c_ulonglong * 6),
                    ('ProcessMemoryLimit', ctypes.c_size_t),
                    ('JobMemoryLimit', ctypes.c_size_t),
                    ('PeakProcessMemoryUsed', ctypes.c_size_t),
                    ('PeakJobMemoryUsed', ctypes.c_size_t)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    kernel.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
                                                 wintypes.LPVOID)
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)

    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    job = kernel.CreateJobObjectW(None, None)  # unnamed, non-inheritable handle
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle(job)
        raise error
    return kernel, job


def _enroll(kernel, job, process):
    import ctypes

    if not kernel.AssignProcessToJobObject(job, process):
        raise ctypes.WinError(ctypes.get_last_error())


def start():
    global _job
    if os.name != 'nt' or _job is not None:
        return

    kernel, job = _create()
    try:
        # Enroll the launcher before any workers start. Windows assigns every
        # child (including subprocess.run and grandchildren) at creation, before
        # its first instruction. Neither breakaway flag is enabled.
        _enroll(kernel, job, kernel.GetCurrentProcess())
    except BaseException:
        kernel.CloseHandle(job)
        raise
    # Membership is inherited, the handle isn't. Only Windows should close
    # this last handle at process exit, including a crash or os._exit().
    _job = job


def _resume(process):
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL('ntdll')
    ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
    ntdll.NtResumeProcess.restype = ctypes.c_long
    if ntdll.NtResumeProcess(process) < 0:
        raise OSError('Windows did not let the new process run.')


def _running(kernel, job):
    """How many processes of the job are left."""
    import ctypes

    counts = (ctypes.c_uint32 * 12)()  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
    if not kernel.QueryInformationJobObject(job, 1, counts, ctypes.sizeof(counts), None):
        return 0
    return counts[10]  # ActiveProcesses


@contextmanager
def own(process):
    """End a program with everything it started, and nothing else. Start it with creationflags SUSPENDED.

    Its processes are known by their job, never looked up by name. Where Windows refuses the job, the program
    itself is still ended by its own handle.
    """
    if os.name != 'nt':
        try:
            yield
        finally:
            if process.poll() is None:
                process.terminate()
        return
    kernel = job = None
    try:
        with suppress(OSError):
            kernel, job = _create()
            _enroll(kernel, job, int(process._handle))
        _resume(int(process._handle))
        yield
    finally:
        if job:
            kernel.TerminateJobObject(job, 1)
        if process.poll() is None:
            process.terminate()
        if job:
            # They let go of their files as they end. The caller may be about to clear the folder they used.
            deadline = monotonic() + 10
            while _running(kernel, job) and monotonic() < deadline:
                sleep(.05)
            kernel.CloseHandle(job)
