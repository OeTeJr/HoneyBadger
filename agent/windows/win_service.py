import sys
import ctypes
import threading
import logging
from ctypes import wintypes
from typing import Callable

logger = logging.getLogger("honeybadger.service")

SERVICE_WIN32_OWN_PROCESS = 0x00000010
SERVICE_STOPPED = 0x00000001
SERVICE_START_PENDING = 0x00000002
SERVICE_STOP_PENDING = 0x00000003
SERVICE_RUNNING = 0x00000004
SERVICE_ACCEPT_STOP = 0x00000001
SERVICE_ACCEPT_SHUTDOWN = 0x00000004

SERVICE_CONTROL_STOP = 0x00000001
SERVICE_CONTROL_SHUTDOWN = 0x00000005
SERVICE_CONTROL_INTERROGATE = 0x00000004

ERROR_FAILED_SERVICE_CONTROLLER_CONNECT = 1063
NO_ERROR = 0


class SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


SERVICE_MAIN_FUNC = ctypes.WINFUNCTYPE(None, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))
HANDLER_EX_FUNC = ctypes.WINFUNCTYPE(wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)


class SERVICE_TABLE_ENTRYW(ctypes.Structure):
    _fields_ = [
        ("lpServiceName", wintypes.LPWSTR),
        ("lpServiceProc", SERVICE_MAIN_FUNC),
    ]


def run_as_windows_service(service_name: str, entry_fn: Callable[[threading.Event], None]) -> bool:
    """
    Attempts to connect to Windows Service Control Manager (SCM).
    Returns True if executed as a Windows Service (and runs until stopped).
    Returns False if started interactively / outside SCM (e.g. console or Scheduled Task).
    """
    if sys.platform != "win32":
        return False

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(SERVICE_TABLE_ENTRYW)]
    advapi32.StartServiceCtrlDispatcherW.restype = wintypes.BOOL

    advapi32.RegisterServiceCtrlHandlerExW.argtypes = [wintypes.LPWSTR, HANDLER_EX_FUNC, wintypes.LPVOID]
    advapi32.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE

    advapi32.SetServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(SERVICE_STATUS)]
    advapi32.SetServiceStatus.restype = wintypes.BOOL

    stop_event = threading.Event()
    status_handle = None

    def set_status(state: int, controls: int = 0, wait_hint: int = 0, exit_code: int = 0):
        nonlocal status_handle
        if not status_handle:
            return
        st = SERVICE_STATUS()
        st.dwServiceType = SERVICE_WIN32_OWN_PROCESS
        st.dwCurrentState = state
        st.dwControlsAccepted = controls
        st.dwWin32ExitCode = exit_code
        st.dwServiceSpecificExitCode = 0
        st.dwCheckPoint = 0
        st.dwWaitHint = wait_hint
        advapi32.SetServiceStatus(status_handle, ctypes.byref(st))

    def ctrl_handler(dwControl, dwEventType, lpEventData, lpContext):
        if dwControl in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
            set_status(SERVICE_STOP_PENDING, wait_hint=5000)
            stop_event.set()
            return NO_ERROR
        elif dwControl == SERVICE_CONTROL_INTERROGATE:
            return NO_ERROR
        return NO_ERROR

    handler_cb = HANDLER_EX_FUNC(ctrl_handler)

    def service_main(argc, argv):
        nonlocal status_handle
        status_handle = advapi32.RegisterServiceCtrlHandlerExW(service_name, handler_cb, None)
        if not status_handle:
            return
        set_status(SERVICE_START_PENDING, wait_hint=5000)
        set_status(SERVICE_RUNNING, controls=SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN)
        try:
            entry_fn(stop_event)
        except Exception as e:
            logger.error(f"Service execution error: {e}")
        finally:
            set_status(SERVICE_STOPPED)

    main_cb = SERVICE_MAIN_FUNC(service_main)
    table = (SERVICE_TABLE_ENTRYW * 2)()
    table[0].lpServiceName = service_name
    table[0].lpServiceProc = main_cb
    table[1].lpServiceName = None
    table[1].lpServiceProc = ctypes.cast(None, SERVICE_MAIN_FUNC)

    ok = advapi32.StartServiceCtrlDispatcherW(table)
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_FAILED_SERVICE_CONTROLLER_CONNECT:
            return False
        logger.warning(f"StartServiceCtrlDispatcherW failed with error {err}")
        return False
    return True
