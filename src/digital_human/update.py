"""自动更新：查 github Releases 的最新版本，下载整包，交给独立脚本替换并重启。

为什么不用"覆盖正在运行的 exe"：Windows 会锁住正在跑的程序和它加载的 dll。
所以更新分三步走——后台线程下载、校验（大小 + sha256）、解压到临时目录；
再由一个隐藏的 powershell 脚本等本进程退出后，把新文件覆盖进安装目录
（不做镜像删除，`/XD data` 保住老师的 Key、设置、课件缓存和自己放的文件），
最后重新拉起 exe。覆盖前先备份将被替换的旧文件；失败就还原并重启旧版本。
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .version import __version__

# 发布仓库：更新清单和安装包都放在它的 Releases 里（v<版本号> 标签）。
UPDATE_REPO = "jloft198479-cyber/anan-assistant"
LATEST_URL = f"https://github.com/{UPDATE_REPO}/releases/latest/download/latest.json"
PLATFORM = "windows-x64"
EXE_NAME = "anan助教.exe"
TMP_PREFIX = "anan-update-"
TIMEOUT_S = 15.0
CONNECT_TIMEOUT_S = 5.0
MAX_UNPACKED_BYTES = 2 * 1024**3   # 解压后超过 2GB 的包直接拒绝（防坏包/炸弹）
PROXY_PORTS = (7890, 10809)        # Clash / v2rayN 的本机默认端口


class UpdateError(RuntimeError):
    """更新失败时给老师看的中文原因。"""


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    notes: str
    url: str
    sha256: str
    size: int = 0


def version_key(text: str) -> tuple[int, ...]:
    """把 "v0.2.0" / "0.10.1" 这类版本号变成可比较的数字元组。"""
    raw = str(text or "").strip().lstrip("vV")
    head = raw.split("-", 1)[0]
    nums: list[int] = []
    for part in head.split("."):
        match = re.match(r"^\d+", part)
        if match is None:
            break
        nums.append(int(match.group(0)))
    if not nums:
        raise UpdateError(f"版本号看不懂：{text}")
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def is_newer(latest: str, current: str) -> bool:
    """latest 是否比 current 新。"""
    return version_key(latest) > version_key(current)


def parse_manifest(payload: object) -> UpdateInfo:
    """校验 latest.json 的形状：版本号、当前平台安装包、HTTPS github 地址、sha256。"""
    if not isinstance(payload, dict):
        raise UpdateError("更新清单格式不对")
    version = str(payload.get("version") or "").strip()
    if not version:
        raise UpdateError("更新清单里没有版本号")
    version_key(version)  # 版本号写歪了当场报错，别拿去比大小
    platforms = payload.get("platforms")
    entry = platforms.get(PLATFORM) if isinstance(platforms, dict) else None
    if not isinstance(entry, dict):
        raise UpdateError("更新清单里没有当前系统的安装包")
    url = str(entry.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or parsed.netloc.lower() != "github.com":
        raise UpdateError("更新包地址不是 github 的 HTTPS 地址")
    sha256 = str(entry.get("sha256") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
        raise UpdateError("更新清单里缺少有效的校验码")
    try:
        size = int(entry.get("size") or 0)
    except (TypeError, ValueError) as exc:
        raise UpdateError("更新清单里的安装包大小不是数字") from exc
    return UpdateInfo(
        version=version,
        notes=str(payload.get("notes") or ""),
        url=url,
        sha256=sha256,
        size=max(0, size),
    )


def _env_proxy() -> str | None:
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(name, "").strip()
        if value and not value.lower().startswith("socks"):
            return value
    return None


def _windows_system_proxy() -> str | None:
    """读 Windows 系统代理（Clash「系统代理」等会写在这里）。"""
    try:
        import winreg

        path = "software\\microsoft\\windows\\current" + "version\\internet settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            enabled = winreg.QueryValueEx(key, "proxyenable")[0]
            if not enabled:
                return None
            server = str(winreg.QueryValueEx(key, "proxyserver")[0] or "")
    except (OSError, ImportError, IndexError):
        return None
    server = server.strip()
    if not server:
        return None
    if "=" in server:
        parts = dict(item.split("=", 1) for item in server.split(";") if "=" in item)
        server = (parts.get("https") or parts.get("http") or "").strip()
    return f"http://{server}" if server else None


def _local_proxy() -> str | None:
    """本机常见代理端口：连得上就用，连不上最多花 100ms。"""
    for port in PROXY_PORTS:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.05):
                return f"http://127.0.0.1:{port}"
        except OSError:
            continue
    return None


def detect_proxy() -> str | None:
    """代理探测顺序：环境变量 → Windows 系统代理 → 本机常见端口。"""
    for finder in (_env_proxy, _windows_system_proxy, _local_proxy):
        proxy = finder()
        if proxy:
            return proxy
    return None


def make_client(timeout: float = TIMEOUT_S) -> httpx.Client:
    """建一个会跟随系统代理的客户端；探测不到代理就直连。"""
    kwargs: dict[str, object] = {
        "follow_redirects": True,
        "timeout": httpx.Timeout(timeout, connect=CONNECT_TIMEOUT_S),
    }
    proxy = detect_proxy()
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.Client(**kwargs)  # type: ignore[arg-type]


def fetch_latest(*, client: httpx.Client | None = None, url: str = LATEST_URL) -> UpdateInfo:
    own = client is None
    http = client or make_client()
    try:
        response = http.get(url)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPError as exc:
        raise UpdateError("连不上更新服务器，检查网络后再试。") from exc
    except ValueError as exc:
        raise UpdateError("更新清单不是有效的 JSON") from exc
    finally:
        if own:
            http.close()
    return parse_manifest(payload)


def check_update(
    current: str | None = None,
    *,
    client: httpx.Client | None = None,
    url: str = LATEST_URL,
) -> UpdateInfo | None:
    """有比当前版本新的就返回 UpdateInfo；已是最新返回 None。"""
    info = fetch_latest(client=client, url=url)
    return info if is_newer(info.version, current or __version__) else None


def download_update(
    info: UpdateInfo,
    dest: Path,
    *,
    client: httpx.Client | None = None,
    progress=None,
) -> Path:
    """流式下载安装包，边下边算 sha256；大小或校验不过就删掉临时文件报错。"""
    own = client is None
    http = client or make_client(timeout=60.0)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    done = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with http.stream("GET", info.url) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or info.size or 0)
            with open(part, "wb") as handle:
                for chunk in response.iter_bytes(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
        if done == 0:
            raise UpdateError("更新包是空的")
        if info.size and done != info.size:
            raise UpdateError("更新包大小不对，已取消")
        if digest.hexdigest() != info.sha256:
            raise UpdateError("更新包校验没通过，已取消")
        os.replace(part, dest)
        return dest
    except httpx.HTTPError as exc:
        raise UpdateError("下载更新失败，检查网络后再试。") from exc
    finally:
        if part.exists():
            part.unlink(missing_ok=True)
        if own:
            http.close()


def extract_update(zip_path: Path, dest: Path) -> Path:
    """把更新包解压到 dest，拒绝任何越出目标目录的路径；必须有主程序 exe。"""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    total = 0
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for item in archive.infolist():
                if item.is_dir():
                    continue
                total += item.file_size
                if total > MAX_UNPACKED_BYTES:
                    raise UpdateError("更新包解压后太大，已取消")
                parts = item.filename.replace("\\", "/").split("/")
                if parts and parts[0].lower() == "data":
                    continue  # 用户数据目录绝不从更新包覆盖
                member = (dest / item.filename).resolve()
                try:
                    member.relative_to(root)
                except ValueError:
                    raise UpdateError("更新包里有非法路径，已取消") from None
                member.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as src, open(member, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile as exc:
        raise UpdateError("更新包坏了，解压失败") from exc
    if not (dest / EXE_NAME).is_file():
        raise UpdateError("更新包里没有主程序文件")
    return dest


def _ps_quoted(text: str) -> str:
    """把中文提示编码成 base64，脚本本身仍保持纯 ASCII，避免 5.1 读坏中文。"""
    encoded = base64.b64encode(text.encode("utf-16-le")).decode("ascii")
    return f"[text.encoding]::unicode.getstring([convert]::frombase64string('{encoded}'))"


def updater_script() -> str:
    """等父进程退出后安全覆盖、失败还原并重启的系统脚本（只含 ASCII）。

    不用 ``/MIR``：那会删掉安装目录里多出来的东西，包括老师自己放的课件。
    这里只处理更新包里有的文件，且先备份旧文件；安装失败时按备份还原，
    并删掉本次新增的文件。失败弹窗由独立脚本直接给出，不依赖旧版读状态。
    """
    restored_text = _ps_quoted(
        "更新没装成，已恢复原来的版本，现在重新打开。"
        "你的课件、设置和 Key 都没有被更新包替换。"
    )
    failed_text = _ps_quoted(
        "更新没装成，旧版本也没能完整恢复。"
        "请重新下载最新安装包；你的资料、设置和 Key 没有被更新包覆盖。"
    )
    title_text = _ps_quoted("anan助教 · 更新")
    return (
        "param(\n"
        "    [parameter(mandatory=$true)][int]$parentpid,\n"
        "    [parameter(mandatory=$true)][string]$source,\n"
        "    [parameter(mandatory=$true)][string]$target,\n"
        "    [parameter(mandatory=$true)][string]$exe,\n"
        "    [parameter(mandatory=$true)][string]$log,\n"
        "    [parameter(mandatory=$true)][string]$status,\n"
        "    [string]$failpoint = ''\n"
        ")\n"
        "$erroractionpreference = 'stop'\n"
        "$source = (get-item -literalpath $source).fullname\n"
        "$target = (get-item -literalpath $target).fullname\n"
        "$exe = join-path $target (split-path -leaf $exe)\n"
        "$log = [system.io.path]::getfullpath($log)\n"
        "$status = [system.io.path]::getfullpath($status)\n"
        "$backup = join-path (split-path -parent $log) 'old-files'\n"
        "$robo = join-path $env:systemroot 'system32\\robocopy.exe'\n"
        "$datadir = join-path $target 'data'\n"
        "$copystarted = $false\n"
        "function write-status([string]$text) {\n"
        "    try { set-content -literalpath $status -value $text -encoding utf8 } catch {}\n"
        "}\n"
        "function start-app() {\n"
        "    if ($env:ANAN_UPDATE_TEST) { return $true }\n"
        "    try {\n"
        "        $process = start-process -filepath $exe -argumentlist '--pet' -workingdirectory $target -passthru\n"
        "        start-sleep -seconds 3\n"
        "        if ($process.hasexited) { throw 'app exited immediately' }\n"
        "        return $true\n"
        "    } catch { return $false }\n"
        "}\n"
        "try {\n"
        "    $deadline = (get-date).addseconds(60)\n"
        "    while ((get-process -id $parentpid -erroraction silentlycontinue) -and ((get-date) -lt $deadline)) {\n"
        "        start-sleep -milliseconds 200\n"
        "    }\n"
        "    if (get-process -id $parentpid -erroraction silentlycontinue) {\n"
        "        write-status 'WAIT|parent process is still running'\n"
        "        exit 0\n"
        "    }\n"
        "    start-sleep -milliseconds 300\n"
        "    $sourcePrefix = $source.trimend('\\') + '\\'\n"
        "    $files = get-childitem -literalpath $source -recurse -file\n"
        "    foreach ($file in $files) {\n"
        "        $rel = $file.fullname.substring($sourcePrefix.length)\n"
        "        $dest = join-path $target $rel\n"
        "        if (test-path -literalpath $dest -pathtype leaf) {\n"
        "            $old = join-path $backup $rel\n"
        "            new-item -itemtype directory -force -path (split-path -parent $old) | out-null\n"
        "            copy-item -literalpath $dest -destination $old -force\n"
        "        }\n"
        "    }\n"
        "    $copystarted = $true\n"
        "    if ($failpoint -eq 'copy') { throw 'injected copy failure for test' }\n"
        "    foreach ($file in $files) {\n"
        "        $rel = $file.fullname.substring($sourcePrefix.length)\n"
        "        $dest = join-path $target $rel\n"
        "        $destDir = split-path -parent $dest\n"
        "        if (-not (test-path -literalpath $destDir -pathtype container)) {\n"
        "            new-item -itemtype directory -force -path $destDir | out-null\n"
        "        }\n"
        "        copy-item -literalpath $file.fullname -destination $dest -force\n"
        "        $copied = get-item -literalpath $dest\n"
        "        if ($copied.length -ne $file.length) { throw \"copy verification failed: $rel\" }\n"
        "    }\n"
        "    if ($failpoint -eq 'aftercopy') {\n"
        "        copy-item -literalpath $exe -destination (join-path (split-path -parent $log) 'overwritten-exe.bin') -force\n"
        "        throw 'injected post-copy failure for test'\n"
        "    }\n"
        "    if ($failpoint -eq 'missing') { remove-item -literalpath $exe -force -erroraction silentlycontinue }\n"
        "    if (-not (test-path -literalpath $exe -pathtype leaf)) { throw 'main program missing after update' }\n"
        "    write-status 'OK|'\n"
        "    if (-not (start-app)) { throw 'new version did not stay running' }\n"
        "    remove-item -literalpath $source -recurse -force -erroraction silentlycontinue\n"
        "    remove-item -literalpath $backup -recurse -force -erroraction silentlycontinue\n"
        "} catch {\n"
        "    $message = $_.exception.message\n"
        "    set-content -literalpath $log -value $message -encoding utf8 -erroraction silentlycontinue\n"
        "    $restoreerror = ''\n"
        "    try {\n"
        "        if (test-path -literalpath $backup -pathtype container) {\n"
        "            $oldfiles = get-childitem -literalpath $backup -recurse -file\n"
        "            $backupPrefix = $backup.trimend('\\') + '\\'\n"
        "            foreach ($old in $oldfiles) {\n"
        "                $rel = $old.fullname.substring($backupPrefix.length)\n"
        "                $dest = join-path $target $rel\n"
        "                copy-item -literalpath $old.fullname -destination $dest -force\n"
        "                if (-not (test-path -literalpath $dest -pathtype leaf)) { throw \"restore copy failed: $rel\" }\n"
        "            }\n"
        "        }\n"
        "        if ($copystarted) {\n"
        "            $newfiles = get-childitem -literalpath $source -recurse -file\n"
        "            foreach ($file in $newfiles) {\n"
        "                $rel = $file.fullname.substring($sourcePrefix.length)\n"
        "                $old = join-path $backup $rel\n"
        "                $dest = join-path $target $rel\n"
        "                if (test-path -literalpath $old -pathtype leaf) {\n"
        "                    copy-item -literalpath $old -destination $dest -force\n"
        "                    if (-not (test-path -literalpath $dest -pathtype leaf)) { throw \"restore verification failed: $rel\" }\n"
        "                } else {\n"
        "                    remove-item -literalpath $dest -force -erroraction silentlycontinue\n"
        "                    if (test-path -literalpath $dest -pathtype leaf) { throw \"new file removal failed: $rel\" }\n"
        "                }\n"
        "            }\n"
        "        }\n"
        "    } catch {\n"
        "        $restoreerror = $_.exception.message\n"
        "    }\n"
        "    if (-not (start-app)) { $restoreerror = 'restart failed after rollback' }\n"
        "    if ($restoreerror) {\n"
        "        write-status (\"FAILED|\" + $message + \"|\" + $restoreerror)\n"
        "    } else {\n"
        "        write-status (\"RESTORED|\" + $message)\n"
        "    }\n"
        "    if (-not $env:ANAN_UPDATE_TEST) {\n"
        "        try {\n"
        "            add-type -assemblyname system.windows.forms\n"
        "            if ($restoreerror) {\n"
        f"                [system.windows.forms.messagebox]::show({failed_text}, {title_text}) | out-null\n"
        "            } else {\n"
        f"                [system.windows.forms.messagebox]::show({restored_text}, {title_text}) | out-null\n"
        "            }\n"
        "        } catch {}\n"
        "    }\n"
        "}\n"
    )


def status_file() -> Path:
    """更新脚本留给下一次启动的结果；放在真实 data 目录里，换机也不丢。"""
    from .config import data_dir

    return data_dir() / "update-status.txt"


def take_update_notice() -> str | None:
    """读取并消费上次更新结果。成功不打扰；失败必须明确告诉老师。"""
    from .config import log

    path = status_file()
    try:
        raw = path.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return None
    except OSError:
        return None
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    if not raw or raw.startswith("OK|"):
        return None
    log(f"上次更新未完成：{raw}")
    if raw.startswith("WAIT|"):
        # 旧窗口 60 秒还没退出：什么都没动、也没另起新实例，别让老师看到"没恢复"的吓人话
        return "旧窗口还没关，这次更新先没动；退出旧窗口后重新点「检查更新」就行。"
    if raw.startswith("RESTORED|"):
        return "更新没装成，已恢复原来的版本，可以照常使用；稍后再试更新。"
    return "更新没装成，旧版本也没能完整恢复。请重新下载安装包；你的资料和 Key 没有被更新包覆盖。"


def cleanup_old_workdirs(max_age_s: float = 24 * 3600, now: float | None = None) -> None:
    """顺手清掉一天前留下的临时更新目录（正在用的这次不碰）。"""
    base = Path(tempfile.gettempdir())
    moment = time.time() if now is None else now
    for item in base.glob(f"{TMP_PREFIX}*"):
        try:
            if item.is_dir() and moment - item.stat().st_mtime > max_age_s:
                shutil.rmtree(item, ignore_errors=True)
        except OSError:
            continue


def new_workdir(version: str) -> Path:
    cleanup_old_workdirs()
    safe = re.sub(r"[^0-9A-Za-z._-]", "_", version) or "new"
    workdir = Path(tempfile.gettempdir()) / f"{TMP_PREFIX}{safe}-{int(time.time() * 1000)}"
    workdir.mkdir(parents=True, exist_ok=False)
    return workdir


def launch_updater(
    extracted: Path,
    *,
    parent_pid: int,
    exe_path: Path,
    work_dir: Path,
) -> subprocess.Popen:
    """把替换脚本扔给隐藏的 powershell 先等着，本进程随即退出。"""
    script = work_dir / "install_update.ps1"
    script.write_text(updater_script(), encoding="utf-8")
    log = work_dir / "updater.log"
    powershell = (
        Path(os.environ.get("systemroot", "c:\\windows"))
        / "system32" / "windowspowershell" / "v1.0" / "powershell.exe"
    )
    cmd = [
        str(powershell), "-noprofile", "-executionpolicy", "bypass", "-windowstyle", "hidden",
        "-file", str(script),
        "-parentpid", str(parent_pid),
        "-source", str(extracted),
        "-target", str(exe_path.parent),
        "-exe", str(exe_path),
        "-log", str(log),
        "-status", str(status_file()),
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(  # 参数由程序自己拼，不经过 shell
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
