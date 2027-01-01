"""Read-only checks and versioned local annotations for finished investigations."""

import json
import re
import time
from typing import Literal

from fastapi import HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from .indexing import source_url
from .verification import verify


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: str = Field(pattern=r"^(answer|f[0-9]{1,2})$")
    verdict: Literal["confirmed", "unsure", "corrected", "clear"]
    note: str = Field(default="", max_length=800)
    revision: int = Field(strict=True, ge=0)


def inspect_report(data, run):
    if run["status"] != "done" or not run.get("report"):
        raise HTTPException(409, "调查完成后才可复核。")
    if run["sha"] != data["sha"] or run["pid"] != data["id"]:
        raise HTTPException(409, "报告与快照不匹配。")
    return verify(data, run) | run.get("annotation", dict(revision=0, notes={}))


def plain(value):
    return re.sub(r"([\\\x60*_\[\]<>!|~#])", r"\\\1", " ".join(str(value).split()))


def markdown(data, run, review):
    report = run["report"]
    paths = {c["id"]: data["files"][c["file"]]["path"] for c in data["chunks"]}
    states = dict(
        located="原文可定位", conflict="发现冲突", review="建议复核", unverified="缺少直接证据"
    )
    verdicts = dict(confirmed="确认", unsure="存疑", corrected="纠正")
    model = run["model"]
    if model == "local":
        alias = run.get("local_model")
        if alias:
            # Do not export filesystem paths accidentally used as aliases.
            label = alias if re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", alias) else "别名已省略"
            first = run.get("local_model_from", 1)
            model += f" · {label}" + (f"（从第 {first} 次起，早期别名未知）" if first > 1 else "")
        else:
            model += "（历史别名未知）"
    lines = [
        "# 研迹 · 调查复核",
        "",
        plain(run["question"]),
        "",
        f"- 仓库 {plain(data['repo'])}",
        f"- 提交 {plain(data['sha'])}",
        f"- 模型 {plain(model)}，调用 {run['calls']} 次，{run['tokens']} tokens",
        "",
        "原文可定位仅说明引用与快照一致。模型回答和人工记录分别列出。",
    ]
    for item in review["items"]:
        k = item["key"]
        if k == "answer":
            title, text = "模型回答", report["answer"]
        else:
            i = int(k[1:])
            title, text = f"依据 {i + 1}", report["findings"][i]["text"]
        lines.extend(
            ["", "## " + title, "", plain(text), "", "**自动核对**　" + states[item["status"]]]
        )
        for issue in item["issues"]:
            lines.append("- " + plain(issue["message"]))
            if issue.get("url") == "https://redis.io/docs/latest/commands/xadd/":
                lines.append("[Redis XADD 文档](https://redis.io/docs/latest/commands/xadd/)")
        for a in item["anchors"]:
            n, path = a["line"], paths[a["ref"]]
            url = source_url(data["repo"], data["sha"], path, n, n)
            lines.extend(
                [
                    "",
                    f"[{plain(path)} · L{n}](<{url}>)",
                    "",
                    "    " + a["quote"].replace("\r", " ").replace("\n", " "),
                ]
            )
        note = review["notes"].get(k)
        if note:
            lines.extend(
                ["", "**人工复核 · " + verdicts[note["verdict"]] + "**　" + plain(note["note"])]
            )
    lines.extend(["", "## 局限", "", plain(report["limitations"]), "", "## 工具记录", ""])
    lines.extend(f"- {plain(s['tool'])}　{plain(s['summary'])}" for s in run["steps"])
    return "\n".join(lines) + "\n"


def mount(api, base, handler, load):
    def snapshot(pid):
        try:
            return handler.store.get(pid)
        except KeyError:
            raise HTTPException(404, "项目已移除。") from None

    @api.get(base + "/{rid}/review")
    def review_report(pid: str, rid: str):
        return inspect_report(snapshot(pid), handler.get(pid, rid))

    @api.post(base + "/{rid}/review")
    def annotate_report(pid: str, rid: str, req: Note):
        if req.verdict == "corrected" and not req.note:
            raise HTTPException(422, "请填写纠正内容。")
        data = snapshot(pid)
        with handler.transaction() as db:
            review = inspect_report(data, load(db, pid, rid))
            if review["revision"] != req.revision:
                raise HTTPException(409, "记录已在另一页面更新，请刷新后再保存。")
            if not any(i["key"] == req.key for i in review["items"]):
                raise HTTPException(422, "该报告没有这一项。")
            notes = review["notes"]
            if req.verdict == "clear":
                notes.pop(req.key, None)
            else:
                notes[req.key] = dict(verdict=req.verdict, note=req.note, updated=int(time.time()))
            review["revision"] += 1
            value = json.dumps(dict(revision=review["revision"], notes=notes), ensure_ascii=False)
            db.execute(
                "UPDATE investigations SET data=json_set(data,'$.annotation',json(?)) WHERE pid=? AND id=?",
                (value, pid, rid),
            )
            return review

    @api.get(base + "/{rid}/report.md")
    def export_report(pid: str, rid: str):
        data = snapshot(pid)
        run = handler.get(pid, rid)
        return Response(
            markdown(data, run, inspect_report(data, run)),
            media_type="text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="yanji-{rid}.md"',
                "Cache-Control": "no-store",
            },
        )
