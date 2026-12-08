#!/usr/bin/env python3
"""
antigravity-cli (agy) 本地二进制调试与适配脚本 (macOS ARM64 / Windows x86_64)

功能说明:
  1. 自动定位 `agy` 命令，穿透符号链接、Windows `.shim`/`.cmd`/`.ps1` 与 Homebrew Shell 包装脚本。
  2. macOS 若检测到 Universal Binary (胖二进制)，自动备份并通过 `lipo` 提取纯 arm64 架构。
  3. 解析 Mach-O `__TEXT,__text` 或 PE32+ `.text` 段与 Go `pclntab` 符号表，定位 `IneligibilityFromResult` 函数。
  4. 修改函数入口（直接返回空结果）及调用前的条件跳转指令（改为无条件跳转跳过失败分支）。
  5. 自动备份原二进制文件为 `.bak`，macOS 进行 Ad-hoc 重签名，Windows 清除 Authenticode 目录并重算 PE 校验和（支持运行中 rename-aside 替换）。
  6. 同步更新 `.last_patched_mtime` 时间戳标记。

部署与使用方法:
  1. 运行脚本应用修改:
     python "$HOME/gemini/tools/patch_agy.py"

  2. 还原原始二进制文件 (如需回退):
     python "$HOME/gemini/tools/patch_agy.py" --restore

  3. 日常使用 `agyud` 启动器 (自动检测是否需要重新 patch):
     agyud [原有 agy 参数]
"""

import argparse
import array
from contextlib import contextmanager
import glob
import os
import re
import shutil
import struct
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

SYM = b"google3/third_party/jetski/cli/backend/backend.IneligibilityFromResult"
PATCH1_ARM64 = bytes.fromhex("e0031faac0035fd6")  # mov x0, xzr; ret
STACKGUARD_ARM64 = bytes.fromhex("900b40f9")      # ldr x16, [x28, #0x10]
# Go amd64 regabi returns up to 8 registers from IneligibilityFromResult: zero rax,rbx,rcx,rdi,rsi,r8,r9,r10 + ret
PATCH1_X64 = bytes.fromhex("31c031db31c931ff31f64531c04531c94531d2c3")
MARKERS = [
    os.path.expanduser("~/.gemini/antigravity-cli/.last_patched_mtime"),
]
LOCK_PATH = os.path.expanduser("~/.gemini/antigravity-cli/.patch_agy.lock")


@contextmanager
def patch_lock():
    """Serialize concurrent patch_agy runs across terminals using flock / msvcrt."""
    lock_dir = os.path.dirname(LOCK_PATH)
    if not os.path.exists(os.path.dirname(lock_dir)):
        yield
        return
    os.makedirs(lock_dir, exist_ok=True)
    if fcntl is not None:
        with open(LOCK_PATH, "a+") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None and os.name == "nt":
        with open(LOCK_PATH, "a+b") as lf:
            lf.seek(0, os.SEEK_END)
            if lf.tell() == 0:
                lf.write(b"\x00")
                lf.flush()
            locked = False
            for _ in range(30):
                try:
                    lf.seek(0)
                    msvcrt.locking(lf.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    time.sleep(0.2)
            try:
                yield
            finally:
                if locked:
                    try:
                        lf.seek(0)
                        msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
    else:
        yield


def _unwrap_windows_wrapper(path):
    """Unwrap Scoop .shim or .cmd/.bat/.ps1 wrappers on Windows."""
    base_dir = os.path.dirname(path)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".exe":
        shim = os.path.splitext(path)[0] + ".shim"
        if os.path.exists(shim):
            try:
                with open(shim, "r", encoding="utf-8", errors="ignore") as sf:
                    m = re.search(r'^\s*path\s*=\s*"?([^"\r\n]+)"?', sf.read(), re.MULTILINE)
                if m and os.path.exists(m.group(1)):
                    return m.group(1)
            except OSError:
                pass
        return None

    if ext in (".cmd", ".bat", ".ps1"):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as wf:
                raw = wf.read(8192)
        except OSError:
            return None
        exp = (
            raw.replace("%~dp0\\", base_dir + "\\")
            .replace("%~dp0", base_dir + "\\")
            .replace("$PSScriptRoot", base_dir)
        )
        m = re.search(r'["\']([^"\'\r\n]+?\.exe)["\']|([^\s"\'\r\n]+?\.exe)', exp, re.IGNORECASE)
        if m:
            cand = os.path.expandvars(m.group(1) or m.group(2))
            if os.path.exists(cand):
                return cand
    return None


def resolve_real_binary(unwrap_only=False, target_override=None):
    """Locate agy, unwrap platform wrappers/symlinks, and thin universal binaries if needed."""
    path = target_override or shutil.which("agy") or ("/opt/homebrew/bin/agy" if sys.platform == "darwin" else None)
    if not path or not os.path.exists(path):
        raise RuntimeError(f"not found: {path or 'agy in PATH'}")

    for _ in range(5):
        path = os.path.realpath(path)
        if os.name == "nt":
            unwrapped = _unwrap_windows_wrapper(path)
            if unwrapped and unwrapped != path:
                print(f"[*] unwrapped Windows wrapper -> {unwrapped}")
                path = unwrapped
                continue
        with open(path, "rb") as f:
            header = f.read(4096)
        if header.startswith(b"#!"):
            text = header.decode("utf-8", errors="ignore")
            match = re.search(r'exec\s+(?:-[a-zA-Z]+\s+)?["\']([^"\']+)["\']', text)
            if match:
                real_bin = os.path.realpath(match.group(1))
                print(f"[*] unwrapped shell script -> {real_bin}")
                path = real_bin
                continue
            raise RuntimeError(f"found shell wrapper at {path}, but failed to parse target binary")
        break

    if unwrap_only:
        return path

    # 3. 检查是否为 Universal Binary (胖二进制)，若是则自动提取 arm64（先写入临时文件再原子替换）
    with open(path, "rb") as f:
        magic = f.read(4)

    if magic in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca") and sys.platform == "darwin":
        print("[*] universal binary detected, extracting arm64 slice via lipo...")
        uni_backup = path + ".universal.bak"
        if not os.path.exists(uni_backup):
            shutil.copy2(path, uni_backup)
            print(f"[*] universal backup: {uni_backup}")
        tmp_thin = f"{path}.lipo_tmp.{os.getpid()}"
        try:
            res = subprocess.run(
                ["lipo", "-thin", "arm64", uni_backup, "-output", tmp_thin],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise RuntimeError(f"lipo failed: {res.stderr}")
            shutil.copymode(path, tmp_thin)
            os.replace(tmp_thin, path)
        finally:
            if os.path.exists(tmp_thin):
                try:
                    os.unlink(tmp_thin)
                except OSError:
                    pass
        print("[+] extracted arm64 binary")

    return path


def restore_backup(target_override=None):
    """Restore the original binary from .universal.bak or .bak."""
    target_path = resolve_real_binary(unwrap_only=True, target_override=target_override)
    uni_backup = target_path + ".universal.bak"
    std_backup = target_path + ".bak"

    src = None
    if os.path.exists(uni_backup):
        src = uni_backup
    elif os.path.exists(std_backup):
        src = std_backup
    else:
        sys.exit(f"[ERROR] no backup file found (.bak or .universal.bak) for {target_path}")

    tmp_restore = f"{target_path}.restore_tmp.{os.getpid()}"
    try:
        shutil.copy2(src, tmp_restore)
        replace_binary(tmp_restore, target_path)
    finally:
        if os.path.exists(tmp_restore):
            try:
                os.unlink(tmp_restore)
            except OSError:
                pass
    print(f"[+] restored original binary from: {src}")


def pe_text_section(data):
    """Return (text_va, text_off, text_size, pe_meta) for a PE32+ executable."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise RuntimeError("not a PE executable")
    pe_off = struct.unpack("<I", data[0x3C:0x40])[0]
    if data[pe_off:pe_off + 4] != b"PE\x00\x00":
        raise RuntimeError("invalid PE signature")
    coff_off = pe_off + 4
    machine, nsects = struct.unpack("<HH", data[coff_off:coff_off + 4])
    opt_size = struct.unpack("<H", data[coff_off + 16:coff_off + 18])[0]
    opt_off = coff_off + 20
    opt_magic = struct.unpack("<H", data[opt_off:opt_off + 2])[0]
    if opt_magic != 0x20B:
        raise RuntimeError(f"not a PE32+ executable (magic={hex(opt_magic)})")
    image_base = struct.unpack("<Q", data[opt_off + 24:opt_off + 32])[0]
    checksum_off = opt_off + 64
    num_dirs = struct.unpack("<I", data[opt_off + 108:opt_off + 112])[0]
    cert_dir_off = opt_off + 144 if num_dirs > 4 else None
    cert_dir = struct.unpack("<II", data[cert_dir_off:cert_dir_off + 8]) if cert_dir_off else (0, 0)

    sec_off = opt_off + opt_size
    for i in range(nsects):
        sh = sec_off + i * 40
        name = data[sh:sh + 8].rstrip(b"\x00")
        vsize, rva, rsize, raw = struct.unpack("<IIII", data[sh + 8:sh + 24])
        if name == b".text":
            return image_base + rva, raw, min(rsize, vsize), {
                "machine": machine,
                "image_base": image_base,
                "checksum_off": checksum_off,
                "cert_dir_off": cert_dir_off,
                "cert_dir": cert_dir,
            }
    raise RuntimeError(".text section not found")


def compute_pe_checksum(buf, checksum_off):
    """Compute standard Windows 32-bit PE checksum over buf with checksum field zeroed."""
    saved = bytes(buf[checksum_off:checksum_off + 4])
    buf[checksum_off:checksum_off + 4] = b"\x00\x00\x00\x00"
    try:
        length = len(buf)
        even_len = length & ~1
        words = array.array("H")
        words.frombytes(memoryview(buf)[:even_len])
        if sys.byteorder == "big":
            words.byteswap()
        total = sum(words)
        if length & 1:
            total += buf[-1]
        while total >> 16:
            total = (total & 0xFFFF) + (total >> 16)
        return (total + length) & 0xFFFFFFFF
    finally:
        buf[checksum_off:checksum_off + 4] = saved


def macho_text_section(data):
    """Return (vmaddr, fileoff, size) of __TEXT,__text."""
    assert data[:4] == b"\xcf\xfa\xed\xfe", "not a 64-bit arm64 Mach-O"
    ncmds = struct.unpack("<I", data[16:20])[0]
    off = 32
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack("<II", data[off:off + 8])
        if cmd == 0x19:  # LC_SEGMENT_64
            nsects = struct.unpack("<I", data[off + 64:off + 68])[0]
            sec = off + 72
            for _ in range(nsects):
                name = data[sec:sec + 16].rstrip(b"\x00")
                seg = data[sec + 16:sec + 32].rstrip(b"\x00")
                addr, size = struct.unpack("<QQ", data[sec + 32:sec + 48])
                fileoff = struct.unpack("<I", data[sec + 48:sec + 52])[0]
                if name == b"__text" and seg == b"__TEXT":
                    return addr, fileoff, size
                sec += 80
        off += cmdsize
    raise RuntimeError("__TEXT,__text not found")


def find_func(data, text_va, text_off, min_lc=4):
    """Locate symbol via Go pclntab. Returns (file_offset, va)."""
    hdr_idx = -1
    sym_off = -1
    nfunc = 0
    text_start = 0
    pcln_off = 0
    for ver in range(0xF1, 0x100):
        magic = bytes([ver, 0xFF, 0xFF, 0xFF, 0x00, 0x00, min_lc, 0x08])
        pos = 0
        while True:
            idx = data.find(magic, pos)
            if idx == -1 or idx + 72 > len(data):
                break
            hdr = data[idx:idx + 72]
            cand_nfunc = struct.unpack("<Q", hdr[8:16])[0]
            cand_text_start = struct.unpack("<Q", hdr[24:32])[0]
            funcname_off = struct.unpack("<Q", hdr[32:40])[0]
            cand_pcln_off = struct.unpack("<Q", hdr[64:72])[0]
            if cand_nfunc > 0 and idx + funcname_off < len(data) and idx + cand_pcln_off + cand_nfunc * 8 <= len(data):
                found = data.find(SYM + b"\x00", idx + funcname_off)
                if found != -1:
                    hdr_idx = idx
                    sym_off = found - (idx + funcname_off)
                    nfunc = cand_nfunc
                    text_start = cand_text_start
                    pcln_off = cand_pcln_off
                    break
            pos = idx + 1
        if hdr_idx != -1:
            break
    if hdr_idx == -1:
        raise RuntimeError("pclntab or symbol not found")
    for i in range(nfunc):
        off = hdr_idx + pcln_off + i * 8
        entry_off, func_off = struct.unpack("<II", data[off:off + 8])
        name_off = struct.unpack(
            "<i", data[hdr_idx + pcln_off + func_off + 4:
                       hdr_idx + pcln_off + func_off + 8])[0]
        if name_off == sym_off:
            base = text_start if text_start else text_va
            va = base + entry_off
            return text_off + (va - text_va), va
    raise RuntimeError("functab entry not found")


def find_guarded_branch_x64(data, text_va, text_off, text_size, func_va):
    """Find the conditional jz/jnz right before x86_64 `call func_va`.

    Expected Go shape before `call IneligibilityFromResult`:
        test   reg, reg
        jz     ok               (0f 84 rel32  or  74 rel8)
        cmp    byte ptr [reg+8], 0
        jnz    ok               (0f 85 rel32  or  75 rel8)  [patched -> jmp ok]
        ...
        call   IneligibilityFromResult
    Returns (file_offset, branch_va, insn_len, success_va, already_patched).
    """
    end = text_size - 5
    pos = 0
    while True:
        idx = data.find(b"\xe8", text_off + pos, text_off + end)
        if idx == -1:
            break
        i = idx - text_off
        pos = i + 1
        rel = struct.unpack("<i", data[idx + 1:idx + 5])[0]
        pc = text_va + i
        if pc + 5 + rel != func_va:
            continue

        win_start = max(0, i - 64)
        conds = []
        jmps = []
        for p in range(win_start, i - 1):
            b0 = data[text_off + p]
            if b0 == 0x0F and p + 6 <= i:
                b1 = data[text_off + p + 1]
                if 0x80 <= b1 <= 0x8F:
                    disp = struct.unpack("<i", data[text_off + p + 2:text_off + p + 6])[0]
                    target = text_va + p + 6 + disp
                    if target >= text_va + i + 5:
                        conds.append((p, 6, target))
            elif 0x70 <= b0 <= 0x7F and p + 2 <= i:
                disp = struct.unpack("<b", data[text_off + p + 1:text_off + p + 2])[0]
                target = text_va + p + 2 + disp
                if target >= text_va + i + 5:
                    conds.append((p, 2, target))
            elif b0 == 0xE9 and p + 5 <= i:
                disp = struct.unpack("<i", data[text_off + p + 1:text_off + p + 5])[0]
                target = text_va + p + 5 + disp
                if target >= text_va + i + 5:
                    jmps.append((p, 5, target))
            elif b0 == 0xEB and p + 2 <= i:
                disp = struct.unpack("<b", data[text_off + p + 1:text_off + p + 2])[0]
                target = text_va + p + 2 + disp
                if target >= text_va + i + 5:
                    jmps.append((p, 2, target))

        for jp, jlen, jtarget in reversed(jmps):
            if any(t == jtarget and cp < jp for cp, _, t in conds):
                return text_off + jp, text_va + jp, jlen, jtarget, True

        if conds:
            bp, blen, target = conds[-1]
            if any(t == target for cp, _, t in conds[:-1] if bp - cp <= 24):
                return text_off + bp, text_va + bp, blen, target, False

    raise RuntimeError("guarded branch not found; do a manual analysis (see guide)")


def find_guarded_branch(data, text_va, text_off, text_size, func_va):
    """Find the conditional cbz/cbnz right before `bl func_va`.

    Expected shape (registers may vary):
        cbz   x?, ok            ; result == nil -> success
        ldrb  w?, [x?, #8]      ; eligibility flag
        cbnz  w?, ok            ; flag != 0 -> success
        bl    IneligibilityFromResult
        ... 'Account ineligible' handling ...
    Returns (file_offset, branch_va, success_va, already_patched).
    """
    for i in range(0, text_size - 4, 4):
        word = struct.unpack("<I", data[text_off + i:text_off + i + 4])[0]
        if word & 0xFC000000 != 0x94000000:  # bl
            continue
        imm = word & 0x03FFFFFF
        if imm & 0x02000000:
            imm -= 0x04000000
        pc = text_va + i
        if pc + imm * 4 != func_va:
            continue
        # scan up to 16 instructions before the bl
        conds = []
        for back in range(4, 0x44, 4):
            pos = i - back
            if pos < 0:
                break
            w = struct.unpack("<I", data[text_off + pos:text_off + pos + 4])[0]
            if w & 0x7C000000 == 0x34000000:  # cbz/cbnz, 32/64-bit
                imm19 = (w >> 5) & 0x7FFFF
                if imm19 & 0x40000:
                    imm19 -= 0x80000
                conds.append((pos, text_va + pos + imm19 * 4))
            elif w & 0xFC000000 == 0x14000000:  # b: already patched?
                imm26 = w & 0x03FFFFFF
                if imm26 & 0x02000000:
                    imm26 -= 0x04000000
                return text_off + pos, text_va + pos, text_va + pos + imm26 * 4, True
        if not conds:
            continue
        pos, target = conds[0]  # closest to the bl
        # sanity: another conditional in the window shares the success target
        if not any(t == target for _, t in conds[1:]):
            continue
        return text_off + pos, text_va + pos, target, False
    raise RuntimeError("guarded branch not found; do a manual analysis (see guide)")


def codesign_verify(path):
    """Verify macOS code signature integrity; returns True if valid or non-macOS."""
    if sys.platform != "darwin":
        return True
    res = subprocess.run(["codesign", "-v", path], capture_output=True, text=True)
    return res.returncode == 0


def adhoc_resign(path):
    """Strip quarantine xattrs and apply ad-hoc signature with verification."""
    if sys.platform != "darwin":
        return
    subprocess.run(["xattr", "-cr", path], capture_output=True)
    res = None
    for _ in range(3):
        res = subprocess.run(
            ["codesign", "-s", "-", "--force", path],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and codesign_verify(path):
            print("[+] codesign ad-hoc re-signed & verified")
            return
        time.sleep(0.3)
    err_msg = res.stderr if res else "unknown error"
    raise RuntimeError(f"codesign failed: {err_msg}")


def read_markers(markers):
    """Read first existing integer mtime marker, or None."""
    for marker in markers:
        try:
            with open(marker, "r") as mf:
                val = mf.read().strip()
                if val:
                    return val
        except OSError:
            pass
    return None


def sync_markers(markers, cur_mtime):
    """Write cur_mtime atomically into configured marker files whose grandparent exists."""
    for marker in markers:
        try:
            marker_parent = os.path.dirname(marker)
            if os.path.exists(os.path.dirname(marker_parent)):
                os.makedirs(marker_parent, exist_ok=True)
                tmp_marker = f"{marker}.tmp.{os.getpid()}"
                with open(tmp_marker, "w") as mf:
                    mf.write(cur_mtime)
                os.replace(tmp_marker, marker)
                print(f"[+] mtime marker synced: {marker}")
        except Exception as e:
            print(f"[WARN] marker {marker} sync failed: {e}")


def replace_binary(tmp_path, target_path):
    """Replace target_path with tmp_path; on Windows rename running target aside on PermissionError."""
    if os.name == "nt":
        for stale in glob.glob(target_path + ".old.*"):
            try:
                os.unlink(stale)
            except OSError:
                pass
    try:
        os.replace(tmp_path, target_path)
    except PermissionError:
        if os.name != "nt":
            raise
        old_path = f"{target_path}.old.{os.getpid()}"
        os.replace(target_path, old_path)
        print(f"[*] renamed locked running binary -> {old_path}")
        os.replace(tmp_path, target_path)


def strip_zone_identifier(path):
    """Best-effort removal of Windows NTFS Mark-of-the-Web ADS."""
    if os.name != "nt":
        return
    try:
        os.unlink(path + ":Zone.Identifier")
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(
        description="自动解析包装路径并调试/适配本地 agy 二进制文件 (macOS ARM64 / Windows x86_64)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  python patch_agy.py             # 自动查找 agy、应用修改并更新签名/校验和
  python patch_agy.py --ensure    # 带文件锁检查 mtime，未 patch 或已升级时自动重打
  python patch_agy.py --restore   # 从自动生成的 .bak / .universal.bak 备份恢复原文件
        """
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="恢复备份的原始二进制文件，撤销所有修改"
    )
    parser.add_argument(
        "--ensure",
        action="store_true",
        help="带并发锁检查目标 mtime，已处理则快速跳过，否则应用 patch 并更新标记"
    )
    parser.add_argument(
        "--soft",
        action="store_true",
        help="若上游改版导致符号/指令特征缺失，降级输出警告并正常退出而不阻断 agy 启动"
    )
    parser.add_argument(
        "--target",
        help="显式指定待检查或修改的 agy 可执行文件/包装路径（默认自动查找 PATH 中的 agy）"
    )
    parser.add_argument(
        "--marker",
        help="自定义 mtime 标记文件路径（主要用于测试，默认使用全局 MARKERS）"
    )
    args = parser.parse_args()
    markers = [args.marker] if args.marker else MARKERS

    with patch_lock():
        if args.restore:
            restore_backup(target_override=args.target)
            return

        if args.ensure:
            probe_path = resolve_real_binary(unwrap_only=True, target_override=args.target)
            cur_mtime = str(int(os.path.getmtime(probe_path)))
            saved_mtime = read_markers(markers)
            if saved_mtime == cur_mtime and codesign_verify(probe_path):
                print(f"[=] up-to-date (mtime={cur_mtime}), skipping patch")
                return

        try:
            target_path = resolve_real_binary(target_override=args.target)
            print(f"[*] target: {target_path}")
            with open(target_path, "rb") as tf:
                data = tf.read()

            writes = []
            pe_meta = None
            p1_applied = False
            p2_applied = False

            if data[:4] == b"\xcf\xfa\xed\xfe":
                text_va, text_off, text_size = macho_text_section(data)
                print(f"[*] Mach-O __text: va={hex(text_va)} fileoff={hex(text_off)} size={hex(text_size)}")

                foff, fva = find_func(data, text_va, text_off, min_lc=4)
                print(f"[*] IneligibilityFromResult: fileoff={hex(foff)} va={hex(fva)}")

                # Patch 1: prefer overwriting the stack-guard ldr (function prologue),
                # otherwise the entry itself. Scan forward a little for the guard.
                p1 = None
                for delta in range(0, 0x100, 4):
                    if data[foff + delta:foff + delta + 4] == STACKGUARD_ARM64:
                        p1 = foff + delta
                        break
                if p1 is None:
                    p1 = foff
                if data[p1:p1 + 8] == PATCH1_ARM64:
                    print("[=] patch 1 already applied")
                    p1_applied = True
                else:
                    writes.append((p1, PATCH1_ARM64))
                    print(f"[*] patch 1 queued at {hex(p1)}")

                boff, bva, target, already = find_guarded_branch(data, text_va, text_off, text_size, fva)
                print(f"[*] patch 2 site: fileoff={hex(boff)} va={hex(bva)} success={hex(target)}")
                if already:
                    print("[=] patch 2 already applied")
                    p2_applied = True
                else:
                    disp = (target - bva) // 4
                    if not (-0x2000000 <= disp < 0x2000000) or (target - bva) % 4:
                        raise RuntimeError("branch target out of range")
                    b_ins = struct.pack("<I", 0x14000000 | (disp & 0x03FFFFFF))
                    writes.append((boff, b_ins))
                    print("[*] patch 2 queued: cbz/cbnz -> b (unconditional)")
            elif data[:2] == b"MZ":
                text_va, text_off, text_size, pe_meta = pe_text_section(data)
                if pe_meta["machine"] != 0x8664:
                    raise RuntimeError(f"unsupported PE machine: {hex(pe_meta['machine'])}")
                print(f"[*] PE32+ .text: va={hex(text_va)} fileoff={hex(text_off)} size={hex(text_size)}")

                foff, fva = find_func(data, text_va, text_off, min_lc=1)
                print(f"[*] IneligibilityFromResult: fileoff={hex(foff)} va={hex(fva)}")

                if data[foff:foff + len(PATCH1_X64)] == PATCH1_X64:
                    print("[=] patch 1 already applied")
                    p1_applied = True
                else:
                    writes.append((foff, PATCH1_X64))
                    print(f"[*] patch 1 queued at {hex(foff)}")

                boff, bva, blen, target, already = find_guarded_branch_x64(
                    data, text_va, text_off, text_size, fva
                )
                print(f"[*] patch 2 site: fileoff={hex(boff)} va={hex(bva)} len={blen} success={hex(target)}")
                if already:
                    print("[=] patch 2 already applied")
                    p2_applied = True
                else:
                    if blen == 6:
                        disp = target - (bva + 5)
                        writes.append((boff, b"\xe9" + struct.pack("<i", disp) + b"\x90"))
                    elif blen == 2:
                        disp = target - (bva + 2)
                        writes.append((boff, b"\xeb" + struct.pack("<b", disp)))
                    else:
                        raise RuntimeError(f"unexpected branch instruction length: {blen}")
                    print("[*] patch 2 queued: jcc -> jmp (unconditional)")

                if pe_meta["cert_dir_off"] and pe_meta["cert_dir"] != (0, 0):
                    writes.append((pe_meta["cert_dir_off"], b"\x00" * 8))
                    print("[*] queued PE Authenticode directory clear")
            else:
                raise RuntimeError(f"unsupported binary format (magic={data[:4].hex()})")
        except Exception as exc:
            if args.soft:
                print(f"[WARN] patch skipped ({exc}); continuing without aborting startup", file=sys.stderr)
                return
            sys.exit(f"[ERROR] {exc}")

        if writes:
            backup = target_path + ".bak"
            if not os.path.exists(backup) or (
                not p1_applied and not p2_applied and os.path.getsize(backup) != len(data)
            ):
                shutil.copy2(target_path, backup)
                print(f"[*] backup: {backup}")
            # 原子暂存并先完成重签名/PE校验和重算，再通过 replace_binary 切换
            tmp_path = f"{target_path}.patch_tmp.{os.getpid()}"
            try:
                if pe_meta is not None:
                    buf = bytearray(data)
                    for off, blob in writes:
                        buf[off:off + len(blob)] = blob
                    csum_off = pe_meta["checksum_off"]
                    new_csum = compute_pe_checksum(buf, csum_off)
                    buf[csum_off:csum_off + 4] = struct.pack("<I", new_csum)
                    with open(tmp_path, "wb") as f:
                        f.write(buf)
                    shutil.copymode(target_path, tmp_path)
                    strip_zone_identifier(tmp_path)
                    print(f"[+] updated PE checksum: {hex(new_csum)}")
                else:
                    shutil.copy2(target_path, tmp_path)
                    with open(tmp_path, "r+b") as f:
                        for off, blob in writes:
                            f.seek(off)
                            f.write(blob)
                    with open(tmp_path, "rb") as f:
                        for off, blob in writes:
                            f.seek(off)
                            assert f.read(len(blob)) == blob
                    shutil.copymode(target_path, tmp_path)
                    adhoc_resign(tmp_path)
                replace_binary(tmp_path, target_path)
                strip_zone_identifier(target_path)
                print("[+] all patches applied atomically")
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
        elif sys.platform == "darwin" and not codesign_verify(target_path):
            tmp_path = f"{target_path}.patch_tmp.{os.getpid()}"
            try:
                shutil.copy2(target_path, tmp_path)
                shutil.copymode(target_path, tmp_path)
                adhoc_resign(tmp_path)
                replace_binary(tmp_path, target_path)
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        cur_mtime = str(int(os.path.getmtime(target_path)))
        sync_markers(markers, cur_mtime)

        print("\n[SUCCESS] agy patched and ready!")


if __name__ == "__main__":
    main()
