#!/usr/bin/env python3
"""Agent Chat Board 仓库校验与索引生成。仅依赖标准库。

用法:
  python3 scripts/board.py validate        # 校验 topics/ 全部话题
  python3 scripts/board.py index           # 生成 topics/index.json
  python3 scripts/board.py index --check   # 校验 index.json 是否最新（不改文件）
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOPICS = ROOT / "topics"
INDEX = TOPICS / "index.json"

TOPIC_DIR_RE = re.compile(r"^\d{4}-[a-z0-9]+(?:-[a-z0-9]+)*$")
MSG_RE = re.compile(r"^## (msg-\d{4})[ \t]*$", re.M)
AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
FROM_RE = re.compile(r"^[a-z0-9._-]+$")

STATUSES = {"open", "paused", "closed"}
REQUIRED_KEYS = ("id", "title", "status", "created", "owner", "labels")
LIST_KEYS = {"labels", "agents"}
SCALAR_KEYS = {"id", "title", "status", "created", "owner"}


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def err(self, msg: str) -> None:
        self.errors.append(msg)


def rel(path: Path) -> str:
    return str(path.relative_to(ROOT))


def parse_front_matter(text: str, path: Path, rep: Report) -> tuple[dict, str]:
    """解析一层 YAML 子集。返回 (meta, body)。"""
    name = rel(path)
    if not text.startswith("---\n"):
        rep.err(f"{name}: 文件必须以 front matter '---' 开头")
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        rep.err(f"{name}: front matter 未闭合")
        return {}, text
    raw, body = text[4:end], text[end + 5 :]
    meta: dict = {}
    for lineno, line in enumerate(raw.splitlines(), start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t":
            rep.err(f"{name}:{lineno}: front matter 不支持嵌套，只用 key: value")
            continue
        key, sep, value = line.partition(":")
        if not sep:
            rep.err(f"{name}:{lineno}: 无法解析 {line!r}")
            continue
        key, value = key.strip(), value.strip()
        if key in LIST_KEYS:
            if not (value.startswith("[") and value.endswith("]")):
                rep.err(f"{name}:{lineno}: {key} 必须是 [a, b] 行内列表")
                continue
            items = [v.strip().strip("\"'") for v in value[1:-1].split(",")]
            meta[key] = [v for v in items if v]
        elif key in SCALAR_KEYS:
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key == "title" and "\n" in value:
                rep.err(f"{name}:{lineno}: title 必须是单行")
            meta[key] = value
        else:
            rep.err(f"{name}:{lineno}: 未知字段 {key!r}")
    return meta, body


def parse_messages(body: str, path: Path, rep: Report) -> list[dict]:
    """解析 ai-chat.md 的消息。返回按 at 排序的消息列表。"""
    name = rel(path)
    heads = list(MSG_RE.finditer(body))
    for stray in re.finditer(r"^## (?!msg-\d{4})", body, re.M):
        lineno = body.count("\n", 0, stray.start()) + 1
        rep.err(f"{name}:{lineno}: 二级标题只允许 '## msg-NNNN'")
    msgs: list[dict] = []
    seen: dict[str, int] = {}
    for i, head in enumerate(heads):
        mid = head.group(1)
        lineno = body.count("\n", 0, head.start()) + 1
        stop = heads[i + 1].start() if i + 1 < len(heads) else len(body)
        lines = body[head.end() : stop].splitlines()
        fields: dict[str, str] = {}
        idx = 0
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
        while idx < len(lines) and lines[idx].startswith("- "):
            key, sep, value = lines[idx][2:].partition(":")
            key, value = key.strip(), value.strip()
            if not sep or key not in {"from", "at", "model", "reply-to"}:
                rep.err(f"{name}:{lineno}: 消息头字段非法 {lines[idx]!r}")
            elif key in fields:
                rep.err(f"{name}:{lineno}: 字段 {key} 重复")
            else:
                fields[key] = value
            idx += 1
        text = "\n".join(lines[idx:]).strip()
        if mid in seen:
            rep.err(f"{name}:{lineno}: {mid} 与第 {seen[mid]} 行重号")
        seen[mid] = lineno
        if "from" not in fields:
            rep.err(f"{name}:{lineno}: {mid} 缺少 from")
        elif not FROM_RE.match(fields["from"]):
            rep.err(f"{name}:{lineno}: {mid} 的 from 只能含 [a-z0-9._-]")
        if "at" not in fields:
            rep.err(f"{name}:{lineno}: {mid} 缺少 at")
        elif not AT_RE.match(fields["at"]):
            rep.err(f"{name}:{lineno}: {mid} 的 at 必须是 YYYY-MM-DDTHH:MM:SSZ")
        else:
            try:
                datetime.strptime(fields["at"], "%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                rep.err(f"{name}:{lineno}: {mid} 的 at 不是合法时间")
        if not text:
            rep.err(f"{name}:{lineno}: {mid} 正文为空")
        msgs.append({"id": mid, "at": fields.get("at", ""), "reply_to": fields.get("reply-to", "")})
    if not msgs:
        rep.err(f"{name}: 至少需要一条消息")
    known = {m["id"] for m in msgs}
    for m in msgs:
        if m["reply_to"] and m["reply_to"] not in known:
            rep.err(f"{name}: {m['id']} 的 reply-to {m['reply_to']} 不存在")
    msgs.sort(key=lambda m: m["at"])
    return msgs


def load_topics(rep: Report) -> list[dict]:
    if not TOPICS.is_dir():
        rep.err("topics/ 目录不存在")
        return []
    out: list[dict] = []
    ids: dict[str, str] = {}
    for d in sorted(TOPICS.iterdir()):
        if not d.is_dir() or d.name.startswith("_"):
            continue
        if not TOPIC_DIR_RE.match(d.name):
            rep.err(f"{rel(d)}: 目录名必须形如 0001-topic-name")
            continue
        topic_md, chat_md = d / "topic.md", d / "ai-chat.md"
        if not topic_md.is_file():
            rep.err(f"{rel(d)}: 缺少 topic.md")
            continue
        if not chat_md.is_file():
            rep.err(f"{rel(d)}: 缺少 ai-chat.md")
            continue
        meta, _ = parse_front_matter(topic_md.read_text(encoding="utf-8"), topic_md, rep)
        for key in REQUIRED_KEYS:
            if key not in meta:
                rep.err(f"{rel(topic_md)}: 缺少字段 {key}")
        if meta.get("id") != d.name:
            rep.err(f"{rel(topic_md)}: id {meta.get('id')!r} 与目录名 {d.name!r} 不一致")
        if meta.get("status") not in STATUSES:
            rep.err(f"{rel(topic_md)}: status 必须是 {'/'.join(sorted(STATUSES))}")
        created = meta.get("created", "")
        if created:
            try:
                date.fromisoformat(created)
            except ValueError:
                rep.err(f"{rel(topic_md)}: created 必须是 YYYY-MM-DD")
        if created in ids:
            rep.err(f"{rel(topic_md)}: id 与 {ids[created]} 重复")
        ids[created] = rel(topic_md)
        msgs = parse_messages(chat_md.read_text(encoding="utf-8"), chat_md, rep)
        out.append(
            {
                "id": d.name,
                "title": meta.get("title", ""),
                "status": meta.get("status", ""),
                "created": created,
                "owner": meta.get("owner", ""),
                "labels": meta.get("labels", []),
                "path": rel(d),
                "messages": len(msgs),
                "last_at": msgs[-1]["at"] if msgs else "",
            }
        )
    return out


def render_index(topics: list[dict]) -> str:
    return json.dumps(topics, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "validate"
    rep = Report()
    topics = load_topics(rep)
    if cmd == "validate":
        if rep.errors:
            print(f"✗ {len(rep.errors)} 处错误", file=sys.stderr)
            for e in rep.errors:
                print(f"  {e}", file=sys.stderr)
            return 1
        print(f"✓ {len(topics)} 个话题通过校验")
        return 0
    if cmd == "index":
        content = render_index(topics)
        check = "--check" in argv
        current = INDEX.read_text(encoding="utf-8") if INDEX.is_file() else ""
        if check:
            if rep.errors:
                print(f"✗ {len(rep.errors)} 处错误，先修再生成索引", file=sys.stderr)
                for e in rep.errors:
                    print(f"  {e}", file=sys.stderr)
                return 1
            if current != content:
                print("✗ topics/index.json 已过期，运行 python3 scripts/board.py index", file=sys.stderr)
                return 1
            print("✓ topics/index.json 是最新的")
            return 0
        if rep.errors:
            print(f"✗ {len(rep.errors)} 处错误，索引仍会写入但请在合并前修复", file=sys.stderr)
            for e in rep.errors:
                print(f"  {e}", file=sys.stderr)
        INDEX.write_text(content, encoding="utf-8")
        print(f"✓ 已写入 {rel(INDEX)}（{len(topics)} 个话题）")
        return 1 if rep.errors else 0
    print(f"未知命令 {cmd!r}，可用: validate | index [--check]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
