"""Read this process's lifetime CPU and resident-memory peak, without PID lookup."""

from dataclasses import dataclass
import sys
from time import process_time


@dataclass(frozen=True)
class ProcessUsage:
    cpu_seconds: float
    peak_resident_bytes: int | None
    measurement: str
    scope: str = "this_process_lifetime_including_imports_and_shared_resident_pages"
    reason: str = ""


def own_process_usage() -> ProcessUsage:
    cpu = process_time()
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(Counters),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            if not psapi.GetProcessMemoryInfo(
                kernel.GetCurrentProcess(),
                ctypes.byref(counters),
                ctypes.sizeof(counters),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            return ProcessUsage(
                cpu, int(counters.PeakWorkingSetSize), "win32-peak-working-set"
            )
        import resource

        maximum = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS returns bytes; Linux and the supported Unix runners return KiB.
        factor = 1 if sys.platform == "darwin" else 1024
        return ProcessUsage(cpu, int(maximum * factor), "posix-maxrss")
    except (OSError, ImportError) as exc:
        return ProcessUsage(cpu, None, "unavailable", reason=str(exc))
