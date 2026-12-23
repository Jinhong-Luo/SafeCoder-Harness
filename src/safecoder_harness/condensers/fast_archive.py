"""独立会话私有归档。对模型只暴露编号，原文成功持久化后才返回替换结果。"""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import tempfile
from .adaptive_masking import AdaptiveArchive, Policy
from .fast_evidence import fast_review
from .adaptive_evidence import Evidence, dump


@dataclass(frozen=True)
class Record:
    full_text: str
    tool_call_id: str
    event_id: str
    tool_name: str

    @property
    def char_count(self):
        return len(self.full_text)


class DiskStore:
    def __init__(self, root: Path):
        root.mkdir(mode=0o700, exist_ok=True)
        st = root.stat()
        if (
            root.resolve() != root.absolute()
            or st.st_mode & 0o077
            or st.st_uid != os.getuid()
        ):
            raise PermissionError("归档目录必须是当前用户独占的真实目录")
        self.root = root

    def path(self, event):
        if not re.fullmatch("[0-9a-f]{32}", event):
            raise KeyError("invalid event")
        return self.root / (event + ".txt")

    def put(self, *, event_id, tool_call_id, tool_name, full_text):
        path = self.path(event_id)
        payload = tool_name.encode() + b"\n" + full_text.encode()
        data = (
            tool_call_id.encode()
            + b"\n"
            + hashlib.sha256(payload).hexdigest().encode()
            + b"\n"
            + payload
        )
        fd, tmp = tempfile.mkstemp(dir=self.root)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, path)
            except FileExistsError:
                if path.is_symlink() or path.read_bytes() != data:
                    raise ValueError("归档编号冲突")
            directory = os.open(self.root, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            os.unlink(tmp)

    def get(self, event_id, *, count_metric=True):
        try:
            fd = os.open(self.path(event_id), os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as f:
            cid, checksum, payload = f.read().split(b"\n", 2)
        if hashlib.sha256(payload).hexdigest().encode() != checksum:
            raise ValueError("原文校验失败")
        tool_name, text = payload.decode().split("\n", 1)
        return Record(text, cid.decode(), event_id, tool_name)


class FastArchive(AdaptiveArchive):
    """识别交付目录复查、明确写入后的同单核验。静态推断只影响视图。"""

    def __init__(self, policy, root):
        super().__init__(policy, reviewer=fast_review, store=DiskStore(root))
        self.changed = set()

    def add(self, name, args, output, turn, *, meta=Evidence()):
        if name in ("commerce_cli", "Bash") and meta.effect == "unknown":
            cmd = args.get("command" if name == "commerce_cli" else "code", "")
            issue = re.search(r"\bjira\s+issue\s+view\s+([\w-]+)", cmd)
            edits = re.findall(
                r"\bjira\s+issue\s+(?:edit|move|assign|link|delete|comment|transition|update)\s+([\w-]+)",
                cmd,
            )
            if edits:
                self.changed.update(edits)
                meta = Evidence("write")
            elif (issue and issue[1] in self.changed) or re.search(r"\boutputs/", cmd):
                meta = Evidence("verify")
        super().add(name, args, output, turn, meta=meta)


def fast_archive(root, mode, entry=4000, ratio=3.5):
    policy = Policy(
        budget=32768,
        mode=mode,
        entry=entry,
        alpha=1.0,
        start=0.25,
        p0=True,
        ratio=ratio,
    )
    return FastArchive(policy, root)


class EntrySession:
    """适配原工具进程的 view/add/read 协议。F 只比较刚返回的正文。"""

    def __init__(self, root):
        self.arc = fast_archive(root, "entry")

    def view(self):
        t = self.arc.last_turn + 1

        def render(mask):
            return "", dump(
                [
                    mask.get(str(j), v.raw)
                    for j, v in enumerate(self.arc.items)
                    if v.turn == t - 1
                ]
            )

        return self.arc.view(t, render, remaining=1)

    def add(self, *args, **kwargs):
        self.arc.add(*args, **kwargs)

    def read(self, args):
        try:
            return self.arc.read(args)
        except (KeyError, TypeError, ValueError):
            return "Invalid retrieve_observation arguments."
