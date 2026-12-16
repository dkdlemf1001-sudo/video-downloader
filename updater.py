"""앱 자동 업데이트 (yt-dlp 업데이트와 별개).

흐름: 매니페스트(JSON) 확인 -> 새 버전이면 사용자 승인 -> 내려받아
sha256 검증 -> 재시작 시 교체(실행 중 exe는 헬퍼 bat가 종료를 기다렸다 교체)
-> 실패 시 .bak 롤백.

보안 한계: 코드 서명 검증이 없다. https + 매니페스트의 sha256은 전송 중
손상/변조를 막지만, 매니페스트 서버 자체가 침해되면 해시도 함께 바뀔 수
있다. 그래서 매니페스트 주소 기본값은 비워 두고, 사용자가 직접 넣은
주소만 사용한다. 원격 매니페스트와 다운로드 URL은 https만 허용한다.
로컬 파일 매니페스트는 사용자가 경로를 명시한 경우에만 허용한다(테스트/수동 배포용).
"""
import hashlib, json, os, re, shutil, subprocess, sys, urllib.request
from pathlib import Path
from urllib.parse import urlparse

import core

MAX_MANIFEST_BYTES = 256 * 1024
MAX_UPDATE_BYTES = 500 * 1024 * 1024
UPDATE_DIR = core.APP_DIR / "updates"
PENDING_FILE = UPDATE_DIR / "pending.json"


class UpdateError(Exception):
    """사용자에게 그대로 보여줄 수 있는 한국어 오류."""


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme != "https":
            raise UpdateError("업데이트 주소가 https가 아닌 곳으로 이동해 중단했습니다.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _is_local_source(source: str) -> bool:
    return not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", source or "") or (source or "").startswith("file://")


def parse_manifest(data) -> dict:
    """매니페스트 검증. 형식이 틀리면 UpdateError."""
    if not isinstance(data, dict):
        raise UpdateError("업데이트 정보 형식이 올바르지 않습니다.")
    version = str(data.get("version") or "").strip()
    url = str(data.get("url") or "").strip()
    sha = str(data.get("sha256") or "").strip().lower()
    notes = str(data.get("notes") or "").strip()[:2000]
    if not re.fullmatch(r"\d+(\.\d+)+([.\-_][0-9A-Za-z]+)*", version):
        raise UpdateError("업데이트 정보의 버전 형식이 올바르지 않습니다.")
    if not url or len(url) > 2048 or any(c.isspace() for c in url):
        raise UpdateError("업데이트 정보의 다운로드 주소가 올바르지 않습니다.")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise UpdateError("업데이트 정보에 올바른 sha256 해시가 없습니다. 안전을 위해 중단합니다.")
    size = data.get("size")
    if size is not None and (type(size) is not int or not (0 < size <= MAX_UPDATE_BYTES)):
        raise UpdateError("업데이트 정보의 파일 크기가 올바르지 않습니다.")
    out = {"version": version, "url": url, "sha256": sha, "notes": notes, "size": size}
    inst = data.get("installer")
    if isinstance(inst, dict):  # v2.5: 설치형 앱용 설치 프로그램 (없거나 이상하면 무시하고 단일 exe로)
        try:
            iu = str(inst.get("url") or "").strip()
            ih = str(inst.get("sha256") or "").strip().lower()
            isz = inst.get("size")
            if (iu and len(iu) <= 2048 and not any(c.isspace() for c in iu) and re.fullmatch(r"[0-9a-f]{64}", ih)
                    and (isz is None or (type(isz) is int and 0 < isz <= MAX_UPDATE_BYTES))):
                out["installer"] = {"version": version, "url": iu, "sha256": ih, "size": isz, "notes": notes}
        except Exception:
            pass
    return out


def is_installed() -> bool:
    """설치 프로그램으로 설치한 exe인지 (설치 폴더에 install.ini가 있다). 휴대용 exe·스크립트면 False."""
    if not getattr(sys, "frozen", False):
        return False
    return (Path(sys.executable).parent / "install.ini").is_file()


def fetch_manifest(source: str, timeout=15) -> dict:
    """매니페스트 가져오기. 원격은 https만, 로컬 파일은 명시 경로만."""
    source = (source or "").strip()
    if not source:
        raise UpdateError("업데이트 주소가 설정돼 있지 않습니다. 고급 설정에서 매니페스트 주소를 넣어 주세요.")
    if _is_local_source(source):
        path = Path(source[7:] if source.startswith("file://") else source).expanduser()
        try:
            raw = path.read_bytes()
        except OSError as e:
            raise UpdateError(f"업데이트 정보 파일을 읽을 수 없습니다: {path} ({e.strerror or e})") from None
        if len(raw) > MAX_MANIFEST_BYTES:
            raise UpdateError("업데이트 정보 파일이 너무 큽니다.")
    else:
        if urlparse(source).scheme != "https":
            raise UpdateError("업데이트 주소는 https만 사용할 수 있습니다.")
        req = urllib.request.Request(source, headers=core.UA)
        opener = urllib.request.build_opener(_HttpsOnlyRedirect, urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read(MAX_MANIFEST_BYTES + 1)
        except UpdateError:
            raise
        except Exception as e:
            raise UpdateError(f"업데이트 정보를 가져오지 못했습니다: {core.translate_error(e)}") from None
        if len(raw) > MAX_MANIFEST_BYTES:
            raise UpdateError("업데이트 정보가 너무 큽니다.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        raise UpdateError("업데이트 정보가 올바른 JSON이 아닙니다.") from None
    return parse_manifest(data)


def check_for_update(source: str, current=None, timeout=15):
    """반환 (매니페스트, 업데이트 필요 여부)."""
    manifest = fetch_manifest(source, timeout=timeout)
    current = current or core.VERSION
    need = core._version_tuple(manifest["version"]) > core._version_tuple(current)
    return manifest, need


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download_update(manifest: dict, dest_dir=None, allow_local=False, timeout=60, installer=False) -> Path:
    """새 exe(또는 installer=True면 설치 프로그램)를 내려받아 해시 검증 후 pending으로 등록.
    검증 실패 시 삭제하고 중단."""
    manifest = parse_manifest(manifest)
    if installer:
        if not manifest.get("installer"):
            raise UpdateError("이 버전에는 설치 프로그램이 없습니다.")
        manifest = manifest["installer"]
    dest_dir = Path(dest_dir) if dest_dir else UPDATE_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / (f"video-downloader-setup-{manifest['version']}.exe" if installer
                        else f"video-downloader-{manifest['version']}.exe")
    part = final.with_suffix(".exe.part")
    url = manifest["url"]
    try:
        if _is_local_source(url):
            if not allow_local:
                raise UpdateError("업데이트 다운로드 주소는 https만 사용할 수 있습니다.")
            src = Path(url[7:] if url.startswith("file://") else url).expanduser()
            if not src.is_file():
                raise UpdateError(f"업데이트 파일을 찾을 수 없습니다: {src}")
            if src.stat().st_size > MAX_UPDATE_BYTES:
                raise UpdateError("업데이트 파일이 너무 큽니다.")
            shutil.copyfile(src, part)
        else:
            if urlparse(url).scheme != "https":
                raise UpdateError("업데이트 다운로드 주소는 https만 사용할 수 있습니다.")
            req = urllib.request.Request(url, headers=core.UA)
            opener = urllib.request.build_opener(_HttpsOnlyRedirect, urllib.request.ProxyHandler({}))
            total = 0
            with opener.open(req, timeout=timeout) as r, open(part, "wb") as f:
                while True:
                    chunk = r.read(1024 * 256)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_UPDATE_BYTES:
                        raise UpdateError("업데이트 파일이 너무 큽니다. 중단했습니다.")
                    f.write(chunk)
        if manifest.get("size") and part.stat().st_size != manifest["size"]:
            raise UpdateError("내려받은 업데이트 파일 크기가 정보와 다릅니다. 중단했습니다.")
        if _sha256_file(part) != manifest["sha256"]:
            raise UpdateError("내려받은 업데이트 파일의 해시가 정보와 다릅니다. 안전을 위해 중단했습니다.")
        part.replace(final)
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except Exception as e:
        part.unlink(missing_ok=True)
        raise UpdateError(f"업데이트를 내려받지 못했습니다: {core.translate_error(e)}") from None
    pending = {"version": manifest["version"], "path": str(final),
               "sha256": manifest["sha256"],
               "target": str(Path(sys.executable)) if getattr(sys, "frozen", False) else ""}
    core._atomic_write_json(dest_dir / "pending.json", pending)
    return final


def load_pending(dest_dir=None):
    p = (Path(dest_dir) if dest_dir else UPDATE_DIR) / "pending.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and Path(str(data.get("path") or "")).is_file():
            return data
    except Exception:
        pass
    return None


def apply_update_file(new_path, target) -> Path:
    """새 파일로 교체하고 이전 파일을 .bak으로 남긴다. 실패 시 롤백.

    실행 중이 아닌 파일(테스트/수동 교체)용. 실행 중 exe는
    schedule_windows_replace의 헬퍼가 종료 후 같은 일을 한다."""
    new_path, target = Path(new_path), Path(target)
    if not new_path.is_file():
        raise UpdateError(f"업데이트 파일이 없습니다: {new_path}")
    backup = target.with_name(target.name + ".bak")
    staged = target.with_name(target.name + ".new")
    shutil.copyfile(new_path, staged)
    try:
        if target.exists():
            backup.unlink(missing_ok=True)
            target.replace(backup)
        staged.replace(target)
    except Exception as e:
        staged.unlink(missing_ok=True)
        if backup.is_file() and not target.exists():
            backup.replace(target)  # 롤백
        raise UpdateError(f"업데이트 교체에 실패해 이전 버전으로 되돌렸습니다: {e}") from None
    return backup


def rollback(target) -> bool:
    target = Path(target)
    backup = target.with_name(target.name + ".bak")
    if not backup.is_file():
        return False
    broken = target.with_name(target.name + ".broken")
    broken.unlink(missing_ok=True)
    if target.exists():
        target.replace(broken)
    backup.replace(target)
    broken.unlink(missing_ok=True)
    return True


def windows_replace_script(new_path, target, pid) -> str:
    """실행 중 exe 교체 헬퍼(bat) 내용. 종료 대기 -> 백업 -> 교체 -> 재실행,
    교체 실패 시 백업 복원. 경로는 따옴표로 감싸고 %는 이스케이프한다."""
    def q(p):
        return '"' + str(p).replace("%", "%%").replace('"', "") + '"'
    new_path, target = Path(new_path), Path(target)
    backup = target.with_name(target.name + ".bak")
    return "\r\n".join([
        "@echo off",
        "chcp 65001 >nul",
        f"set PID={int(pid)}",
        ":wait",
        'tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul',
        "if not errorlevel 1 (timeout /t 1 /nobreak >nul & goto wait)",
        f"if exist {q(backup)} del /f /q {q(backup)}",
        "ver >nul",
        f"if exist {q(target)} move /y {q(target)} {q(backup)} >nul",
        "if errorlevel 1 goto start_old",
        f"move /y {q(new_path)} {q(target)} >nul",
        "if errorlevel 1 (",
        f"  if exist {q(backup)} move /y {q(backup)} {q(target)} >nul",
        ")",
        ":start_old",
        f"start \"\" {q(target)}",
        'del "%~f0"',
        "",
    ])


def schedule_windows_replace(new_path, target=None, pid=None, dest_dir=None) -> Path:
    """헬퍼 bat를 쓰고 분리 실행한다. 호출 쪽은 곧바로 종료해야 한다."""
    target = Path(target) if target else Path(sys.executable)
    dest_dir = Path(dest_dir) if dest_dir else UPDATE_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    helper = dest_dir / "apply-update.bat"
    helper.write_text(windows_replace_script(new_path, target, pid or os.getpid()),
                      encoding="utf-8")
    if os.name == "nt":
        subprocess.Popen(["cmd", "/c", str(helper)],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                         | getattr(subprocess, "DETACHED_PROCESS", 0),
                         close_fds=True)
    return helper


def windows_installer_script(setup_path, pid, silent=True, relaunch=None) -> str:
    """설치 프로그램으로 업데이트하는 헬퍼(bat). 앱이 끝나길 기다렸다가 설치 프로그램을 실행하고,
    조용히 설치한 경우에는 끝난 뒤 앱을 다시 켠다."""
    def q(p):
        return '"' + str(p).replace("%", "%%").replace('"', "") + '"'
    args = " /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /NOCANCEL" if silent else ""
    lines = ["@echo off", "chcp 65001 >nul", f"set PID={int(pid)}", ":wait",
             'tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul',
             "if not errorlevel 1 (timeout /t 1 /nobreak >nul & goto wait)",
             f"start \"\" /wait {q(setup_path)}{args}"]
    if silent and relaunch:
        lines.append(f"start \"\" {q(relaunch)}")
    lines += [f"del /f /q {q(setup_path)} >nul 2>nul", 'del "%~f0"', ""]
    return "\r\n".join(lines)


def schedule_installer(setup_path, silent=True, pid=None, dest_dir=None) -> Path:
    """설치 프로그램 헬퍼를 분리 실행한다. 호출 쪽은 곧바로 종료해야 한다."""
    dest_dir = Path(dest_dir) if dest_dir else UPDATE_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    helper = dest_dir / "run-installer.bat"
    relaunch = Path(sys.executable) if (silent and getattr(sys, "frozen", False)) else None
    helper.write_text(windows_installer_script(setup_path, pid or os.getpid(), silent, relaunch), encoding="utf-8")
    if os.name == "nt":
        subprocess.Popen(["cmd", "/c", str(helper)],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                         | getattr(subprocess, "DETACHED_PROCESS", 0),
                         close_fds=True)
    return helper


def clear_pending(dest_dir=None):
    p = (Path(dest_dir) if dest_dir else UPDATE_DIR) / "pending.json"
    p.unlink(missing_ok=True)
