#!/usr/bin/env python3
"""
antigravity-cli (agy) 本地二进制调试与适配脚本 (macOS ARM64)

功能说明:
  1. 自动定位 `agy` 命令，穿透符号链接与 Homebrew Cask 生成的 Shell 包装脚本。
  2. 若检测到目标为 Universal Binary (胖二进制)，自动备份并通过 `lipo` 提取纯 arm64 架构。
  3. 解析 Mach-O `__TEXT,__text` 段与 Go `pclntab` 符号表，定位 `IneligibilityFromResult` 函数。
  4. 修改函数入口（直接返回空结果）及调用前的条件跳转指令（`cbz/cbnz` 改为无条件跳转 `b`）。
  5. 自动备份原二进制文件为 `.bak`，并使用 `codesign` 进行本地 Ad-hoc 重签名。
  6. 同步更新 `.last_patched_mtime` 时间戳标记。

部署与使用方法:
  1. 运行脚本应用修改:
     python3 "$HOME/gemini/tools/patch_agy.py"

  2. 还原原始二进制文件 (如需回退):
     python3 "$HOME/gemini/tools/patch_agy.py" --restore

  3. 日常使用 `agyud` 启动器 (自动检测是否需要重新 patch):
     agyud [原有 agy 参数]
"""

import argparse
from contextlib import contextmanager
import os
import re
import shutil
import struct
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:  # Windows 等非 POSIX 环境不支持 fcntl
    fcntl = None

SYM = b"google3/third_party/jetski/cli/backend/backend.IneligibilityFromResult"
PATCH1 = bytes.fromhex("e0031faac0035fd6")  # mov x0, xzr; ret
STACKGUARD = bytes.fromhex("900b40f9")      # ldr x16, [x28, #0x10]
MARKERS = [
    os.path.expanduser("~/.gemini/antigravity-cli/.last_patched_mtime"),
]
LOCK_PATH = os.path.expanduser("~/.gemini/antigravity-cli/.patch_agy.lock")


@contextmanager
def patch_lock():
    """Serialize concurrent patch_agy runs across terminals using flock when available."""
    if fcntl is None:
        yield
        return
    lock_dir = os.path.dirname(LOCK_PATH)
    if not os.path.exists(os.path.dirname(lock_dir)):
        yield
        return
    os.makedirs(lock_dir, exist_ok=True)
    with open(LOCK_PATH, "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def resolve_real_binary(unwrap_only=False, target_override=None):
    """Locate agy, unwrap Homebrew shell scripts, and thin universal binaries if needed."""
    path = target_override or shutil.which("agy") or "/opt/homebrew/bin/agy"
    if not os.path.exists(path):
        raise RuntimeError(f"not found: {path}")

    # 1. 解析符号链接（例如 /opt/homebrew/bin/agy -> Caskroom/.../.homebrew-command-wrappers/agy）
    path = os.path.realpath(path)

    # 2. 穿透 Homebrew Cask 生成的 Shell Wrapper 脚本
    with open(path, "rb") as f:
        header = f.read(4096)

    if header.startswith(b"#!"):
        text = header.decode("utf-8", errors="ignore")
        match = re.search(r'exec\s+(?:-[a-zA-Z]+\s+)?["\']([^"\']+)["\']', text)
        if match:
            real_bin = os.path.realpath(match.group(1))
            print(f"[*] unwrapped shell script -> {real_bin}")
            path = real_bin
        else:
            raise RuntimeError(f"found shell wrapper at {path}, but failed to parse target binary")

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
        os.replace(tmp_restore, target_path)
    finally:
        if os.path.exists(tmp_restore):
            try:
                os.unlink(tmp_restore)
            except OSError:
                pass
    print(f"[+] restored original binary from: {src}")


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


def find_func(data, text_va, text_off):
    """Locate symbol via Go pclntab. Returns (file_offset, va)."""
    hdr_idx = -1
    for ver in range(0xF1, 0x100):
        magic = bytes([ver, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x04, 0x08])
        hdr_idx = data.find(magic)
        if hdr_idx != -1:
            break
    if hdr_idx == -1:
        raise RuntimeError("pclntab not found")
    hdr = data[hdr_idx:hdr_idx + 72]
    nfunc = struct.unpack("<Q", hdr[8:16])[0]
    text_start = struct.unpack("<Q", hdr[24:32])[0]
    funcname_off = struct.unpack("<Q", hdr[32:40])[0]
    pcln_off = struct.unpack("<Q", hdr[64:72])[0]
    sym_off = data.find(SYM + b"\x00", hdr_idx + funcname_off) - (hdr_idx + funcname_off)
    if sym_off < 0:
        raise RuntimeError("symbol not found")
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


def main():
    parser = argparse.ArgumentParser(
        description="自动解析 Homebrew 包装路径并调试/适配本地 agy 二进制文件 (macOS ARM64)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  python3 patch_agy.py             # 自动查找 agy、应用修改并重新进行 codesign 签名
  python3 patch_agy.py --ensure    # 带文件锁检查 mtime，未 patch 或已升级时自动重签
  python3 patch_agy.py --restore   # 从自动生成的 .bak / .universal.bak 备份恢复原文件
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

            text_va, text_off, text_size = macho_text_section(data)
            print(f"[*] __text: va={hex(text_va)} fileoff={hex(text_off)} size={hex(text_size)}")

            foff, fva = find_func(data, text_va, text_off)
            print(f"[*] IneligibilityFromResult: fileoff={hex(foff)} va={hex(fva)}")

            writes = []
            # Patch 1: prefer overwriting the stack-guard ldr (function prologue),
            # otherwise the entry itself. Scan forward a little for the guard.
            p1 = None
            for delta in range(0, 0x100, 4):
                if data[foff + delta:foff + delta + 4] == STACKGUARD:
                    p1 = foff + delta
                    break
            if p1 is None:
                p1 = foff
            if data[p1:p1 + 8] == PATCH1:
                print("[=] patch 1 already applied")
            else:
                writes.append((p1, PATCH1))
                print(f"[*] patch 1 queued at {hex(p1)}")

            boff, bva, target, already = find_guarded_branch(data, text_va, text_off, text_size, fva)
            print(f"[*] patch 2 site: fileoff={hex(boff)} va={hex(bva)} success={hex(target)}")
            if already:
                print("[=] patch 2 already applied")
            else:
                disp = (target - bva) // 4
                if not (-0x2000000 <= disp < 0x2000000) or (target - bva) % 4:
                    raise RuntimeError("branch target out of range")
                b_ins = struct.pack("<I", 0x14000000 | (disp & 0x03FFFFFF))
                writes.append((boff, b_ins))
                print("[*] patch 2 queued: cbz/cbnz -> b (unconditional)")
        except Exception as exc:
            if args.soft:
                print(f"[WARN] patch skipped ({exc}); continuing without aborting startup", file=sys.stderr)
                return
            sys.exit(f"[ERROR] {exc}")

        if writes:
            backup = target_path + ".bak"
            if not os.path.exists(backup):
                shutil.copy2(target_path, backup)
                print(f"[*] backup: {backup}")
            # 原子暂存并先完成重签名，再通过 os.replace 切换新 inode，避免 macOS 内核 vnode 签名缓存杀进程
            tmp_path = f"{target_path}.patch_tmp.{os.getpid()}"
            try:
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
                os.replace(tmp_path, target_path)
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
                os.replace(tmp_path, target_path)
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
