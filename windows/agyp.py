#!/usr/bin/env python3
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import itertools
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

if sys.platform != "win32":
    print("[agyp] 错误: 此脚本为 Windows 专用版本。", file=sys.stderr)
    sys.exit(1)

REAL_HOME = Path.home()
PROFILE_DIR = REAL_HOME / ".gemini" / "profiles"
STATE_FILE = PROFILE_DIR / ".current_role"
LOCK_FILE = PROFILE_DIR / ".agyp.lock"
PLANS_DIR = REAL_HOME / "gemini" / "plans"
AGY_LOG_DIR = REAL_HOME / ".gemini" / "antigravity-cli" / "log"
CRED_TARGET = os.environ.get("AGYP_CRED_TARGET", "gemini:antigravity")

DEFAULT_RELAY_PROMPT = (
    f"检查 git status -s 并读取 {PLANS_DIR} 下最新的计划文件，"
    "跳过已标记 [x] 的步骤，从第一个未完成 [ ] 项继续执行。"
)

_QUOTA_CORE_PATTERN = (
    r"Individual quota reached|"
    r"5-hour\s+(?:third-party\s+)?usage\s+limit\s+reached|"
    r"GEMINI_ENTERPRISE_USER_QUOTA_EXHAUSTED|"
    r"MODEL_QUOTA_EXHAUSTED|"
    r"Resource has been exhausted|"
    r"RESOURCE_EXHAUSTED|"
    r"quota exceeded|"
    r"exhausted your capacity|"
    r"HTTP[/ ]+429\b|"
    r"status(?:\s*code)?[:=\s]+429\b|"
    r"error(?:\s*code)?[:=\s]+429\b|"
    r"\b429\s+Too\s+Many\s+Requests\b"
)

QUOTA_PATTERN = re.compile(rf"({_QUOTA_CORE_PATTERN})", re.IGNORECASE)

GLOG_HEADER_RE = re.compile(
    r"^([IWEF])\d{4}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+([^\s\]]+):\d+\]\s*(.*)$"
)
LOG_QUOTA_PATTERN = re.compile(
    rf"(transport error\s*\(\s*ResourceExhausted\b|\(code\s+429\)|{_QUOTA_CORE_PATTERN})",
    re.IGNORECASE,
)
_LOG_FILE_SUPPORT_CACHE: dict[str, bool] = {}
_LOG_SEQ = itertools.count(1)

ANSI_SGR_RE = re.compile(rb"\x1b\[[0-9;?]*m")
ANSI_OTHER_RE = re.compile(
    rb"\x1b\[[0-9;?]*[ -/]*[@-ln-~]"
    rb"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    rb"|\x1bP.*?\x1b\\"
    rb"|\x1b[@-Z\\-_]",
    re.DOTALL,
)

TTY_RESET = (
    b"\x1b[?1049l"
    b"\x1b[r"
    b"\x1b[?7h"
    b"\x1b[?2026l"
    b"\x1b[?25h"
    b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1004l\x1b[?1006l"
    b"\x1b[?2004l"
    b"\x1b[?9001l"
    b"\x1b[>4m"
    b"\x1b[<u"
    b"\x1b[0 q"
    b"\x1b[0m"
    b"\r\x1b[J"
    b"\r\n"
)

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
CRYPTPROTECT_UI_FORBIDDEN = 0x1

STD_INPUT_HANDLE = -10
STD_OUTPUT_HANDLE = -11
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

ENABLE_PROCESSED_INPUT = 0x0001
ENABLE_LINE_INPUT = 0x0002
ENABLE_ECHO_INPUT = 0x0004
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200

ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
DISABLE_NEWLINE_AUTO_RETURN = 0x0008

PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_SUSPENDED = 0x00000004
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class CREDENTIAL_ATTRIBUTEW(ctypes.Structure):
    _fields_ = [
        ("Keyword", wintypes.LPWSTR),
        ("Flags", wintypes.DWORD),
        ("ValueSize", wintypes.DWORD),
        ("Value", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.POINTER(CREDENTIAL_ATTRIBUTEW)),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


class SMALL_RECT(ctypes.Structure):
    _fields_ = [
        ("Left", ctypes.c_short),
        ("Top", ctypes.c_short),
        ("Right", ctypes.c_short),
        ("Bottom", ctypes.c_short),
    ]


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", COORD),
        ("dwCursorPosition", COORD),
        ("wAttributes", wintypes.WORD),
        ("srWindow", SMALL_RECT),
        ("dwMaximumWindowSize", COORD),
    ]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_ubyte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", ctypes.c_size_t),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
advapi32.CredReadW.restype = wintypes.BOOL
advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
advapi32.CredWriteW.restype = wintypes.BOOL
advapi32.CredFree.argtypes = [ctypes.c_void_p]
advapi32.CredFree.restype = None

crypt32.CryptProtectData.argtypes = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
crypt32.CryptProtectData.restype = wintypes.BOOL
crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
crypt32.CryptUnprotectData.restype = wintypes.BOOL

kernel32.LocalFree.argtypes = [ctypes.c_void_p]
kernel32.LocalFree.restype = ctypes.c_void_p
kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
kernel32.GetStdHandle.restype = wintypes.HANDLE
kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetConsoleMode.restype = wintypes.BOOL
kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.SetConsoleMode.restype = wintypes.BOOL
kernel32.GetConsoleCP.argtypes = []
kernel32.GetConsoleCP.restype = wintypes.UINT
kernel32.SetConsoleCP.argtypes = [wintypes.UINT]
kernel32.SetConsoleCP.restype = wintypes.BOOL
kernel32.GetConsoleOutputCP.argtypes = []
kernel32.GetConsoleOutputCP.restype = wintypes.UINT
kernel32.SetConsoleOutputCP.argtypes = [wintypes.UINT]
kernel32.SetConsoleOutputCP.restype = wintypes.BOOL
kernel32.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(CONSOLE_SCREEN_BUFFER_INFO)]
kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
kernel32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]
kernel32.CreatePipe.restype = wintypes.BOOL
kernel32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kernel32.ReadFile.restype = wintypes.BOOL
kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kernel32.WriteFile.restype = wintypes.BOOL
kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
kernel32.CancelIoEx.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
kernel32.ResumeThread.restype = wintypes.DWORD
kernel32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
kernel32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
kernel32.DeleteProcThreadAttributeList.restype = None
kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION)]
kernel32.CreateProcessW.restype = wintypes.BOOL
kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.SetInformationJobObject.restype = wintypes.BOOL
kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateJobObject.restype = wintypes.BOOL

HAS_CONPTY = hasattr(kernel32, "CreatePseudoConsole")
if HAS_CONPTY:
    kernel32.CreatePseudoConsole.argtypes = [wintypes.DWORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    kernel32.CreatePseudoConsole.restype = ctypes.c_long
    kernel32.ResizePseudoConsole.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.ResizePseudoConsole.restype = ctypes.c_long
    kernel32.ClosePseudoConsole.argtypes = [wintypes.HANDLE]
    kernel32.ClosePseudoConsole.restype = None


def pack_coord(cols: int, rows: int) -> int:
    cols = max(20, min(cols, 32767))
    rows = max(5, min(rows, 32767))
    return ((rows & 0xFFFF) << 16) | (cols & 0xFFFF)


def safe_close_handle(handle) -> None:
    if handle and handle != INVALID_HANDLE_VALUE:
        kernel32.CloseHandle(handle)


def dpapi_protect(data: bytes) -> bytes:
    if not data:
        return b""
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    in_blob = DATA_BLOB(len(data), buf)
    out_blob = DATA_BLOB()
    ok = crypt32.CryptProtectData(ctypes.byref(in_blob), "agyp-profile", None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise OSError(f"CryptProtectData 失败 (WinError {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(data: bytes) -> bytes:
    if not data:
        return b""
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    in_blob = DATA_BLOB(len(data), buf)
    out_blob = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise OSError(f"CryptUnprotectData 失败 (WinError {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def wincred_read(target_name: str = CRED_TARGET) -> dict | None:
    pcred = ctypes.POINTER(CREDENTIALW)()
    ok = advapi32.CredReadW(target_name, CRED_TYPE_GENERIC, 0, ctypes.byref(pcred))
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise OSError(f"CredReadW 失败 (WinError {err})")
    try:
        cred = pcred.contents
        raw_blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize) if cred.CredentialBlobSize > 0 and cred.CredentialBlob else b""
        return {
            "target_name": cred.TargetName or target_name,
            "user_name": cred.UserName or "antigravity",
            "comment": cred.Comment or "",
            "target_alias": cred.TargetAlias or "",
            "persist": int(cred.Persist or CRED_PERSIST_LOCAL_MACHINE),
            "raw_blob": raw_blob,
        }
    finally:
        advapi32.CredFree(pcred)


def wincred_write(entry: dict) -> None:
    raw_blob: bytes = entry["raw_blob"]
    if not raw_blob:
        raise ValueError("凭据内容为空，拒绝写入 Credential Manager")
    blob_buf = (ctypes.c_ubyte * len(raw_blob)).from_buffer_copy(raw_blob)
    cred = CREDENTIALW()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = entry.get("target_name") or CRED_TARGET
    cred.Comment = entry.get("comment") or None
    cred.CredentialBlobSize = len(raw_blob)
    cred.CredentialBlob = blob_buf
    cred.Persist = int(entry.get("persist") or CRED_PERSIST_LOCAL_MACHINE)
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = entry.get("target_alias") or None
    cred.UserName = entry.get("user_name") or "antigravity"
    if not advapi32.CredWriteW(ctypes.byref(cred), 0):
        raise OSError(f"CredWriteW 失败 (WinError {ctypes.get_last_error()})")


def wincred_delete(target_name: str = CRED_TARGET) -> bool:
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    ok = advapi32.CredDeleteW(target_name, CRED_TYPE_GENERIC, 0)
    if not ok:
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return False
        raise OSError(f"CredDeleteW 失败 (WinError {err})")
    return True


def ensure_profile_dir() -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)


def natural_key(name: str):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


def get_executors() -> list[str]:
    if not PROFILE_DIR.exists():
        return []
    return sorted([p.stem for p in PROFILE_DIR.glob("exec*.json")], key=natural_key)


def read_state() -> str:
    try:
        return STATE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_state(role: str) -> None:
    STATE_FILE.write_text(f"{role}\n", encoding="utf-8")


def acquire_lock_with_warning():
    ensure_profile_dir()
    if not LOCK_FILE.exists() or LOCK_FILE.stat().st_size == 0:
        LOCK_FILE.write_bytes(b"0")
    fh = open(LOCK_FILE, "r+b")
    locked = False
    try:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        locked = True
    except OSError:
        print("[agyp] 警告: 检测到另一个 agyp 会话正在运行，并发切号可能导致 Windows 凭据互相覆盖。", file=sys.stderr)
    return fh, locked


def release_lock(fh, locked: bool) -> None:
    if locked:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    try:
        fh.close()
    except OSError:
        pass


def save_token(role: str) -> None:
    ensure_profile_dir()
    entry = wincred_read(CRED_TARGET)
    if not entry or not entry["raw_blob"]:
        print(f"[agyp] 错误: Windows 凭据管理器中未找到 '{CRED_TARGET}'，请先在 agy 中完成登录。", file=sys.stderr)
        sys.exit(1)
    protected = dpapi_protect(entry["raw_blob"])
    payload = {
        "format": "win-dpapi-v1",
        "target_name": entry["target_name"],
        "user_name": entry["user_name"],
        "comment": entry["comment"],
        "target_alias": entry["target_alias"],
        "persist": entry["persist"],
        "blob_b64": base64.b64encode(protected).decode("ascii"),
        "saved_at": datetime.now().isoformat(timespec="seconds"),
    }
    token_file = PROFILE_DIR / f"{role}.json"
    token_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_state(role)
    print(f"[agyp] 已通过 DPAPI 无损保存快照: {role} ({token_file})")


def apply_token(role: str) -> None:
    ensure_profile_dir()
    token_file = PROFILE_DIR / f"{role}.json"
    if not token_file.is_file():
        print(f"[agyp] 错误: 未找到 {token_file}，请先登录该账号并执行 agyp save {role}", file=sys.stderr)
        sys.exit(1)
    try:
        payload = json.loads(token_file.read_text(encoding="utf-8"))
        enc = base64.b64decode(payload["blob_b64"])
        raw_blob = dpapi_unprotect(enc) if payload.get("format") == "win-dpapi-v1" else enc
        wincred_write({
            "target_name": payload.get("target_name") or CRED_TARGET,
            "user_name": payload.get("user_name") or "antigravity",
            "comment": payload.get("comment") or "",
            "target_alias": payload.get("target_alias") or "",
            "persist": int(payload.get("persist") or CRED_PERSIST_LOCAL_MACHINE),
            "raw_blob": raw_blob,
        })
    except Exception as exc:
        print(f"[agyp] 错误: 恢复凭据快照 {token_file} 失败: {exc}", file=sys.stderr)
        sys.exit(1)
    write_state(role)


def logout_token() -> None:
    ensure_profile_dir()
    deleted = wincred_delete(CRED_TARGET)
    write_state("")
    if deleted:
        print(f"[agyp] 已清除 Windows 凭据 '{CRED_TARGET}' 及活动角色状态（已保存的 *.json 快照未受影响）。")
    else:
        print(f"[agyp] Windows 凭据 '{CRED_TARGET}' 不存在，已重置活动角色状态。")
    print("[agyp] 请运行 agy 完成新账号登录后，再执行 agyp save <角色名>。")


def sync_back_token(role: str) -> None:
    active_role = read_state()
    if active_role != role:
        return
    try:
        entry = wincred_read(CRED_TARGET)
    except OSError:
        return
    if not entry or not entry["raw_blob"]:
        return
    try:
        protected = dpapi_protect(entry["raw_blob"])
        payload = {
            "format": "win-dpapi-v1",
            "target_name": entry["target_name"],
            "user_name": entry["user_name"],
            "comment": entry["comment"],
            "target_alias": entry["target_alias"],
            "persist": entry["persist"],
            "blob_b64": base64.b64encode(protected).decode("ascii"),
            "saved_at": datetime.now().isoformat(timespec="seconds"),
        }
        (PROFILE_DIR / f"{role}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def next_executor_after(base_role: str) -> str:
    executors = get_executors()
    if not executors:
        print("[agyp] 错误: 未找到任何 exec*.json，请先执行 agyp save exec1", file=sys.stderr)
        sys.exit(1)
    if base_role in executors:
        return executors[(executors.index(base_role) + 1) % len(executors)]
    return executors[0]


def resolve_pwsh() -> str:
    env_pwsh = os.environ.get("AGYP_PWSH", "").strip()
    if env_pwsh and Path(env_pwsh).is_file():
        return env_pwsh
    found = shutil.which("pwsh") or shutil.which("pwsh.exe")
    if found:
        return found
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PowerShell" / "7" / "pwsh.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PowerShell" / "7-preview" / "pwsh.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "pwsh.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return shutil.which("powershell.exe") or "pwsh.exe"


def ensure_ps1_utf8_bom(ps1_path: Path) -> None:
    try:
        raw = ps1_path.read_bytes()
        if not raw.startswith(b"\xef\xbb\xbf"):
            raw.decode("utf-8")
            ps1_path.write_bytes(b"\xef\xbb\xbf" + raw)
    except (OSError, UnicodeDecodeError):
        pass


def resolve_agy_target() -> Path:
    configured = os.environ.get("AGY_BIN", "agyud").strip()
    search_dirs = [REAL_HOME / ".local" / "bin", REAL_HOME / "gemini" / "tools"]
    p = Path(configured)
    if p.is_file():
        return p.resolve()
    exts = (".exe", ".ps1", ".cmd", ".bat") if not p.suffix else (p.suffix,)
    base_name = p.stem if p.suffix else configured
    for directory in search_dirs:
        for ext in exts:
            cand = directory / f"{base_name}{ext}"
            if cand.is_file():
                return cand.resolve()
    found = shutil.which(configured)
    if found:
        found_path = Path(found).resolve()
        if not p.suffix and found_path.suffix.lower() in (".cmd", ".bat"):
            ps1_sibling = found_path.with_suffix(".ps1")
            if ps1_sibling.is_file():
                return ps1_sibling
        return found_path
    if configured == "agyud":
        agy_fallback = shutil.which("agy") or shutil.which("agy.exe")
        if agy_fallback:
            print(f"[agyp] 提示: 未找到 agyud，已回退至 {agy_fallback}（如需自定义请设置 $env:AGY_BIN）。", file=sys.stderr)
            return Path(agy_fallback).resolve()
    print(f"[agyp] 错误: 找不到可执行目标 '{configured}'，请检查 PATH 或设置 $env:AGY_BIN。", file=sys.stderr)
    sys.exit(1)


def build_launch_cmd(target: Path, args: list[str]) -> list[str]:
    suffix = target.suffix.lower()
    if suffix == ".ps1":
        ensure_ps1_utf8_bom(target)
        return [resolve_pwsh(), "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target), *args]
    if suffix in (".cmd", ".bat"):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(target), *args]
    return [str(target), *args]


def has_model_flag(args: list[str]) -> bool:
    return any(arg in ("-m", "--model") or arg.startswith("--model=") for arg in args)


def has_resume_flag(args: list[str]) -> bool:
    return any(
        arg in ("-c", "--continue", "-r", "--resume", "--conversation")
        or arg.startswith(("--resume=", "--conversation="))
        for arg in args
    )


def has_prompt_flag(args: list[str]) -> bool:
    return any(
        arg in ("-p", "--print", "--prompt", "-i", "--prompt-interactive")
        or arg.startswith(("--print=", "--prompt=", "--prompt-interactive="))
        for arg in args
    )


def build_relay_args(extra_args: list[str]) -> list[str]:
    if has_prompt_flag(extra_args):
        return list(extra_args)
    return ["-i", DEFAULT_RELAY_PROMPT, *extra_args]


def extract_log_file_arg(args: list[str]) -> str | None:
    for idx, arg in enumerate(args):
        if arg == "--log-file" and idx + 1 < len(args):
            return args[idx + 1]
        if arg.startswith("--log-file="):
            return arg.split("=", 1)[1]
    return None


def supports_log_file(target: Path) -> bool:
    key = str(target)
    cached = _LOG_FILE_SUPPORT_CACHE.get(key)
    if cached is not None:
        return cached
    env = os.environ.copy()
    env["AGYUD_FROM_AGYP"] = "1"
    env["AGYUD_SKIP_PATCH"] = "1"
    try:
        res = subprocess.run(
            build_launch_cmd(target, ["--help"]),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=10,
        )
        supported = "--log-file" in ((res.stdout or "") + (res.stderr or ""))
    except Exception:
        supported = False
    _LOG_FILE_SUPPORT_CACHE[key] = supported
    return supported


class LogQuotaWatcher:
    """Tail per-session agy glog output to detect real runtime quota errors."""

    def __init__(
        self,
        path: Path,
        initial_offset: int = 0,
        delete_on_close: bool = False,
        delete_if_empty: bool = False,
    ) -> None:
        self.path = path
        self._initial_offset = max(0, initial_offset)
        self.offset = self._initial_offset
        self.delete_on_close = delete_on_close
        self.delete_if_empty = delete_if_empty
        self.seen_output = False
        self._fd: int | None = None
        self._partial = b""
        self._level = ""
        self._source = ""

    def _ensure_open(self) -> bool:
        if self._fd is not None:
            return True
        try:
            self._fd = os.open(str(self.path), os.O_RDONLY)
        except OSError:
            return False
        if self.offset > 0:
            try:
                cur_size = os.fstat(self._fd).st_size
                if cur_size < self.offset:
                    self.offset = 0
                os.lseek(self._fd, self.offset, os.SEEK_SET)
            except OSError:
                self.offset = 0
        return True

    def _check_line(self, raw_line: bytes) -> bool:
        text = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not text:
            return False
        m = GLOG_HEADER_RE.match(text)
        if m:
            self._level = m.group(1)
            self._source = os.path.basename(m.group(2))
            body = m.group(3)
        else:
            body = text

        if self._level not in ("E", "F"):
            return False
        if self._source in ("input_loop.go", "telemetry.go", "client.go"):
            return False
        if "play.googleapis.com" in body or "recordTrajectoryAnalytics" in body:
            return False
        return bool(LOG_QUOTA_PATTERN.search(body))

    def poll(self, flush_partial: bool = False) -> bool:
        if not self._ensure_open():
            return False
        assert self._fd is not None
        try:
            st = os.fstat(self._fd)
            if st.st_size < self.offset:
                self.offset = 0
                self._partial = b""
                os.lseek(self._fd, 0, os.SEEK_SET)
        except OSError:
            pass

        while True:
            try:
                chunk = os.read(self._fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            self.offset += len(chunk)
            if self.offset > self._initial_offset:
                self.seen_output = True
            data = self._partial + chunk
            lines = data.split(b"\n")
            self._partial = lines.pop()
            for raw_line in lines:
                if self._check_line(raw_line):
                    return True

        if flush_partial and self._partial:
            raw_line = self._partial
            self._partial = b""
            if self._check_line(raw_line):
                return True
        return False

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        try:
            if self.delete_on_close:
                self.path.unlink(missing_ok=True)
            elif self.delete_if_empty and self.path.exists() and self.path.stat().st_size == 0:
                self.path.unlink(missing_ok=True)
        except OSError:
            pass


def prepare_session_log_watcher(target: Path, role_args: list[str]) -> tuple[list[str], LogQuotaWatcher | None]:
    if os.environ.get("AGYP_DISABLE_LOG_WATCH") == "1":
        return role_args, None

    user_log = extract_log_file_arg(role_args)
    if user_log:
        log_path = Path(user_log)
        try:
            initial_offset = log_path.stat().st_size if log_path.is_file() else 0
        except OSError:
            initial_offset = 0
        return role_args, LogQuotaWatcher(log_path, initial_offset=initial_offset)

    if not supports_log_file(target):
        return role_args, None

    if AGY_LOG_DIR.is_dir():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        seq = next(_LOG_SEQ)
        log_path = AGY_LOG_DIR / f"cli-agyp-{ts}-{os.getpid()}-{seq}.log"
        watcher = LogQuotaWatcher(log_path, initial_offset=0, delete_on_close=False, delete_if_empty=True)
    else:
        fd, tmp_name = tempfile.mkstemp(prefix="agyp-session-", suffix=".log")
        os.close(fd)
        log_path = Path(tmp_name)
        watcher = LogQuotaWatcher(log_path, initial_offset=0, delete_on_close=True)

    return ["--log-file", str(log_path), *role_args], watcher


def ensure_local_proxy_env() -> None:
    """Auto-detect local Clash/Sparkle/mihomo proxy if shell lacks proxy env vars."""
    if os.environ.get("AGY_DISABLE_AUTO_PROXY") == "1":
        return
    explicit = os.environ.get("AGY_PROXY_URL", "").strip()
    if explicit:
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            os.environ[k] = explicit
        os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
        os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
        return
    if any(os.environ.get(k) for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")):
        no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
        if "socks" in no_proxy or "://" in no_proxy:
            os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
            os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
        return
    for port, scheme in ((7890, "http"), (7897, "http"), (6152, "http"), (7891, "socks5"), (1080, "socks5"), (10808, "socks5")):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.05)
        try:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                http_url = f"{scheme}://127.0.0.1:{port}"
                socks_url = f"socks5://127.0.0.1:{port}"
                for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                    os.environ[k] = http_url
                os.environ["all_proxy"] = socks_url
                os.environ["ALL_PROXY"] = socks_url
                os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
                os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
                return
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass


def ensure_agy_patched(target: Path) -> bool:
    """Ensure underlying agy binary is patched in normal cooked console before entering ConPTY."""
    if os.environ.get("AGYUD_SKIP_PATCH") == "1":
        return False
    stem = target.stem.lower()
    if stem != "agyud" and os.environ.get("AGY_PATCH_ON_UPGRADE") != "1":
        return False
    if target.suffix.lower() not in (".ps1",):
        return False
    try:
        res = subprocess.run(
            build_launch_cmd(target, ["--patch-only"]),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except Exception as exc:
        print(f"[agyp] 警告: 预检查补丁失败 ({exc})，将继续启动。", file=sys.stderr)
        return False
    output = (res.stdout or "") + (res.stderr or "")
    if res.returncode != 0:
        msg = output.strip() or f"exit {res.returncode}"
        print(f"[agyp] 警告: agy 自动适配未完全成功 ({msg})，将继续启动。", file=sys.stderr)
        return False
    if "[WARN]" in output:
        for line in output.splitlines():
            if "[WARN]" in line:
                print(f"[agyp] {line}", file=sys.stderr)
    elif "[+]" in output or "all patches applied" in output:
        print("[agyp] 检测到 agy 升级，已完成自动适配签名。", file=sys.stderr)
    return True


def get_console_size(h_stdout) -> tuple[int, int]:
    csbi = CONSOLE_SCREEN_BUFFER_INFO()
    if kernel32.GetConsoleScreenBufferInfo(h_stdout, ctypes.byref(csbi)):
        cols = csbi.srWindow.Right - csbi.srWindow.Left + 1
        rows = csbi.srWindow.Bottom - csbi.srWindow.Top + 1
        if cols > 0 and rows > 0:
            return cols, rows
    sz = shutil.get_terminal_size((120, 30))
    return sz.columns, sz.lines


def write_handle_all(handle, data: bytes) -> bool:
    if not data:
        return True
    buf = (ctypes.c_char * len(data)).from_buffer_copy(data)
    written_total = 0
    total = len(data)
    written = wintypes.DWORD(0)
    while written_total < total:
        ok = kernel32.WriteFile(handle, ctypes.byref(buf, written_total), total - written_total, ctypes.byref(written), None)
        if not ok or written.value == 0:
            return False
        written_total += written.value
    return True


def clean_ansi(buf: bytes) -> str:
    no_sgr = ANSI_SGR_RE.sub(b"", buf)
    plain = ANSI_OTHER_RE.sub(b" ", no_sgr).decode("utf-8", errors="ignore")
    return re.sub(r"\s+", " ", plain)


def create_kill_on_close_job():
    h_job = kernel32.CreateJobObjectW(None, None)
    if not h_job:
        return None
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel32.SetInformationJobObject(h_job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info))
    return h_job


KITTY_CSI_U_RE = re.compile(rb"\x1b\[(\d+(?::\d*)*)(?:;(\d*)(?::(\d*))?(?:;[0-9:]*)?)?u")
MODIFY_OTHER_KEYS_RE = re.compile(rb"\x1b\[27;(\d+);(\d+)~")
WIN32_INPUT_RE = re.compile(rb"\x1b\[(\d*);(\d*);(\d*);(\d*);(\d*);(\d*)_")
INCOMPLETE_CSI_TAIL_RE = re.compile(rb"\x1b\[[0-9:;?=>]*$")
WIN32_ESC_PRESS = b"\x1b[27;1;27;1;0;1_\x1b[27;1;27;0;0;1_"


def _supports_win32_conpty_input() -> bool:
    # Windows 10 inbox conhost.exe (build < 22000) drops win32-input-mode sequences on ConPTY stdin.
    try:
        return sys.getwindowsversion().build >= 22000
    except Exception:
        return False


CONPTY_ESC_BYTES = WIN32_ESC_PRESS if _supports_win32_conpty_input() else b"\x1b"
TRAILING_ESC_RE = re.compile(rb"\x1b+$")
UNCLOSED_ST_ESC_TAIL_RE = re.compile(rb"\x1b[\]P_^X][^\x07\x1b]*\x1b$")
ENTER_WIN32_RE = re.compile(rb"\x1b\[13;\d*;\d*;(\d+);(\d*);(\d*)_")
ENTER_KITTY_RE = re.compile(rb"\x1b\[13(?::\d*)*(?:;(\d*)(?::(\d*))?(?:;[0-9:]*)?)?u")


def has_enter_key(data: bytes) -> bool:
    if b"\r" in data or b"\n" in data:
        return True
    for m in ENTER_KITTY_RE.finditer(data):
        mod = int(m.group(1)) if m.group(1) else 1
        event_type = int(m.group(2)) if m.group(2) else 1
        if ((mod - 1) & 0x3F) == 0 and event_type != 3:
            return True
    for m in ENTER_WIN32_RE.finditer(data):
        kd = int(m.group(1) or 0)
        cs = int(m.group(2) or 0)
        if kd != 0 and (cs & 0x000F) == 0:
            return True
    return False


def record_quota_windows(text: str, windows: set[str]) -> None:
    for m in QUOTA_PATTERN.finditer(text):
        snippet = text[max(0, m.start() - 35) : min(len(text), m.end() + 45)].strip().lower()
        if snippet:
            windows.add(snippet)


def has_new_quota_match(text: str, baseline_windows: set[str]) -> bool:
    for m in QUOTA_PATTERN.finditer(text):
        match_len = m.end() - m.start()
        snippet = text[max(0, m.start() - 35) : min(len(text), m.end() + 45)].strip().lower()
        is_baseline = any(
            snippet == b
            or (len(b) > match_len + 10 and b in snippet)
            or (len(snippet) > match_len + 10 and snippet in b)
            for b in baseline_windows
        )
        if not is_baseline:
            return True
    return False


def split_incomplete_utf8(data: bytes) -> tuple[bytes, bytes]:
    """Hold back 1..3 trailing bytes only when they form an incomplete UTF-8 sequence."""
    if not data or data[-1] < 0x80:
        return data, b""
    n = len(data)
    for back in range(1, min(4, n) + 1):
        idx = n - back
        b = data[idx]
        if 0x80 <= b <= 0xBF:
            continue
        if 0xC2 <= b <= 0xDF:
            return (data[:idx], data[idx:]) if back < 2 else (data, b"")
        if 0xE0 <= b <= 0xEF:
            return (data[:idx], data[idx:]) if back < 3 else (data, b"")
        if 0xF0 <= b <= 0xF4:
            return (data[:idx], data[idx:]) if back < 4 else (data, b"")
        break
    return data, b""


def map_ctrl_code(code: int) -> bytes | None:
    if 97 <= code <= 122 or 65 <= code <= 90:
        return bytes([code & 0x1F])
    return {
        32: b"\x00",
        64: b"\x00",
        91: b"\x1b",
        92: b"\x1c",
        93: b"\x1d",
        94: b"\x1e",
        95: b"\x1f",
        45: b"\x1f",
        47: b"\x1f",
    }.get(code)


def map_alt_code(code: int, shift: bool = False) -> bytes | None:
    if code == 13:
        return b"\x1b\r"
    if code in (8, 127):
        return b"\x1b\x7f"
    if 32 <= code <= 126:
        ch = chr(code)
        if shift and "a" <= ch <= "z":
            ch = ch.upper()
        return b"\x1b" + ch.encode("ascii")
    return None


def normalize_vt_input(data: bytes) -> tuple[bytes, int]:
    presses = data.count(b"\x03")

    def repl_kitty(m: re.Match[bytes]) -> bytes:
        nonlocal presses
        codes = [int(x) for x in m.group(1).split(b":") if x]
        if not codes:
            return m.group(0)
        mod = int(m.group(2)) if m.group(2) else 1
        event_type = int(m.group(3)) if m.group(3) else 1
        mask = (mod - 1) & 0x3F
        if event_type == 3:
            return b""
        if mask in (4, 6):
            ctrl_byte = None
            for c in codes:
                ctrl_byte = map_ctrl_code(c)
                if ctrl_byte is not None:
                    break
            if ctrl_byte is not None:
                if mask == 4 and ctrl_byte == b"\x03" and event_type == 1:
                    presses += 1
                return (b"\x1b" + ctrl_byte) if mask == 6 else ctrl_byte
        elif mask in (2, 3):
            alt_seq = map_alt_code(codes[0], shift=(mask == 3))
            if alt_seq is not None:
                return alt_seq
        elif mask == 1 and codes[0] == 9:
            return b"\x1b[Z"
        elif mask == 0:
            if codes[0] == 27:
                # On Windows 11+ ConPTY, emit explicit Win32 VK_ESCAPE press; on Windows 10 conhost.exe, emit raw 0x1B.
                return CONPTY_ESC_BYTES
            plain = {13: b"\r", 9: b"\t", 127: b"\x7f"}.get(codes[0])
            if plain is not None:
                return plain
        return m.group(0)

    def repl_mok(m: re.Match[bytes]) -> bytes:
        nonlocal presses
        mod = int(m.group(1))
        mask = ((mod - 1) & 0x3F) if mod > 0 else 0
        keycode = int(m.group(2))
        if mask in (4, 6):
            ctrl_byte = map_ctrl_code(keycode)
            if ctrl_byte is not None:
                if mask == 4 and ctrl_byte == b"\x03":
                    presses += 1
                return (b"\x1b" + ctrl_byte) if mask == 6 else ctrl_byte
        elif mask in (2, 3):
            alt_seq = map_alt_code(keycode, shift=(mask == 3))
            if alt_seq is not None:
                return alt_seq
        elif mask == 1 and keycode == 9:
            return b"\x1b[Z"
        elif mask == 0 and keycode == 27:
            return CONPTY_ESC_BYTES
        return m.group(0)

    def repl_win32(m: re.Match[bytes]) -> bytes:
        nonlocal presses
        vk = int(m.group(1) or 0)
        uc = int(m.group(3) or 0)
        kd = int(m.group(4) or 0)
        cs = int(m.group(5) or 0)
        rc = max(1, int(m.group(6) or 1))
        has_ctrl = (cs & 0x000C) != 0
        has_alt = (cs & 0x0003) != 0
        has_shift = (cs & 0x0010) != 0
        if has_ctrl and not has_shift:
            ctrl_byte = bytes([uc]) if 1 <= uc <= 31 else map_ctrl_code(vk)
            if ctrl_byte is not None:
                if kd == 0:
                    return b""
                if not has_alt and ctrl_byte == b"\x03":
                    presses += rc
                unit = (b"\x1b" + ctrl_byte) if has_alt else ctrl_byte
                return unit * rc
        elif has_alt and not has_ctrl:
            alt_seq = map_alt_code(uc, shift=has_shift) if uc else None
            if alt_seq is None and vk == 13:
                alt_seq = b"\x1b\r"
            elif alt_seq is None and vk == 8:
                alt_seq = b"\x1b\x7f"
            elif alt_seq is None and 65 <= vk <= 90:
                alt_seq = map_alt_code(vk if has_shift else vk + 32)
            elif alt_seq is None and 48 <= vk <= 57 and not has_shift:
                alt_seq = map_alt_code(vk)
            if alt_seq is not None:
                return (alt_seq * rc) if kd != 0 else b""
        elif has_shift and not has_ctrl and not has_alt and vk == 9:
            return (b"\x1b[Z" * rc) if kd != 0 else b""
        elif not has_ctrl and not has_alt and not has_shift and vk == 27:
            # Match vk == 27 only; vk == 0, uc == 27 is a synthesized VT escape prefix (e.g. arrows/CSI replies).
            return (CONPTY_ESC_BYTES * rc) if kd != 0 else b""
        return m.group(0)

    out = KITTY_CSI_U_RE.sub(repl_kitty, data)
    out = MODIFY_OTHER_KEYS_RE.sub(repl_mok, out)
    out = WIN32_INPUT_RE.sub(repl_win32, out)
    if out.endswith(b"\x1b") and not UNCLOSED_ST_ESC_TAIL_RE.search(out):
        out = TRAILING_ESC_RE.sub(lambda m: CONPTY_ESC_BYTES * len(m.group(0)), out)
    return out, presses


def run_conpty_session(
    cmd: list[str],
    skip_child_patch: bool = False,
    enable_quota_watch: bool = True,
    log_watcher: LogQuotaWatcher | None = None,
) -> tuple[bool, float]:
    prev_skip = os.environ.get("AGYUD_SKIP_PATCH")
    if skip_child_patch:
        os.environ["AGYUD_SKIP_PATCH"] = "1"
    try:
        return _run_conpty_session_impl(cmd, enable_quota_watch=enable_quota_watch, log_watcher=log_watcher)
    finally:
        if log_watcher is not None:
            log_watcher.close()
        if skip_child_patch:
            if prev_skip is None:
                os.environ.pop("AGYUD_SKIP_PATCH", None)
            else:
                os.environ["AGYUD_SKIP_PATCH"] = prev_skip


def _run_conpty_session_impl(
    cmd: list[str],
    enable_quota_watch: bool = True,
    log_watcher: LogQuotaWatcher | None = None,
) -> tuple[bool, float]:
    h_stdin = kernel32.GetStdHandle(STD_INPUT_HANDLE)
    h_stdout = kernel32.GetStdHandle(STD_OUTPUT_HANDLE)
    orig_in_mode = wintypes.DWORD(0)
    orig_out_mode = wintypes.DWORD(0)
    is_console = bool(
        HAS_CONPTY
        and kernel32.GetConsoleMode(h_stdin, ctypes.byref(orig_in_mode))
        and kernel32.GetConsoleMode(h_stdout, ctypes.byref(orig_out_mode))
    )

    if not is_console:
        start = time.monotonic()
        try:
            subprocess.run(cmd)
        except KeyboardInterrupt:
            pass
        quota_hit = bool(enable_quota_watch and log_watcher is not None and log_watcher.poll(flush_partial=True))
        return quota_hit, time.monotonic() - start

    orig_in_cp = kernel32.GetConsoleCP()
    orig_out_cp = kernel32.GetConsoleOutputCP()
    # Set UTF-8 code pages before spawning ConPTY so host/child agree from initialization.
    kernel32.SetConsoleCP(65001)
    kernel32.SetConsoleOutputCP(65001)

    def restore_console_cp() -> None:
        if orig_in_cp:
            kernel32.SetConsoleCP(orig_in_cp)
        if orig_out_cp:
            kernel32.SetConsoleOutputCP(orig_out_cp)

    pty_in_read = wintypes.HANDLE()
    pty_in_write = wintypes.HANDLE()
    pty_out_read = wintypes.HANDLE()
    pty_out_write = wintypes.HANDLE()
    h_pc = wintypes.HANDLE()
    h_job = None
    pi = PROCESS_INFORMATION()
    attr_initialized = False
    attr_buf = None

    sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, False)
    if not kernel32.CreatePipe(ctypes.byref(pty_in_read), ctypes.byref(pty_in_write), ctypes.byref(sa), 0):
        restore_console_cp()
        raise OSError(f"CreatePipe(in) 失败: WinError {ctypes.get_last_error()}")
    if not kernel32.CreatePipe(ctypes.byref(pty_out_read), ctypes.byref(pty_out_write), ctypes.byref(sa), 0):
        safe_close_handle(pty_in_read)
        safe_close_handle(pty_in_write)
        restore_console_cp()
        raise OSError(f"CreatePipe(out) 失败: WinError {ctypes.get_last_error()}")

    cols, rows = get_console_size(h_stdout)
    hr = kernel32.CreatePseudoConsole(pack_coord(cols, rows), pty_in_read, pty_out_write, 0, ctypes.byref(h_pc))
    if hr != 0:
        for h in (pty_in_read, pty_in_write, pty_out_read, pty_out_write):
            safe_close_handle(h)
        restore_console_cp()
        raise OSError(f"CreatePseudoConsole 失败: HRESULT 0x{hr & 0xFFFFFFFF:08X}")

    try:
        attr_size = ctypes.c_size_t(0)
        kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
        attr_buf = ctypes.create_string_buffer(attr_size.value)
        if not kernel32.InitializeProcThreadAttributeList(attr_buf, 1, 0, ctypes.byref(attr_size)):
            raise OSError(f"InitializeProcThreadAttributeList 失败: WinError {ctypes.get_last_error()}")
        attr_initialized = True

        if not kernel32.UpdateProcThreadAttribute(attr_buf, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, h_pc, ctypes.sizeof(wintypes.HANDLE), None, None):
            raise OSError(f"UpdateProcThreadAttribute 失败: WinError {ctypes.get_last_error()}")

        si = STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        si.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)

        cmdline_buf = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
        ok = kernel32.CreateProcessW(
            None, cmdline_buf, None, None, False,
            EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED,
            None, os.getcwd(), ctypes.byref(si), ctypes.byref(pi),
        )
        if not ok:
            raise OSError(f"CreateProcessW 失败 ({cmd[0]}): WinError {ctypes.get_last_error()}")

        h_job = create_kill_on_close_job()
        if h_job:
            kernel32.AssignProcessToJobObject(h_job, pi.hProcess)
        kernel32.ResumeThread(pi.hThread)
    except Exception:
        if attr_initialized and attr_buf is not None:
            kernel32.DeleteProcThreadAttributeList(attr_buf)
        kernel32.ClosePseudoConsole(h_pc)
        for h in (pty_in_read, pty_in_write, pty_out_read, pty_out_write, h_job):
            safe_close_handle(h)
        restore_console_cp()
        raise

    if attr_initialized and attr_buf is not None:
        kernel32.DeleteProcThreadAttributeList(attr_buf)

    safe_close_handle(pty_in_read)
    safe_close_handle(pty_out_write)

    new_in_mode = (orig_in_mode.value & ~(ENABLE_PROCESSED_INPUT | ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT | 0x0010 | 0x0008)) | ENABLE_VIRTUAL_TERMINAL_INPUT
    kernel32.SetConsoleMode(h_stdin, new_in_mode)

    new_out_mode = orig_out_mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING | DISABLE_NEWLINE_AUTO_RETURN
    if not kernel32.SetConsoleMode(h_stdout, new_out_mode):
        kernel32.SetConsoleMode(h_stdout, orig_out_mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING)

    is_resume_session = has_resume_flag(cmd[1:])
    is_resume_only = is_resume_session and not has_prompt_flag(cmd[1:])
    try:
        grace_default = "8.0" if is_resume_session else "3.0"
        startup_grace = max(0.0, float(os.environ.get("AGYP_STARTUP_GRACE_SEC", grace_default)))
    except ValueError:
        startup_grace = 8.0 if is_resume_session else 3.0

    stop_input = threading.Event()
    stop_output_display = threading.Event()
    quota_hit_event = threading.Event()
    user_abort_event = threading.Event()
    start_time = time.monotonic()
    debug_input = os.environ.get("AGYP_DEBUG_INPUT", "").strip() == "1"
    debug_log = PROFILE_DIR / "input_debug.log"
    state_lock = threading.Lock()
    tail_buf = bytearray()
    baseline_buf = bytearray()
    baseline_windows: set[str] = set()
    exit_tail_buf = bytearray()
    tail_dirty = False
    quota_armed = not is_resume_only
    abort_deadline: float | None = None
    tui_exit_deadline: float | None = None
    tui_exited = False
    exit_reason = "unknown"

    def flush_baseline_locked() -> None:
        if baseline_buf:
            record_quota_windows(clean_ansi(bytes(baseline_buf)), baseline_windows)
            baseline_buf.clear()

    def output_pump() -> None:
        nonlocal tail_dirty, tui_exit_deadline
        buf = (ctypes.c_char * 16384)()
        n_read = wintypes.DWORD(0)
        utf8_tail = b""
        while True:
            ok = kernel32.ReadFile(pty_out_read, buf, 16384, ctypes.byref(n_read), None)
            if not ok or n_read.value == 0:
                break
            raw_chunk = bytes(buf[: n_read.value])
            if not stop_output_display.is_set():
                # Avoid splitting multi-byte UTF-8 glyphs across WriteFile calls (prevents mojibake & cursor drift).
                chunk, utf8_tail = split_incomplete_utf8(utf8_tail + raw_chunk)
                if chunk:
                    write_handle_all(h_stdout, chunk)
                now_out = time.monotonic()
                with state_lock:
                    if (now_out - start_time) >= 0.5:
                        exit_tail_buf.extend(raw_chunk)
                        if len(exit_tail_buf) > 512:
                            del exit_tail_buf[:-512]
                        # Do not match "\x1b[0 q" here: TUI modals (e.g. /quota + Esc) reset cursor/keyboard mode mid-session.
                        if b"\x1b[>4m\x1b[<1u" in exit_tail_buf and (
                            b"Resume with -c" in exit_tail_buf
                            or b"Caught panic:" in exit_tail_buf
                        ):
                            if tui_exit_deadline is None:
                                tui_exit_deadline = now_out + 1.2
                    use_pty_fallback = enable_quota_watch and not (
                        log_watcher is not None and log_watcher.seen_output
                    )
                    if use_pty_fallback:
                        if not quota_armed or (now_out - start_time) < startup_grace:
                            if is_resume_session:
                                baseline_buf.extend(raw_chunk)
                                if len(baseline_buf) > 16384:
                                    record_quota_windows(clean_ansi(bytes(baseline_buf)), baseline_windows)
                                    del baseline_buf[:-2048]
                        else:
                            flush_baseline_locked()
                            tail_buf.extend(raw_chunk)
                            if len(tail_buf) > 8192:
                                del tail_buf[:-8192]
                            tail_dirty = True
                    elif log_watcher is not None and log_watcher.seen_output and tail_buf:
                        tail_buf.clear()
                        tail_dirty = False
        if utf8_tail and not stop_output_display.is_set():
            write_handle_all(h_stdout, utf8_tail)

    def input_pump() -> None:
        nonlocal abort_deadline, quota_armed, tail_dirty
        ibuf = (ctypes.c_char * 1024)()
        n_read = wintypes.DWORD(0)
        last_ctrl_c = 0.0
        esc_buf = b""
        utf8_in_tail = b""
        while not stop_input.is_set():
            ok = kernel32.ReadFile(h_stdin, ibuf, 1024, ctypes.byref(n_read), None)
            if not ok:
                break
            if n_read.value == 0:
                continue
            raw, utf8_in_tail = split_incomplete_utf8(utf8_in_tail + bytes(ibuf[: n_read.value]))
            if not raw:
                continue
            if not esc_buf and b"\x03" not in raw and b"\x1b" not in raw:
                forward_chunk = raw
                presses = 0
                entered = b"\r" in raw or b"\n" in raw
            else:
                combined = esc_buf + raw
                tail_m = INCOMPLETE_CSI_TAIL_RE.search(combined)
                if tail_m and len(tail_m.group(0)) < 32:
                    parse_chunk = combined[: tail_m.start()]
                    esc_buf = tail_m.group(0)
                else:
                    parse_chunk = combined
                    esc_buf = b""
                entered = has_enter_key(parse_chunk)
                forward_chunk, presses = normalize_vt_input(parse_chunk)

            if is_resume_session and entered:
                with state_lock:
                    if not quota_armed:
                        flush_baseline_locked()
                        quota_armed = True
                    tail_buf.clear()
                    tail_dirty = False

            if debug_input:
                try:
                    with open(debug_log, "a", encoding="utf-8") as df:
                        df.write(f"{time.time():.3f} presses={presses} raw={raw!r} fwd={forward_chunk!r}\n")
                except OSError:
                    pass

            if presses > 0:
                now = time.monotonic()
                force_now = False
                with state_lock:
                    if abort_deadline is not None:
                        if (now - last_ctrl_c) >= 0.15:
                            force_now = True
                    elif presses >= 2 or (now - last_ctrl_c) <= 1.5:
                        abort_deadline = now + 1.5
                    last_ctrl_c = now
                if force_now:
                    if forward_chunk:
                        write_handle_all(pty_in_write, forward_chunk)
                    user_abort_event.set()
                    stop_output_display.set()
                    break

            if forward_chunk and not write_handle_all(pty_in_write, forward_chunk):
                break

    out_thread = threading.Thread(target=output_pump, daemon=True)
    in_thread = threading.Thread(target=input_pump, daemon=True)
    out_thread.start()
    in_thread.start()

    last_size = (cols, rows)
    last_quota_scan = 0.0
    child_exited = False
    try:
        while True:
            wait_res = kernel32.WaitForSingleObject(pi.hProcess, 50)
            if wait_res == WAIT_OBJECT_0:
                child_exited = True
                exit_reason = "child_exited"
                break
            if user_abort_event.is_set():
                exit_reason = "user_abort_double_ctrl_c"
                break
            now = time.monotonic()
            with state_lock:
                cur_abort_dl = abort_deadline
                cur_tui_dl = tui_exit_deadline
            if cur_abort_dl is not None and now >= cur_abort_dl:
                user_abort_event.set()
                exit_reason = "user_abort_deadline"
                stop_output_display.set()
                break
            if cur_tui_dl is not None and now >= cur_tui_dl:
                tui_exited = True
                exit_reason = "tui_exit_deadline"
                stop_output_display.set()
                break
            if enable_quota_watch and (now - last_quota_scan) >= 0.25:
                last_quota_scan = now
                if log_watcher is not None and log_watcher.poll():
                    quota_hit_event.set()
                    exit_reason = "quota_hit_log"
                    stop_output_display.set()
                    break
                if (now - start_time) >= startup_grace and not (
                    log_watcher is not None and log_watcher.seen_output
                ):
                    snapshot = None
                    baseline_snap: set[str] | None = None
                    with state_lock:
                        if quota_armed and tail_dirty:
                            flush_baseline_locked()
                            snapshot = bytes(tail_buf)
                            baseline_snap = set(baseline_windows) if is_resume_session else set()
                            tail_dirty = False
                    if snapshot is not None:
                        cleaned_snap = clean_ansi(snapshot)
                        matched = (
                            has_new_quota_match(cleaned_snap, baseline_snap)
                            if baseline_snap
                            else bool(QUOTA_PATTERN.search(cleaned_snap))
                        )
                        if matched:
                            quota_hit_event.set()
                            exit_reason = "quota_hit_pty"
                            stop_output_display.set()
                            break
            cur_size = get_console_size(h_stdout)
            if cur_size != last_size:
                kernel32.ResizePseudoConsole(h_pc, pack_coord(cur_size[0], cur_size[1]))
                last_size = cur_size
    finally:
        stop_input.set()
        cancel_deadline = time.monotonic() + 1.0
        while in_thread.is_alive() and time.monotonic() < cancel_deadline:
            kernel32.CancelIoEx(h_stdin, None)
            in_thread.join(timeout=0.05)

        safe_close_handle(pty_in_write)

        if child_exited and not (quota_hit_event.is_set() or user_abort_event.is_set() or tui_exited):
            # Allow child's trailing exit output to flush to stdout before silencing ConPTY's ClosePseudoConsole screen clear.
            time.sleep(0.05)
            stop_output_display.set()
            kernel32.ClosePseudoConsole(h_pc)
            if h_job:
                kernel32.TerminateJobObject(h_job, 0)
        else:
            stop_output_display.set()
            kernel32.ClosePseudoConsole(h_pc)
            wait_ms = 2000 if quota_hit_event.is_set() else (600 if tui_exited else 1500)
            if kernel32.WaitForSingleObject(pi.hProcess, wait_ms) == WAIT_TIMEOUT:
                if h_job:
                    kernel32.TerminateJobObject(h_job, 1)
                kernel32.WaitForSingleObject(pi.hProcess, 2000)
            elif h_job:
                kernel32.TerminateJobObject(h_job, 0)

        out_thread.join(timeout=1.5)
        for h in (pty_out_read, pi.hThread, pi.hProcess, h_job):
            safe_close_handle(h)

        # Always emit TTY_RESET while VT processing is still enabled so scroll margins/modes/trailing inline UI never stick.
        write_handle_all(h_stdout, TTY_RESET)

        kernel32.SetConsoleMode(h_stdin, orig_in_mode.value)
        kernel32.SetConsoleMode(h_stdout, orig_out_mode.value)
        restore_console_cp()

        if log_watcher is not None:
            if (
                enable_quota_watch
                and not quota_hit_event.is_set()
                and not user_abort_event.is_set()
                and not tui_exited
            ):
                if log_watcher.poll(flush_partial=True):
                    quota_hit_event.set()
                    exit_reason = "quota_hit_log_final"

        if debug_input:
            try:
                with open(debug_log, "a", encoding="utf-8") as df:
                    df.write(f"{time.time():.3f} EXIT reason={exit_reason} elapsed={time.monotonic() - start_time:.2f}s tail={bytes(exit_tail_buf[-160:])!r}\n")
            except OSError:
                pass

    return quota_hit_event.is_set(), time.monotonic() - start_time


def run_with_auto_relay(start_role: str, initial_args: list[str]) -> None:
    target = resolve_agy_target()
    exec_model = os.environ.get("AGY_EXEC_MODEL", "").strip()
    try:
        reset_after_sec = float(os.environ.get("AGYP_RESET_AFTER_SEC", "1800"))
    except ValueError:
        reset_after_sec = 1800.0

    current_role = start_role
    current_args = list(initial_args)
    consecutive_rotations = 0

    while True:
        skip_child_patch = ensure_agy_patched(target)
        apply_token(current_role)
        executors = get_executors()
        max_rotations = max(len(executors), 1)
        print(f"[agyp] 启动执行角色: {current_role} (号池可用: {max_rotations})", flush=True)

        role_args = list(current_args)
        if exec_model and not has_model_flag(role_args):
            role_args = ["--model", exec_model, *role_args]
        role_args, log_watcher = prepare_session_log_watcher(target, role_args)
        cmd = build_launch_cmd(target, role_args)

        quota_hit, elapsed = run_conpty_session(
            cmd,
            skip_child_patch=skip_child_patch,
            log_watcher=log_watcher,
        )
        sync_back_token(current_role)

        if not quota_hit:
            break

        if elapsed >= reset_after_sec:
            consecutive_rotations = 0

        consecutive_rotations += 1
        if consecutive_rotations >= max_rotations:
            print(f"[agyp] 号池内全部 {max_rotations} 个执行账号均已触发限额，停止自动接力。", file=sys.stderr)
            sys.exit(1)

        next_role = next_executor_after(current_role)
        print(f"[agyp] 检测到 {current_role} 配额受限，自动切换至 {next_role} 并注入续跑指令...", file=sys.stderr, flush=True)
        current_role = next_role
        current_args = ["-i", DEFAULT_RELAY_PROMPT]
        time.sleep(1.0)


def run_planner(args: list[str]) -> None:
    target = resolve_agy_target()
    skip_child_patch = ensure_agy_patched(target)
    plan_model = os.environ.get("AGY_PLAN_MODEL", "").strip()
    apply_token("planner")
    print("[agyp] 启动规划角色: planner", flush=True)
    role_args = list(args)
    if plan_model and not has_model_flag(role_args):
        role_args = ["--model", plan_model, *role_args]
    child_env = os.environ.copy()
    child_env["AGYUD_FROM_AGYP"] = "1"
    if skip_child_patch:
        child_env["AGYUD_SKIP_PATCH"] = "1"
    try:
        subprocess.run(build_launch_cmd(target, role_args), env=child_env)
    except KeyboardInterrupt:
        pass
    finally:
        sync_back_token("planner")


def run_keepalive() -> None:
    target = resolve_agy_target()
    skip_child_patch = ensure_agy_patched(target)
    exec_model = os.environ.get("AGY_EXEC_MODEL", "").strip()
    prev_role = read_state() or "planner"
    profiles = sorted(PROFILE_DIR.glob("*.json"), key=lambda p: natural_key(p.stem))
    if not profiles:
        print("[keepalive] 暂无 .json 快照文件")
        return
    child_env = os.environ.copy()
    if skip_child_patch:
        child_env["AGYUD_SKIP_PATCH"] = "1"
    for f in profiles:
        role = f.stem
        apply_token(role)
        role_args = ["--model", exec_model, "-p", "reply ok"] if exec_model else ["-p", "reply ok"]
        subprocess.run(build_launch_cmd(target, role_args), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=child_env)
        sync_back_token(role)
        print(f"[keepalive] {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 已刷新: {role}")
    if (PROFILE_DIR / f"{prev_role}.json").is_file():
        apply_token(prev_role)


def show_status() -> None:
    current = read_state() or "未知"
    executors = get_executors()
    print(f"当前激活角色: {current}")
    print(f"凭据目标条目: {CRED_TARGET}")
    print(f"已识别的执行号池: {' '.join(executors) if executors else '(无)'}")
    profiles = sorted(PROFILE_DIR.glob("*.json"), key=lambda p: natural_key(p.stem))
    if not profiles:
        print("暂无 .json 快照文件")
        return
    for p in profiles:
        st = p.stat()
        print(f"  {p.name:<18} {st.st_size:>6} B   {datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M')}")


def parse_usage_json(output: str) -> dict | None:
    for line in reversed(output.splitlines()):
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def format_reset_time(iso_str: str | None) -> str:
    if not iso_str or iso_str.startswith("1970-01-01"):
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local_dt = dt.astimezone()
        return local_dt.strftime("%m-%d %H:%M")
    except ValueError:
        return ""


def extract_usage_buckets(payload: dict) -> dict[str, dict]:
    buckets_by_id: dict[str, dict] = {}
    groups = ((payload.get("command") or {}).get("data") or {}).get("groups") or []
    for grp in groups:
        for b in grp.get("buckets") or []:
            bid = b.get("id")
            if bid:
                buckets_by_id[bid] = b
    return buckets_by_id


def format_bucket_cell(bucket: dict | None) -> str:
    if not bucket:
        return "-"
    frac = bucket.get("remaining_fraction")
    if frac is None:
        return "-"
    pct = max(0.0, min(100.0, float(frac) * 100.0))
    reset = format_reset_time(bucket.get("reset_time"))
    if reset and pct < 99.95:
        return f"{pct:5.1f}% ({reset})"
    return f"{pct:5.1f}%"


def run_usage(args: list[str]) -> None:
    as_json = False
    filter_roles: list[str] = []
    for a in args:
        if a in ("--json", "-j"):
            as_json = True
        elif not a.startswith("-"):
            filter_roles.append(a)

    all_profiles = sorted(PROFILE_DIR.glob("*.json"), key=lambda p: natural_key(p.stem))
    if not all_profiles:
        print("[usage] 暂无 .json 快照文件")
        return

    if filter_roles:
        wanted = set(filter_roles)
        profiles = [p for p in all_profiles if p.stem in wanted]
        missing = [r for r in filter_roles if r not in {p.stem for p in profiles}]
        if missing:
            print(f"[usage] 警告: 未找到角色快照: {', '.join(missing)}", file=sys.stderr)
        if not profiles:
            return
    else:
        profiles = all_profiles

    target = resolve_agy_target()
    prev_role = read_state() or ""
    results: list[dict] = []
    child_env = os.environ.copy()
    child_env["AGYUD_FROM_AGYP"] = "1"
    child_env["AGYUD_SKIP_PATCH"] = "1"

    try:
        for idx, f in enumerate(profiles, 1):
            role = f.stem
            if not as_json:
                print(f"[usage] ({idx}/{len(profiles)}) 正在查询 {role} ...", file=sys.stderr, flush=True)
            apply_token(role)
            entry: dict = {"role": role, "active": role == prev_role, "ok": False}
            try:
                proc = subprocess.run(
                    build_launch_cmd(target, ["usage", "--json"]),
                    capture_output=True,
                    env=child_env,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=45,
                )
                payload = parse_usage_json(proc.stdout or "")
                if payload and payload.get("status") == "SUCCESS":
                    entry["ok"] = True
                    entry["buckets"] = extract_usage_buckets(payload)
                    entry["raw"] = (payload.get("command") or {}).get("data")
                else:
                    err_text = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
                    last_line = err_text.splitlines()[-1] if err_text else f"exit code {proc.returncode}"
                    entry["error"] = last_line[:120]
            except subprocess.TimeoutExpired:
                entry["error"] = "查询超时 (>45s)"
            except Exception as exc:
                entry["error"] = str(exc)[:120]
            finally:
                sync_back_token(role)
            results.append(entry)
    finally:
        if prev_role and (PROFILE_DIR / f"{prev_role}.json").is_file():
            apply_token(prev_role)

    if as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return

    header = (
        f"{'角色':<14} {'Gemini 5h':<20} {'Gemini Weekly':<20} "
        f"{'Claude/GPT 5h':<20} {'Claude/GPT Weekly':<20}"
    )
    print()
    print(header)
    print("-" * len(header))

    bucket_keys = ("gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly")
    sums = {k: 0.0 for k in bucket_keys}
    counts = {k: 0 for k in bucket_keys}
    ok_count = 0

    for item in results:
        mark = "* " if item["active"] else "  "
        role_label = f"{mark}{item['role']}"
        if not item["ok"]:
            print(f"{role_label:<14} [失败] {item.get('error', '未知错误')}")
            continue
        ok_count += 1
        bmap = item["buckets"]
        cells = []
        for k in bucket_keys:
            b = bmap.get(k)
            cells.append(format_bucket_cell(b))
            if b and b.get("remaining_fraction") is not None:
                sums[k] += max(0.0, min(100.0, float(b["remaining_fraction"]) * 100.0))
                counts[k] += 1
        print(f"{role_label:<14} {cells[0]:<20} {cells[1]:<20} {cells[2]:<20} {cells[3]:<20}")

    print("-" * len(header))
    avg_parts = []
    label_map = {
        "gemini-5h": "Gemini 5h",
        "gemini-weekly": "Gemini Weekly",
        "3p-5h": "Claude/GPT 5h",
        "3p-weekly": "Claude/GPT Weekly",
    }
    for k in bucket_keys:
        if counts[k] > 0:
            avg_parts.append(f"{label_map[k]} 均余 {sums[k] / counts[k]:.1f}%")
    summary = f"汇总: 共 {len(results)} 个账号 (成功 {ok_count}, 失败 {len(results) - ok_count})"
    if avg_parts:
        summary += " | " + " | ".join(avg_parts)
    print(summary)


def show_usage() -> None:
    print(
        "用法:\n"
        "  agyp save <角色名>        # 保存当前 Credential Manager 凭据为 DPAPI 快照 (planner / exec1 / exec2...)\n"
        "  agyp logout               # 清除当前活动凭据与角色状态 (不影响已保存快照，方便登录新号后 save)\n"
        "  agyp plan [args...]       # 切换至 planner 前台启动\n"
        "  agyp exec [args...]       # 切到下一个 exec 账号空白启动，触发限额自动切号接力\n"
        "  agyp exec1 [args...]      # 指定 exec 账号空白启动，触发限额自动切号接力\n"
        "  agyp relay                # 切到下一个 exec 账号并立即注入 plans 续跑指令\n"
        "  agyp keepalive            # 轮询刷新所有快照凭据\n"
        "  agyp usage [角色|--json]  # 统计账号池下每个账号的配额剩余用量 (别名: quota)\n"
        "  agyp status               # 查看当前角色与号池状态"
    )


def main() -> None:
    ensure_local_proxy_env()
    args = sys.argv[1:]
    mode = args[0] if args else "status"
    rest = args[1:]

    if mode == "--pty-exec":
        if not rest:
            print("用法: agyp --pty-exec <command> [args...]", file=sys.stderr)
            sys.exit(1)
        run_conpty_session(rest, skip_child_patch=True, enable_quota_watch=False)
        return

    ensure_profile_dir()

    if mode == "save":
        if not rest:
            print("用法: agyp save <planner|exec1|exec2|...>", file=sys.stderr)
            sys.exit(1)
        save_token(rest[0])
        return
    if mode == "logout":
        logout_token()
        return
    if mode == "status":
        show_status()
        return
    if mode in ("-h", "--help", "help"):
        show_usage()
        return

    fh, locked = acquire_lock_with_warning()
    try:
        if mode in ("plan", "planner"):
            run_planner(rest)
        elif mode in ("exec", "auto"):
            run_with_auto_relay(next_executor_after(read_state()), rest)
        elif mode == "relay":
            run_with_auto_relay(next_executor_after(read_state()), build_relay_args(rest))
        elif mode.startswith("exec"):
            run_with_auto_relay(mode, rest)
        elif mode == "keepalive":
            run_keepalive()
        elif mode in ("usage", "quota"):
            run_usage(rest)
        else:
            show_usage()
            sys.exit(1)
    finally:
        release_lock(fh, locked)


if __name__ == "__main__":
    main()
