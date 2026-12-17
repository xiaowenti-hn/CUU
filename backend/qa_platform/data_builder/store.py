import json
import os
import re
import secrets
import tempfile
from pathlib import Path

from .errors import DataBuilderError
from .expected_data import EXPECTED_DATA_FILE

GENERATION_ID = re.compile(r"^dg-[0-9a-f]{24}$")
ARTIFACTS = frozenset({"request.json", "plan.json", "evidence.json", "manifest.json", "snapshot.json",
                       "generation.sql", EXPECTED_DATA_FILE, "verify.sql", "instructions.txt", "state.json", "verification.json"})


class GenerationStore:
    def __init__(self, root: Path):
        self.root = root

    def create(self) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        for _ in range(5):
            generation_id = "dg-" + secrets.token_hex(12)
            try:
                (self.root / generation_id).mkdir(mode=0o700)
                return generation_id
            except FileExistsError:
                continue
        raise DataBuilderError("无法分配生成任务标识", status_code=503)

    def directory(self, generation_id: str) -> Path:
        if not GENERATION_ID.fullmatch(generation_id):
            raise DataBuilderError("找不到生成任务", status_code=404)
        path = self.root / generation_id
        if path.is_symlink() or not path.is_dir() or not path.resolve().is_relative_to(self.root.resolve()):
            raise DataBuilderError("找不到生成任务", status_code=404)
        return path

    def write(self, generation_id: str, name: str, value):
        if name not in ARTIFACTS:
            raise DataBuilderError("未知生成产物")
        folder = self.directory(generation_id)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as f:
                temp = Path(f.name)
                f.write(text)
            os.replace(temp, folder / name)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)

    def artifact(self, generation_id: str, name: str) -> Path:
        if name not in ARTIFACTS:
            raise DataBuilderError("找不到生成产物", status_code=404)
        folder = self.directory(generation_id)
        path = folder / name
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(folder.resolve()):
            raise DataBuilderError("找不到生成产物", status_code=404)
        return path

    def read(self, generation_id: str) -> dict:
        state = self.read_json(generation_id, "state.json")
        try:
            verification = self.read_json(generation_id, "verification.json")
        except DataBuilderError:
            return state
        return {**state, "verification_status": verification["status"], "verification": verification}

    def read_json(self, generation_id: str, name: str) -> dict:
        return json.loads(self.artifact(generation_id, name).read_text(encoding="utf-8"))

    def list_recent(self, limit: int, offset: int = 0) -> tuple[list[dict], bool]:
        if not self.root.is_dir():
            return [], False
        candidates = []
        for folder in self.root.iterdir():
            try:
                state = self.read_json(folder.name, "state.json")
                candidates.append((state.get("created_at", ""), folder.name))
            except (DataBuilderError, OSError, ValueError):
                continue
        candidates.sort(reverse=True)
        records = []
        for _, generation_id in candidates[offset:offset + limit]:
            try:
                state = self.read(generation_id)
            except (DataBuilderError, OSError, ValueError):
                continue
            records.append({key: state[key] for key in (
                "id", "batch_key", "status", "created_at", "database", "verification_status", "row_counts",
            ) if key in state})
        return records, offset + limit < len(candidates)
