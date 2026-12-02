"""本机运行之间的数据占用。一份文件对应一个业务对象，用文件锁串行领取。

多台 QA Platform 之间的共享租约不在这一阶段。
"""

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from qa_platform.store import read_state, write_json

LEASE_TTL_S = 30 * 60
HELD = "held"
RELEASED = "released"
_LABEL_LIMIT = 80
_ID_LIMIT = 200


def root_for(run_dir: Path) -> Path:
    """同一批运行共用的租约目录。`var/runs/<id>` 对应 `var/leases`。"""
    parent = run_dir.parent
    if parent.name == "runs":
        return parent.parent / "leases"
    return parent / "leases"


def run_identity(run_dir: Path) -> str:
    state = read_state(run_dir)
    text = state.get("id")
    if isinstance(text, str) and text.strip():
        return text.strip()
    return run_dir.name


def scope_of(state: dict) -> dict:
    """系统、租户和店铺。没有单独配置时，系统用项目，其余留空。"""
    system = _label(state.get("system")) if isinstance(state, dict) else ""
    if not system and isinstance(state, dict):
        system = _label(state.get("project_id"))
    tenant = _label(state.get("tenant")) if isinstance(state, dict) else ""
    store_id = _label(state.get("store_id")) if isinstance(state, dict) else ""
    return {"system": system or "local", "tenant": tenant, "store_id": store_id}


def claim(
    root: Path,
    *,
    system: str,
    tenant: str,
    store_id: str,
    object_type: str,
    business_id: str,
    run_id: str,
    pre_state: dict,
    ttl_s: int = LEASE_TTL_S,
    now=None,
    alive=None,
) -> dict:
    """领走这个对象。别的运行还占着且租约有效时，返回对方的记录。"""
    moment = _moment(now)
    record = {
        "system": system,
        "tenant": tenant,
        "store_id": store_id,
        "object_type": object_type,
        "business_id": business_id,
        "run_id": run_id,
        "pid": os.getpid(),
        "leased_at": _stamp(moment),
        "expires_at": _stamp(moment + timedelta(seconds=ttl_s)),
        "pre_state": dict(pre_state),
        "status": HELD,
    }
    path = _path(root, record)
    with _locked(root):
        current = _read(path)
        if (
            isinstance(current, dict)
            and current.get("status") == HELD
            and current.get("run_id") != run_id
            and not _stale(current, moment, alive)
        ):
            return current
        _write(path, record)
    return record


def release(
    root: Path,
    *,
    system: str,
    tenant: str,
    store_id: str,
    object_type: str,
    business_id: str,
    run_id: str,
) -> bool:
    """只释放本运行占着的对象。"""
    key = {
        "system": system,
        "tenant": tenant,
        "store_id": store_id,
        "object_type": object_type,
        "business_id": business_id,
    }
    path = _path(root, key)
    with _locked(root):
        current = _read(path)
        if not isinstance(current, dict) or current.get("run_id") != run_id or current.get("status") != HELD:
            return False
        current["status"] = RELEASED
        _write(path, current)
    return True


def release_run(run_dir: Path) -> None:
    """运行结束时放开本运行的占用。进程中途消失则等到租约过期后再领。"""
    path = run_dir / "leases.json"
    ledger = _read(path)
    holds = ledger.get("holds") if isinstance(ledger, dict) else None
    if not isinstance(holds, list):
        holds = []
    run_id = run_identity(run_dir)
    root = root_for(run_dir)
    baseline = run_dir / "baseline.json"
    document = _read(baseline)
    leases = document.get("leases") if isinstance(document, dict) and isinstance(document.get("leases"), list) else []
    seen = set()
    for record in [*holds, *leases]:
        if not isinstance(record, dict) or record.get("status") != HELD:
            continue
        if record.get("run_id") not in (None, "", run_id):
            continue
        identity = (
            str(record.get("object_type") or ""),
            str(record.get("business_id") or ""),
        )
        if identity in seen:
            record["status"] = RELEASED
            continue
        seen.add(identity)
        release(root, **_key(record), run_id=str(record.get("run_id") or run_id))
        record["status"] = RELEASED
    if holds:
        write_json(path, {"holds": holds})
    if leases and isinstance(document, dict):
        write_json(baseline, document)


def write_ledger(run_dir: Path, holds: list) -> None:
    write_json(run_dir / "leases.json", {"holds": holds})


def business_id(value) -> str | None:
    text = str(value).strip() if value is not None else ""
    if not text or len(text) > _ID_LIMIT:
        return None
    if any(char in text for char in "\\\n\r\x00"):
        return None
    return text


def _key(record: dict) -> dict:
    return {
        "system": str(record.get("system") or ""),
        "tenant": str(record.get("tenant") or ""),
        "store_id": str(record.get("store_id") or ""),
        "object_type": str(record.get("object_type") or ""),
        "business_id": str(record.get("business_id") or ""),
    }


def _label(value) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or any(char in text for char in "\n\r\x00"):
        return ""
    return text[:_LABEL_LIMIT]


def _path(root: Path, record: dict) -> Path:
    parts = [
        str(record.get("system") or ""),
        str(record.get("tenant") or ""),
        str(record.get("store_id") or ""),
        str(record.get("object_type") or ""),
        str(record.get("business_id") or ""),
    ]
    digest = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()
    return root / f"{digest}.json"


@contextmanager
def _locked(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    handle = (root / ".lock").open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _read(path: Path) -> dict | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, record: dict) -> None:
    if path.is_symlink():
        path.unlink()
    write_json(path, record)


def _moment(now) -> datetime:
    current = now() if now is not None else datetime.now().astimezone()
    if current.tzinfo is None:
        return current.astimezone()
    return current


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _stale(record: dict, moment: datetime, alive) -> bool:
    expires = record.get("expires_at")
    if not isinstance(expires, str):
        return True
    try:
        deadline = datetime.fromisoformat(expires)
    except ValueError:
        return True
    if deadline.tzinfo is None:
        deadline = deadline.astimezone()
    if deadline <= moment:
        return True
    pid = record.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int):
        return True
    check = alive if alive is not None else _alive
    return not check(pid)


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True
