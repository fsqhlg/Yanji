"""Render a private offline drill-down. No LLM calls. Bind verdicts to exact answers."""

import argparse
import hashlib
import json
from collections import Counter
from html import escape as esc
from pathlib import Path

from scripts.cross_project import SUITES, load_suite, summarize

NAMES = {"direct": "直接提问", "rag": "单次检索", "limited": "受限 Agent", "agent": "完整 Agent"}
LABEL = dict(A="答全", P="部分", X="有误", N="未作答", F="执行失败", U="未复核")


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def grade(review, row):
    label = review.get(row["id"], {}).get("labels", {}).get(row["mode"])
    if not label:
        return "U"
    digest = hashlib.sha256((row["answer"] or row["message"]).encode()).hexdigest()
    if label["sha256"] != digest or (row["status"] == "failed") != (label["mark"] == "F"):
        raise ValueError("Review does not match the saved answer")
    return label["mark"]


def evidence(data, case, d):
    if "steps" not in d:
        return None
    anchors = {
        (a["ref"], a["line"], a["quote"])
        for s in d["steps"]
        if not s.get("skipped")
        for a in s["anchors"]
    }
    parts = {p["id"]: p for p in data["chunks"]}
    n = 0
    for t in case["targets"]:
        ref, line = t["ref"], t["line"]
        raw = data["files"][parts[ref]["file"]]["lines"][line - 1]
        n += int((ref, line, raw) in anchors)
    score = d.get("score", {})
    if score and (n != score["read"] or len(case["targets"]) != score["total"]):
        raise ValueError("Evidence count changed")
    return dict(read=n, cited=score.get("cited", 0), total=len(case["targets"]))


def collect(root, review):
    results = read(root / "retrieval.json")
    cases = []
    for name, bundle in zip(SUITES, results, strict=True):
        data, questions, digest = load_suite(name, root)
        if (bundle["suite"], bundle["sha"], bundle["repo"], bundle["k"]) != (
            digest,
            data["sha"],
            data["repo"],
            8,
        ):
            raise ValueError("Wrong retrieval series")
        for target, row in zip(questions, bundle["rows"], strict=True):
            if target["id"] != row["id"]:
                raise ValueError("Out-of-order row")
            c = dict(**target, repo=data["repo"], sha=data["sha"], ranks=row, answers={})
            parts = {chunk["id"]: chunk for chunk in data["chunks"]}
            for t in c["targets"]:
                t["path"] = data["files"][parts[t["ref"]]["file"]]["path"]
            cases.append(c)
            if not c["probe"]:
                continue
            for m in NAMES:
                d = read(root / "run" / m / (c["id"] + ".json"))
                if (d["suite"], d["mode"], d["id"], d["sha"], d["model"]) != (
                    digest,
                    m,
                    c["id"],
                    data["sha"],
                    "deepseek-flash",
                ):
                    raise ValueError("Wrong probe series")
                c["answers"][m] = dict(**d, mark=grade(review, d), coverage=evidence(data, c, d))
    return cases, results


def modes(cases):
    rows = {}
    for m in NAMES:
        ds = [c["answers"][m] for c in cases if c["probe"]]
        marks = Counter(d["mark"] for d in ds)
        ev = [d["coverage"] for d in ds if d["coverage"]]
        rows[m] = dict(
            marks=dict(marks),
            done=sum(d["status"] == "done" for d in ds),
            calls=sum(d["calls"] for d in ds),
            tokens=sum(d["tokens"] for d in ds),
            mean_seconds=round(sum(d["seconds"] for d in ds) / len(ds), 2),
            coverage={k: sum(e[k] for e in ev) for k in ("read", "cited", "total")} if ev else None,
            full=sum(
                d["mark"] == "A" and d["coverage"]["cited"] == d["coverage"]["total"]
                for d in ds
                if d["coverage"]
            )
            if ev
            else None,
        )
    return rows


def card(c, review):
    d = c["answers"].get("agent")
    mark = d["mark"] if d else "offline"
    chip = LABEL.get(mark, "仅检索")
    qid = c["id"]
    repo = c["repo"]
    prefix = f"https://github.com/{repo}/blob/{c['sha']}/"
    ranks = c["ranks"]
    out = f"""<details class="case" id="{qid}" data-proj="{esc(repo)}" data-mark="{mark}" data-split="{c["split"]}">
    <summary><small>{qid}　{esc(repo.split("/")[-1])} · {c["split"]}</small><b>{esc(c["question"])}</b>
    <em class="{mark}">{chip}</em></summary><div class="inside">
    <p><strong>核对要点　</strong>{esc(c["rubric"])}</p>"""
    for key, ans in reversed(c["answers"].items()):
        ev = ans["coverage"]
        extra = (
            f" · 读到 {ev['read']}/{ev['total']} · 引用 {ev['cited']}/{ev['total']}" if ev else ""
        )
        out += f"""<article><strong>{NAMES[key]}</strong>　<em class="{ans["mark"]}">{LABEL[ans["mark"]]}</em>
        <small>　{ans["calls"]} 次 · {ans["tokens"]:,} tokens{extra}</small>
        <p>{esc(ans["answer"] or ans["message"])}</p>"""
        if "steps" in ans:
            out += (
                "<small>"
                + esc(" → ".join(s["tool"] + "(" + s["arg"][:48] + ")" for s in ans["steps"]))
                + "</small>"
            )
            if ans.get("recoveries"):
                out += (
                    "<p>"
                    + esc(" / ".join(v["reason"] + v["action"] for v in ans["recoveries"]))
                    + "</p>"
                )
        out += "</article>"
    if d and all(a["mark"] != "U" for a in c["answers"].values()):
        out += "<p><strong>复核说明　</strong>" + esc(review[qid]["note"]) + "</p>"
    out += '<div class="wide"><table><tr><th>固定版本源码</th><th>词法排名</th><th>增强排名</th><th>完整 Agent 引用</th></tr>'
    for idx, t in enumerate(c["targets"]):
        a, b = [ranks[k]["ranks"][idx] or "—" for k in ("lexical", "enhanced")]
        link = esc(prefix + t["path"] + "#L" + str(t["line"]))
        label = esc(t["path"].split("/")[-1] + " · " + t["label"])
        cited = (
            "—"
            if not d
            else "✓"
            if d.get("score") and d["score"]["targets"][idx]["cited"]
            else "未命中"
        )
        out += f'<tr><td><a href="{link}" target="_blank" rel="noopener">{label}</a></td><td>{a}</td><td>{b}</td><td>{cited}</td></tr>'
    return out + "</table></div></div></details>"


def render(root, review):
    cases, bundles = collect(root, review)
    stats = modes(cases)
    print(json.dumps(stats, ensure_ascii=False))
    for b in bundles:
        print(b["repo"], modes([c for c in cases if c["repo"] == b["repo"]])["agent"])
    summary = ""
    opts = ""
    for b in bundles:
        rs = [r for r in b["rows"] if r["split"] == "test"]
        a, z = [summarize(rs, m) for m in ("lexical", "enhanced")]
        repo = esc(b["repo"])
        opts += f"<option>{repo}</option>"
        summary += f"""<tr><td><a href="https://github.com/{repo}/tree/{b["sha"]}">{repo}</a></td>
        <td>{b["files"]} / {b["skipped"]}</td><td>{a["matched"]}/{a["targets"]}</td><td>{z["matched"]}/{z["targets"]}</td>
        <td><meter value="{z["recall"]}" max="1"></meter> {z["recall"]:.1%}</td><td>{z["complete"]}/{z["questions"]}</td></tr>"""
    rows = ""
    for m, s in stats.items():
        cols = (
            [s["done"]]
            + [s["marks"].get(k, 0) for k in "APXNF"]
            + [s["calls"], f"{s['tokens']:,}", str(s["mean_seconds"]) + " s"]
        )
        rows += "<tr><td>" + NAMES[m] + "</td>" + "".join(f"<td>{v}</td>" for v in cols) + "</tr>"
    overall = [row for b in bundles for row in b["rows"] if row["split"] == "test"]
    baseline, enhanced = [summarize(overall, m) for m in ("lexical", "enhanced")]
    a = stats["agent"]
    cov = a["coverage"]
    count = sum(a["marks"].values())
    judged = sum(a["marks"].get(k, 0) for k in "APXNF")
    overview = f"""<section><h2>先看结果</h2>
    <p>测试集 {len(overall)} 题，目标行召回率从词法检索的 <strong>{baseline["recall"]:.1%}</strong> 变为增强检索的 <strong>{enhanced["recall"]:.1%}</strong>。开发集没有计入这两个数字。</p>
    <p>完整 Agent 生成 <strong>{a["done"]}/{count}</strong> 份报告。工具读到 {cov["read"]}/{cov["total"]} 个目标行，最终引用 {cov["cited"]}/{cov["total"]} 个。</p>"""
    if judged == count:
        overview += f"""<p>完整 Agent 答全 <strong>{a["marks"].get("A", 0)}/{count}</strong>，其中 {a["full"]} 题引齐目标行。按预写要点由 AI 对照源码逐题复核，未做独立盲评。</p>"""
    overview += "</section>"
    cards = "".join(card(c, review) for c in cases)
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    return (
        template.replace("{{overview}}", overview)
        .replace("{{summary}}", summary)
        .replace("{{modes}}", rows)
        .replace("{{options}}", opts)
        .replace("{{cards}}", cards)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    f = args.root / "review.json"
    out = render(args.root, read(f) if f.exists() else {})
    (args.root / "index.html").write_text(out, encoding="utf8")
