"""Compare saved adaptive runs to the original agent without issuing model requests."""

import argparse
from html import escape as e
from pathlib import Path

from scripts.cross_project import SUITES, load_suite, summarize
from scripts.cross_report import LABEL, collect, evidence, grade, read


def compare(root, versions, ranking):
    base, original = collect(root, read(root / "review.json"))
    current = read(root / ranking)
    review = read(root / "adaptive-review.json") if (root / "adaptive-review.json").exists() else {}
    datasets = {}
    for name, x, y in zip(SUITES, original, current, strict=True):
        if any(x[k] != y[k] for k in ("suite", "repo", "sha", "k")):
            raise ValueError("Different test suite")
        datasets[x["repo"]] = load_suite(name, root)[0]
    for c, r in zip(base, (q for bundle in current for q in bundle["rows"]), strict=True):
        if c["id"] != r["id"] or c["ranks"]["enhanced"]["ranks"] != r["enhanced"]["ranks"]:
            raise ValueError("Baseline mismatch")
        c["new"] = r["adaptive"]
        if not c["probe"]:
            continue
        c["note"] = review.get(c["id"], {}).get("note", "")
        for folder in versions:
            d = read(root / folder / "adaptive" / (c["id"] + ".json"))
            original_row = c["answers"]["agent"]
            if d["mode"] != "adaptive" or any(
                d[k] != original_row[k] for k in ("sha", "suite", "model", "id")
            ):
                raise ValueError("Different run")
            c["answers"][folder] = dict(
                d,
                mark=grade(review, dict(d, mode=folder)),
                coverage=evidence(datasets[c["repo"]], c, d),
            )
    return base, current


def summary(rows, method):
    r = summarize(rows, method)
    return f"{r['matched']}/{r['targets']} · {r['recall']:.1%}"


def make_table(head, rows):
    return (
        '<div class="wide"><table><tr>'
        + "".join(f"<th>{e(h)}</th>" for h in head.split())
        + "</tr>"
        + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
        + "</table></div>"
    )


def render(root, versions, ranking):
    cases, bundles = compare(root, versions, ranking)
    last = versions[-1]
    titles = {
        "agent": "原版 Agent",
        "rag": "单次检索",
        **{v: f"自适应 · 第 {i} 版" for i, v in enumerate(versions, 1)},
    }
    tpl = Path(__file__).with_name("cross_report.html").read_text(encoding="utf8")
    html = (
        tpl[: tpl.index("<header>")]
        + """<header><div class="bar"><small>YANJI　 /　 ADAPTIVE RAG　·　DEEPSEEK FLASH</small>
    <h1>同一批源码题，改进了多少？</h1><p>4 个公开项目　·　100 道检索题　·　20 道云端复测题　·　每题至多 4 次调用</p></div></header>
    <main><section><h2>回答与证据</h2>"""
    )
    rows = []
    for k, title in titles.items():
        ds = [c["answers"][k] for c in cases if c["probe"]]
        n = len(ds)
        ev = [d["coverage"] for d in ds if d["coverage"]]
        total = sum(x["total"] for x in ev)
        row = [
            title,
            str(sum(d["status"] == "done" for d in ds)) + "/" + str(n),
            "未复核"
            if any(d["mark"] == "U" for d in ds)
            else str(sum(d["mark"] == "A" for d in ds)) + "/" + str(n),
            *[f"{sum(x[field] for x in ev)}/{total}" if ev else "—" for field in ("read", "cited")],
            sum(d["calls"] for d in ds),
            f"{sum(d['tokens'] for d in ds):,}",
            f"{sum(d['seconds'] for d in ds) / n:.2f} s",
        ]
        rows.append(row)
        print(row)
    html += make_table("方案 生成 答全 读到 引用 调用 Tokens 均时", rows)
    ds = [c["answers"][last] for c in cases if c["probe"]]
    direct = sum(d["route"] == "direct" for d in ds)
    html += f"""<p>最终版有 <strong>{direct}</strong> 题用首轮证据直接生成，另有 {len(ds) - direct} 题进入工具调查。共触发 {sum(len(d["recoveries"]) for d in ds)} 次恢复。</p>
    <small>按预写要点由 AI 复核核心回答。附带说法仍需验证。旧版使用保存的历史结果，各版本按整轮统计。测试题已参与错误分析，不能当作未见样本的准确率。均时含本地处理和网络等待。</small>
    </section><section><h2>前 8 段检索 · 80 道测试题</h2>"""
    rows = []
    opts = ""
    for b in bundles + [dict(rows=[r for g in bundles for r in g["rows"]], repo="合计")]:
        rs = [r for r in b["rows"] if r["split"] == "test"]
        cs = [c for c in cases if c["probe"] and (b["repo"] == "合计" or c["repo"] == b["repo"])]
        repo = e(b["repo"])
        if repo != "合计":
            opts += f"<option>{repo}</option>"
        rows.append(
            [
                repo,
                summary(rs, "enhanced"),
                summary(rs, "adaptive"),
                *[
                    f"{sum(r[key]['complete'] for r in rs)}/{len(rs)}"
                    for key in ("enhanced", "adaptive")
                ],
                *[
                    f"{sum(c['answers'][key]['mark'] == 'A' for c in cs)}/{len(cs)}"
                    if all(c["answers"][key]["mark"] != "U" for c in cs)
                    else "未复核"
                    for key in ("agent", last)
                ],
            ]
        )
    html += make_table("项目 旧召回 新召回 旧完整命中 新完整命中 旧答全 新答全", rows)
    html += "<small>答全列仅统计每个项目的 5 道云端题。只对已索引文件出题，mall 有 237 个候选文件未纳入索引。</small></section>"
    html += (
        tpl[tpl.index("<h2>03") : tpl.index("{{cards}}")]
        .replace("{{options}}", opts)
        .replace("完整 Agent", "最终自适应版")
    )
    for c in cases:
        key = c["id"]
        repo = e(c["repo"])
        answers = c["answers"]
        mark = answers[last]["mark"] if answers else "offline"
        html += f"""<details class="case" id="{key}" data-mark="{mark}" data-proj="{repo}" data-split="{c["split"]}"><summary>
        <small>{key} · {repo.split("/")[-1]} · {c["split"]}</small><b>{e(c["question"])}</b><em class="{mark}">{LABEL.get(mark, "仅检索")}</em></summary>
        <p><strong>核对要点　</strong>{e(c["rubric"])}</p>"""
        if answers:
            if answers[last]["mark"] != "U":
                html += f"<p><strong>复核记录　</strong>{e(c['note'])}</p>"
            for m in [last, "agent", "rag", *versions[:-1]]:
                d = answers[m]
                ev = d["coverage"]
                count = f" · 引用 {ev['cited']}/{ev['total']}" if ev else ""
                html += f"""<article><strong>{titles[m]}</strong>　<em class="{d["mark"]}">{LABEL[d["mark"]]}</em>
                <small>　{d["calls"]} 次 · {d["tokens"]:,} tokens{count}</small><p>{e(d["answer"] or d["message"])}</p>"""
                if d.get("steps"):
                    html += (
                        "<small>"
                        + e(" → ".join(s["tool"] + "(" + s["arg"][:24] + ")" for s in d["steps"]))
                        + "</small>"
                    )
                    for event in d.get("recoveries", []):
                        html += "<p>" + e(event["reason"] + event["action"]) + "</p>"
                html += "</article>"
        lines = []
        for i, t in enumerate(c["targets"]):
            path = e(t["path"])
            url = f"https://github.com/{repo}/blob/{c['sha']}/{path}#L{t['line']}"
            lines.append(
                [
                    f'<a href="{url}" rel="noopener" target="_blank">{path.split("/")[-1]} · {e(t["label"])}</a>',
                    c["ranks"]["enhanced"]["ranks"][i] or "—",
                    c["new"]["ranks"][i] or "—",
                    *[
                        (
                            "命中"
                            if answers[m].get("score")
                            and answers[m]["score"]["targets"][i]["cited"]
                            else "未命中"
                        )
                        if answers
                        else "—"
                        for m in ("agent", last)
                    ],
                ]
            )
        html += make_table("源码位置 旧排名 新排名 旧引用 新引用", lines) + "</details>"
    return html + tpl[tpl.index("</main>") :]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--versions", nargs="+", default=["run", "final", "release"])
    p.add_argument("--ranking", default="final-retrieval.json")
    a = p.parse_args()
    html = render(a.root, a.versions, a.ranking)
    (a.root / "adaptive.html").write_text(html, encoding="utf8")
