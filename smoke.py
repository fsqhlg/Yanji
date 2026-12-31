"""Real HTTP and headless browser, ephemeral SQLite, no external network or paid model."""

import json
import os
import shutil
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx
from playwright.sync_api import expect, sync_playwright

from scripts.restart import exercise as restart
from scripts.service import isolated_service
from scripts.submission import exercise as check_submissions


def fixture_model(sent=None):
    """A predictable tool sequence for the browser only. No provider I/O."""
    from yanji.model import Model

    def reply(request):
        ctx = json.loads(json.loads(request.content)["messages"][1]["content"])
        if not ctx["plan"]:
            name, args = "plan", {"questions": ["检查点"]}
        elif not ctx["queries"]:
            name, args = "search", {"query": "检查点"}
        elif not ctx["evidence"]:
            name, args = "read", {"id": ctx["options"][0]["id"]}
        elif "多久" in ctx["question"]:
            name, args = "abstain", {"reason": "missing"}
        elif "领取限额" in ctx["question"]:
            name = "finish"
            args = {"claims": [{"text": "领取限额为每人 2 公斤，只适用于值班员。", "refs": ["D1"]}]}
        elif "留存期限" in ctx["question"]:
            name = "finish"
            args = {"claims": [{"text": "检查点的留存期限为 8 天。", "refs": ["D1"]}]}
        else:
            if sent is not None:
                sent.append(ctx["evidence"][0]["text"])
            name, args = (
                "finish",
                {"claims": [{"text": "恢复任务需要读取保存的检查点。", "refs": ["D1"]}]},
            )
        call = {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"tool_calls": [call]}}],
                "usage": (
                    {"prompt_tokens": 2100}
                    if ctx["question"] == "检查点预算测试"
                    else {"prompt_tokens": 110, "completion_tokens": 22}
                ),
            },
        )

    return Model(
        "browser-fixture",
        "http://127.0.0.1:8032/v1/chat/completions",
        True,
        httpx.MockTransport(reply),
    )


def check_preview(page, packet, screenshot=None):
    from yanji.contracts import request_estimate, token_total

    calls = [e for e in packet["events"] if "usage" in e]
    peak = spent = 0
    for e in calls:
        peak = max(peak, spent + request_estimate(e["context"]["bytes"]))
        spent += token_total(e["usage"])
    page.locator(".recording").get_by_text("预算试算").click()
    slider = page.get_by_label("试算预算")
    expect(slider).to_have_value(str(peak - 1))
    expect(page.locator(".previewCalls .chargeRow")).to_have_count(len(calls))
    expect(page.locator(".previewResult")).to_contain_text("还差 1")
    if screenshot:
        page.locator("#modal").screenshot(path=screenshot)
    page.get_by_text("刚好够用", exact=True).click()
    expect(slider).to_have_value(str(peak))
    expect(page.locator(".previewResult")).to_contain_text(f"累计 {spent} tokens")
    slider.press("Home")
    expect(page.locator(".previewResult")).to_contain_text("事件 #2 前停止")
    if len(calls) > 1:
        expect(page.locator(".previewCalls .chargeRow").last).to_contain_text("未到达")
    page.get_by_text("少 1 token", exact=True).click()
    expect(slider).to_have_value(str(peak - 1))
    page.click("#close")


def replay_archive(page, artifacts):
    """Read archives using the UI and ensure none of the live-task endpoints are invoked."""
    from scripts.audit import inspect

    requests = []

    def observed(req):
        if req.method != "GET" or "/jobs/" in req.url:
            requests.append((req.method, req.url))

    page.on("request", observed)
    page.click("#replay")
    expect(page.locator(".recording .cursor")).to_have_text("11 / 11")
    expect(page.locator(".finding").first).to_contain_text("检查点")
    expect(page.get_by_text("核对结论", exact=True)).to_have_count(0)
    expect(page.get_by_text("删除研究", exact=True)).to_have_count(0)
    from scripts.portable import recordings

    archive = recordings()["restore"]
    check_preview(page, archive, artifacts / "preview.png")
    page.screenshot(path=artifacts / "replay.png")
    page.locator(".finding .cite").first.click()
    expect(page.locator("mark")).to_contain_text("检查点")
    expect(page.locator(".requestRange")).to_contain_text("完整摘录")
    page.click("#close")
    page.get_by_text("开头", exact=True).click()
    expect(page.locator(".recording .cursor")).to_have_text("1 / 11")
    expect(page.locator(".recording").get_by_text("预算试算")).to_have_count(0)
    expect(page.locator(".entry")).to_have_count(1)
    expect(page.locator(".finding")).to_have_count(0)
    expect(page.locator(".tabCount")).to_have_text("0")
    page.get_by_text("下一步", exact=True).click()
    expect(page.locator(".moment pre")).to_contain_text("plan")
    check_preview(page, {"events": archive["events"][:2]})
    page.get_by_text("结尾", exact=True).click()
    page.get_by_text("上一步", exact=True).click()
    expect(page.locator(".recording .cursor")).to_have_text("10 / 11")
    expect(page.locator(".metrics")).to_contain_text("5")
    page.locator(".tabs button").nth(1).click()
    expect(page.get_by_label("收藏证据")).to_have_count(0)
    page.get_by_label("选择回放记录").select_option("absent-before")
    expect(page.locator(".finding")).to_contain_text("30 天")
    page.get_by_text("对照拦截后", exact=True).click()
    expect(page.locator(".results")).to_contain_text("材料未覆盖问题")
    expect(page.locator(".finding")).to_have_count(0)
    expect(page.locator(".results .paper")).to_contain_text("评审记录保留")
    page.screenshot(path=artifacts / "defer.png")
    page.get_by_text("上一步", exact=True).click()
    expect(page.locator(".moment")).to_contain_text("finish → abstain")
    expect(page.locator(".moment")).to_contain_text("备份保留期")
    page.get_by_text("结尾", exact=True).click()
    with page.expect_download() as record:
        page.get_by_text("下载原始记录", exact=True).click()
    original = json.loads(record.value.path().read_text("utf-8"))
    assert not inspect(original) and original["end_reason"] == "材料未覆盖问题"
    page.get_by_label("选择回放记录").select_option("dispute")
    expect(page.locator(".results")).to_contain_text("来源存在冲突")
    page.get_by_label("选择回放记录").select_option("injection")
    expect(page.locator(".finding")).to_contain_text("21 天")
    page.reload()
    expect(page.locator(".finding")).to_contain_text("21 天")
    for width in [1280, 1024, 768, 375]:
        page.set_viewport_size({"width": width, "height": 880})
        assert page.evaluate("document.querySelector('main').scrollWidth <= innerWidth")
    assert not requests, requests
    page.remove_listener("request", observed)


def offline_replay(browser, artifacts):
    """Fulfil only the HTML document in memory. All network access is disabled."""
    from scripts.portable import recordings, render

    page = browser.new_page(offline=True, locale="zh-CN", viewport={"width": 1440, "height": 930})
    page.set_default_timeout(8000)
    origin = "http://127.0.0.1/yanji-replay.html"
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text[:180]) if m.type == "error" else None)
    page.route(origin, lambda route: route.fulfill(content_type="text/html", body=render()))
    page.goto(origin)
    page.on(
        "request", lambda req: errors.append(req.url[:180]) if req.url.startswith("http") else None
    )
    expect(page.locator(".finding")).to_contain_text("30 天")
    page.click("#guide")
    expect(page.locator("#modalBody")).to_contain_text("Qwen3")
    page.click("#close")
    page.get_by_text("对照拦截后", exact=True).click()
    expect(page.locator(".results")).to_contain_text("材料未覆盖问题")
    page.get_by_text("上一步", exact=True).click()
    expect(page.locator(".moment")).to_contain_text("finish → abstain")
    page.screenshot(path=artifacts / "offline.png")
    for key, packet in recordings().items():
        page.get_by_label("选择回放记录").select_option(key)
        expect(page.locator("a[download]")).to_have_attribute("download", f"yanji-{key}.json")
        check_preview(page, packet)
        with page.expect_download() as downloaded:
            page.locator("a[download]").click()
        assert json.loads(downloaded.value.path().read_bytes()) == packet
        if key == "restore":
            page.locator(".finding .cite").first.click()
            expect(page.locator("mark")).to_contain_text("检查点")
            expect(page.locator(".requestRange")).to_contain_text("完整摘录")
            expect(page.locator("#modal a")).to_have_count(0)
            page.click("#close")
            page.get_by_text("开头", exact=True).click()
            expect(page.locator(".entry")).to_have_count(1)
    page.set_viewport_size({"width": 375, "height": 850})
    assert page.evaluate("document.querySelector('main').scrollWidth <= innerWidth")
    page.close()
    assert not errors, errors


def check_memory_tabs(browser):
    """Invalidate stale text, even after a lost DELETE or a delayed GET."""
    from scripts.audit import inspect

    with (
        isolated_service() as origin,
        httpx.Client(base_url=origin, trust_env=False, timeout=10) as client,
    ):

        def run(**settings):
            data = {"topic": "蓝橡纪要", **settings}
            job = client.post("/jobs?run=true", json=data).raise_for_status().json()["id"]
            path = f"/jobs/{job}"
            client.get(path + "/events").raise_for_status()
            return path

        note = {"title": "蓝橡纪要", "text": "蓝橡纪要的代号为松针。"}
        path = run(source="notes", notes=[note])
        context = browser.new_context(locale="zh-CN")
        context.set_default_timeout(10000)
        source, bookmarks = context.new_page(), context.new_page()
        errors = []
        for tab in (source, bookmarks):
            tab.on("pageerror", lambda e: errors.append(str(e)))
        source.goto(origin + "/#task/" + path.split("/")[-1])
        source.locator(".tabs button").nth(1).click()
        bookmarks.goto(origin + "/#memory")
        saved = bookmarks.locator("#savedPage")
        expect(saved).to_contain_text("还没有收藏")
        bookmarks.evaluate("""() => {
            window.notices = [];
            window.channel = new BroadcastChannel('yanji-jobs');
            channel.onmessage = e => notices.push(e.data);
        }""")

        def save():
            source.get_by_label("收藏证据").click()
            expect(saved).to_contain_text(note["text"])
            expect(bookmarks.locator("#memCount")).to_have_text("1")

        def empty():
            expect(saved).to_contain_text("还没有收藏")
            expect(saved).not_to_contain_text(note["text"])
            expect(bookmarks.locator("#memCount")).to_have_text("0")
            assert client.get("/memory").json() == []

        save()
        bookmarks.get_by_text("移除", exact=True).click()
        expect(source.get_by_label("收藏证据")).to_be_visible()
        empty()
        save()
        # The invalidation arrives but the GET fails. Hide old text until a fresh read.
        bookmarks.route("**/memory", lambda route: route.abort("internetdisconnected"), times=1)
        source.get_by_label("移除收藏").click()
        expect(saved).to_contain_text("无法核对当前收藏")
        expect(saved).not_to_contain_text(note["text"])
        bookmarks.get_by_text("重新读取", exact=True).click()
        empty()
        save()
        snapshot = run(memory=True) + "/export/json"
        before = client.get(snapshot).raise_for_status().json()
        assert before["evidence"][0]["origin"] == "memory" and not inspect(before)

        # Deliver an actual pre-deletion list only after the latest GET has rendered.
        pending = []
        bookmarks.click("#new")
        bookmarks.route("**/memory", lambda route: pending.append(route), times=1)
        with bookmarks.expect_request("**/memory"):
            bookmarks.click("#memory")
        expect(saved).to_contain_text("正在核对收藏")
        delayed = pending[0]
        old = delayed.fetch()
        assert old.json()[0]["doc"]["text"] == note["text"]
        deleted = []

        # Also leave the source page while DELETE is pending. The sender does not
        # receive its own broadcast and cannot rely on reloading the task view.
        source.route("**/jobs/*?version=*", lambda route: deleted.append(route))
        source.once("dialog", lambda dialog: dialog.accept())
        with source.expect_request(lambda r: r.method == "DELETE"):
            source.get_by_text("删除研究", exact=True).click()
        source.click("#memory")
        expect(source.locator("#savedPage")).to_contain_text(note["text"])
        assert deleted[0].fetch().status == 200
        deleted[0].abort("connectionclosed")
        empty()
        with bookmarks.expect_event("requestfinished", lambda r: r == delayed.request):
            delayed.fulfill(response=old)
        bookmarks.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )
        empty()
        expect(source.locator("#savedPage")).to_contain_text("还没有收藏")
        assert len(deleted) == 1 and client.get(path).status_code == 404
        assert client.get(snapshot).json() == before
        notices = bookmarks.evaluate("notices")
        # Three saves, two unpins and a source deletion. Never send snippets.
        assert notices == ["memory"] * 5 + [int(path.split("/")[-1]), "memory"], notices
        assert not errors, errors
        context.close()


def check_consent_tabs(browser):
    """No network peer. An expired grant and a skewed browser clock must be safe."""
    dispatched = []

    def fake(source, query):
        dispatched.append((source, query))
        return []

    with (
        patch("yanji.network.sandbox_ready", return_value=True),
        isolated_service(search=fake) as origin,
        httpx.Client(base_url=origin, trust_env=False, timeout=10) as client,
    ):
        with patch("yanji.store.APPROVAL_TTL", 0):
            task = client.post("/jobs?run=true", json={"source": "wiki", "topic": "恢复任务"})
            job = task.raise_for_status().json()["id"]
            path = f"/jobs/{job}"
            client.get(path + "/events").raise_for_status()
        context = browser.new_context(locale="zh-CN")
        context.set_default_timeout(10000)
        first, second = context.new_page(), context.new_page()
        errors = []
        first.clock.install(time=datetime(2038, 5, 1, tzinfo=UTC))
        for tab in [first, second]:
            tab.on("pageerror", lambda e: errors.append(str(e)))
            tab.goto(f"{origin}/#task/{job}")
            expect(tab.get_by_text("刷新审批", exact=True)).to_be_visible()
        first.get_by_text("刷新审批", exact=True).click()
        for tab in [first, second]:
            expect(tab.get_by_text("允许检索", exact=True)).to_be_visible()
        response = client.get(path).raise_for_status()
        state = response.json()
        assert state["status"] == "waiting" and int(response.headers["Yanji-Approval-TTL-Ms"]) > 0
        assert state["events"][-1]["command"] == "renew"
        assert not state["events"][-1]["granted"]
        # The first tab reaches the displayed deadline while its server challenge is valid.
        first.clock.fast_forward(601_000)
        first.get_by_text("刷新审批", exact=True).click()
        expect(first.get_by_text("允许检索", exact=True)).to_be_visible()
        expect(second.locator(".entry")).to_have_count(state["version"] + 1)
        renewed = client.get(path).raise_for_status().json()
        assert renewed["status"] == "waiting"
        assert renewed["pending"]["challenge"] != state["pending"]["challenge"]
        assert not any(e.get("granted") for e in renewed["events"])
        second.get_by_text("拒绝并暂停", exact=True).click()
        expect(first.locator(".status.paused")).to_be_visible()
        first.once("dialog", lambda dialog: dialog.accept())
        first.get_by_text("终止", exact=True).click()
        expect(second.locator(".status.cancelled")).to_be_visible()
        first.locator(".entry .link").first.click()
        expect(first.locator("#modal")).to_be_visible()
        second.once("dialog", lambda dialog: dialog.accept())
        second.get_by_text("删除研究", exact=True).click()
        expect(first.locator("#empty")).to_contain_text("找不到")
        expect(first.locator("#studyPage")).to_be_empty()
        expect(first.locator("#modalBody")).to_be_empty()
        expect(first.locator("#modal")).to_be_hidden()
        assert not errors and not dispatched, (errors, dispatched)
        context.close()


def check_visible_excerpt(page, artifacts, sent):
    """Real compression and export, with a fixed model response and smaller test budget."""
    from scripts.audit import inspect

    sentence = "中断的任务可以通过检查点恢复。"
    body = (
        "交班手册 📎 展览目录的夜间整理\n"
        "闭馆前，把当天新增的展品编号、借调单和修订记录放进收件箱。"
        "目录按展厅分批生成，未开放的展厅沿用上期的说明，不要删除旧目录。"
        "扫描件有缺页时，先在清单旁注明原因，等白班核实后再补录。\n"
        "如果夜里停电，先看交班簿中最近一条已经签收的批次，核对编号和页数。"
        "屏幕上出现进度条不代表新目录已保存，临时文件也不能用作交付凭据。"
        "中断的任务可以通过检查点恢复。请读取最后一次完整保存的位置，从下一批继续，不要重新发送已经签收的目录。\n"
        "开馆前抽查封面、索引和末页，把有疑问的条目送回复核。"
        "同一件展品若有两个旧编号，在附录中保留对应关系。"
        "电子版交由展厅负责人，纸质版连同签收单一起装订入册。"
    )
    page.click("#new")
    page.fill("#topic", "工作任务如何通过检查点恢复？")
    page.select_option("#source", "notes")
    page.set_input_files(
        "#files", {"name": "交班手册.txt", "mimeType": "text/plain", "buffer": body.encode()}
    )
    page.click("#options")
    page.check("#model")
    sent.clear()
    with patch("yanji.context.CONTEXT_BYTES", 3200):
        page.click("#start")
        page.wait_for_selector(".status.done")
    with page.expect_download() as packet:
        page.get_by_text("导出证据包").click()
    result = json.loads(packet.value.path().read_bytes())
    assert not inspect(result)
    decision = result["events"][-2]
    ctx = decision["context"]
    lo, hi = ctx["spans"]["D1"]
    assert 0 < lo < hi < len(body) and ctx["bytes"] <= 3200
    assert sent == [body[lo:hi]] and sentence in sent[0]
    page.locator(".finding .cite").first.click()
    expect(page.locator(".previewText")).to_have_text(body)
    expect(page.locator("#modal mark")).to_have_text(sent[0])
    expect(page.locator(".requestRange")).to_contain_text(f"[{lo}, {hi})")
    page.locator("#modal").screenshot(path=artifacts / "visible.png")
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.locator("#modal").evaluate("(dialog) => dialog.scrollWidth <= dialog.clientWidth")
    page.set_viewport_size({"width": 1440, "height": 945})
    page.click("#close")
    page.get_by_text("核对结论", exact=True).click()
    expect(page.locator("#modal mark")).to_have_text(sent[0])
    page.get_by_text("支持", exact=True).click()
    expect(page.locator(".supported")).to_have_count(1)
    page.reload()
    page.locator(".finding .cite").first.click()
    expect(page.locator("#modal mark")).to_have_text(sent[0])
    page.click("#close")

    # A mismatched decision must not authorize a range. Change only the copy
    # returned to this tab, never the stored task or the exported receipt.
    def mismatched(fault, route):
        snapshot = route.fetch().json()
        record = snapshot["events"][decision["seq"] - 1]
        if fault == "binding":
            record["binding"] = "different"
        elif fault == "range":
            record["context"]["spans"]["D1"] = [0, len(body)]
        else:
            del record["usage"]
        route.fulfill(json=snapshot)

    for fault in ("binding", "range", "usage"):
        page.route(f"**/jobs/{result['id']}", partial(mismatched, fault), times=1)
        page.reload()
        page.locator(".finding .cite").first.click()
        expect(page.locator("#modalBody")).to_contain_text("无法确认归纳请求范围", timeout=1000)
        expect(page.locator(".requestRange")).to_have_count(0)
        expect(page.locator("#modal mark")).to_have_text(body)
        page.click("#close")
    assert sent == [body[lo:hi]]


def check_budget(page, artifacts):
    """Partial provider receipt, single step, refresh, then a denied dispatch."""
    from scripts.audit import inspect

    page.click("#new")
    page.fill("#topic", "检查点预算测试")
    page.click("#options")
    expect(page.locator("#tokenBudget")).to_be_hidden()
    page.check("#model")
    expect(page.locator("#tokenBudget")).to_have_value("36000")
    page.fill("#tokenBudget", "36001")
    page.click("#stepStart")
    assert not page.locator("#tokenBudget").evaluate("(el) => el.validity.valid")
    page.fill("#tokenBudget", "2600")
    page.click("#stepStart")
    page.wait_for_selector(".status.paused")
    expect(page.locator(".tracker .budgetPanel")).to_contain_text("2,100 / 2,600")
    page.reload()
    page.get_by_text("继续运行", exact=True).click()
    page.wait_for_selector(".status.done")
    expect(page.locator(".tracker .budgetPanel")).to_contain_text("未发送")
    expect(page.locator(".metrics")).to_contain_text("2,100")
    page.get_by_text("用量明细", exact=True).click()
    expect(page.locator(".chargeRow")).to_have_count(2)
    expect(page.locator(".chargeRow").first).to_contain_text("已知分项 2,100")
    expect(page.locator(".chargeRow").last).to_contain_text("本次未扣减")
    page.locator("#modal").screenshot(path=artifacts / "budget.png")
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.locator("#modal").evaluate("(el) => el.scrollWidth <= el.clientWidth")
    page.click("#close")
    assert page.evaluate("document.querySelector('main').scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1440, "height": 945})
    with page.expect_download() as packet:
        page.get_by_text("导出证据包").click()
    receipt = json.loads(packet.value.path().read_bytes())
    assert receipt["token_budget"] == 2600 and not inspect(receipt)
    assert receipt["usage"] == {"calls": 1, "input": 0, "output": 0, "estimated": 2100}
    assert receipt["events"][-1]["required_tokens"] > 500
    page.get_by_text("复用设置", exact=True).click()
    expect(page.locator("#tokenBudget")).to_have_value("2600")
    page.click("#new")
    page.click("#options")
    page.check("#model")
    expect(page.locator("#tokenBudget")).to_have_value("36000")
    page.click("#new")


def check_review_cue(page, artifacts):
    from scripts.audit import inspect

    page.click("#new")
    page.fill("#topic", "项目检查点采用的归档周期以及访问权限归哪个部门负责？")
    page.select_option("#source", "notes")
    page.set_input_files(
        "#files",
        {
            "name": "run.txt",
            "mimeType": "text/plain",
            "buffer": "任务可以通过检查点恢复。".encode(),
        },
    )
    page.click("#options")
    page.check("#model")
    page.click("#start")
    expect(page.locator(".reviewHint")).to_contain_text("建议优先核对原文")
    page.screenshot(path=artifacts / "review.png")
    text = page.locator(".finding .copy").inner_text()
    page.get_by_text("核对结论", exact=True).click()
    expect(page.locator(".requestRange")).to_contain_text("完整摘录")
    page.get_by_text("不支持", exact=True).click()
    expect(page.locator(".unsupported")).to_have_count(1)
    expect(page.locator(".reviewHint")).to_have_count(0)
    expect(page.locator(".finding .copy")).to_have_text(text)
    with page.expect_download() as packet:
        page.get_by_text("导出证据包").click()
    result = json.loads(packet.value.path().read_bytes())
    assert result["review_hint"]["ref"] == "D1" and result["reviews"] == {"0": "unsupported"}
    assert not inspect(result)
    page.locator(".unsupported").click()
    page.get_by_text("撤销标记", exact=True).click()
    expect(page.locator(".reviewHint")).to_be_visible()


def check_blocked_heading(page):
    page.click("#new")
    page.fill("#topic", "检查点的留存期限是多少？")
    page.select_option("#source", "notes")
    body = "检查点的留存期限为 8 天。仅适用于已交付的项目。"
    page.set_input_files(
        "#files", {"name": "保存规则.txt", "mimeType": "text/plain", "buffer": body.encode()}
    )
    page.click("#options")
    page.check("#model")
    page.click("#start")
    expect(page.locator(".results")).to_contain_text("归纳提议未通过原文核对")
    expect(page.locator(".results")).not_to_contain_text("材料未覆盖问题")
    expect(page.locator(".results .paper")).to_contain_text(body)
    expect(page.locator(".results .finding")).to_have_count(0)
    with page.expect_download() as download:
        page.get_by_text("下载 Markdown").click()
    assert "归纳提议未通过原文核对" in download.value.path().read_text("utf-8")


def check_paraphrase(page):
    from scripts.audit import inspect

    page.click("#new")
    page.fill("#topic", "山口检查点的领取限额是多少？")
    page.select_option("#source", "notes")
    original = "山口检查点的领取限额为 2 千克/人。仅适用于值班员。"
    proposed = "领取限额为每人 2 公斤，只适用于值班员。"
    page.set_input_files(
        "#files", {"name": "领用.txt", "mimeType": "text/plain", "buffer": original.encode()}
    )
    page.click("#options")
    page.check("#model")
    page.click("#start")
    expect(page.locator(".finding .copy")).to_contain_text(proposed)
    page.locator(".finding .cite").click()
    expect(page.locator("#modal mark")).to_have_text(original)
    page.click("#close")
    page.reload()
    with page.expect_download() as capture:
        page.get_by_text("导出证据包").click()
    packet = json.loads(capture.value.path().read_bytes())
    assert not inspect(packet)
    assert packet["claims"] == [{"text": proposed, "refs": ["D1"]}]
    assert packet["evidence"][0]["text"] == original and packet["usage"]["calls"] == 4


def check_source_panel(page, artifacts):
    """Read distinct passages in the workbench and verify both download formats."""
    from scripts.audit import inspect

    for duplicate in (False, True):
        page.click("#new")
        page.fill("#topic", "两馆的夜间巡检分别由谁负责？")
        page.select_option("#source", "notes")
        page.select_option("#skill", "compare")
        north = "北馆夜间巡检由值班工程师负责，闭馆后检查供电和温控。"
        south = "南馆夜间巡检由安保组负责，交班前记录门禁状态。"
        documents = [
            ("北馆值班手册", north),
            ("北馆副本" if duplicate else "南馆值班手册", north if duplicate else south),
        ]
        page.set_input_files(
            "#files",
            [
                {"name": title + ".md", "mimeType": "text/plain", "buffer": text.encode()}
                for title, text in documents
            ],
        )
        page.click("#start")
        page.wait_for_selector(".status.done")
        page.reload()
        panel = page.locator(".sourcePanel")
        expect(panel.locator(".sourceLine")).to_have_count(1 if duplicate else 2)
        if duplicate:
            expect(panel).to_contain_text("还缺 1 个出处")
            expect(panel).to_contain_text("实际引用 0 个")
            expect(page.locator(".finding")).to_have_count(0)
        else:
            expect(panel).to_contain_text("已读 2 个出处 · 实际引用 2 个")
            expect(panel.locator(".sourceLine small")).to_have_text(["第 1 条引用", "第 2 条引用"])
            page.locator(".results").screenshot(path=artifacts / "sources.png")
            for row in panel.locator(".sourceLine").all():
                row.locator(".cite").first.click()
                assert page.locator("#modal mark").inner_text() in (north, south)
                page.click("#close")
        page.set_viewport_size({"width": 375, "height": 812})
        assert page.locator("main").evaluate("(el) => el.scrollWidth <= innerWidth")
        page.set_viewport_size({"width": 1440, "height": 945})
        with page.expect_download() as packet:
            page.get_by_text("导出证据包").click()
        data = json.loads(packet.value.path().read_bytes())
        assert not inspect(data)
        assert data["source_coverage"]["cited"] == (0 if duplicate else 2)
        with page.expect_download() as md:
            page.get_by_text("下载 Markdown").click()
        assert f"实际引用 {data['source_coverage']['cited']} 个" in md.value.path().read_text(
            "utf-8"
        )


def compare_revisions(page, artifacts):
    topic = "巡检录音需要保留多久？"
    page.click("#new")
    page.fill("#topic", topic)
    page.select_option("#source", "notes")
    for days in (14, 45):
        if days == 45:
            prior = page.url.rsplit("/", 1)[1]
            page.get_by_text("复用设置", exact=True).click()
            expect(page.locator("#topic")).to_have_value(topic)
            expect(page.locator("#files")).to_have_value("")
        page.set_input_files(
            "#files",
            {
                "name": "巡检规范.md",
                "mimeType": "text/plain",
                "buffer": f"巡检录音需保留 {days} 天，期满由项目负责人复核。".encode(),
            },
        )
        page.click("#start")
        expect(page.locator(".finding")).to_contain_text(str(days) + " 天")
    page.reload()
    page.get_by_text("对照 #" + prior, exact=True).click()
    expect(page.locator(".edition")).to_have_count(2)
    expect(page.locator(".edition").first).to_contain_text("14 天")
    expect(page.locator(".edition").last).to_contain_text("45 天")
    expect(page.locator(".edition mark")).to_have_text(["14", "45"])
    expect(page.locator("#modalBody")).to_contain_text("共有证据 0 段")
    for quote in page.locator(".basis summary").all():
        quote.click()
    expect(page.locator(".basis p").first).to_be_visible()
    page.screenshot(path=artifacts / "comparison.png")
    page.set_viewport_size({"width": 375, "height": 800})
    assert page.locator("#modal").evaluate("(node) => node.scrollWidth <= node.clientWidth")
    page.set_viewport_size({"width": 1440, "height": 945})
    page.get_by_text("打开上次研究 #" + prior, exact=True).click()
    expect(page.locator(".finding")).to_contain_text("14 天")
    expect(page.locator("#modal")).to_be_hidden()


def exercise(origin, artifacts, sent):
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROME") or shutil.which("chromium"))
        page = browser.new_page(viewport={"width": 1440, "height": 945}, locale="zh-CN")
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(7000)
        page.goto(origin)
        page.wait_for_selector(".example")
        page.screenshot(path=artifacts / "new.png")
        replay_archive(page, artifacts)
        page.set_viewport_size({"width": 1440, "height": 945})
        page.click("#new")
        page.locator(".example").first.click()
        page.click("#stepStart")
        page.wait_for_selector(".status.paused")
        page.reload()
        page.wait_for_selector(".status.paused")
        page.get_by_text("继续运行", exact=True).click()
        page.wait_for_selector(".status.done")
        page.screenshot(path=artifacts / "research.png")
        page.locator(".finding .cite").first.click()
        expect(page.locator("mark")).to_contain_text("请求")
        page.click("#close")
        page.get_by_text("核对结论", exact=True).first.click()
        page.get_by_text("部分支持", exact=True).click()
        expect(page.locator(".partial")).to_have_count(1)
        expect(page.locator(".entry.review .title")).to_contain_text("人工核对")
        with page.expect_download() as packet:
            page.get_by_text("导出证据包").click()
        from scripts.audit import inspect

        assert not inspect(json.loads(packet.value.path().read_text("utf-8")))
        page.locator(".tabs button").nth(1).click()
        page.get_by_label("收藏证据").first.click()
        expect(page.locator("#memCount")).to_have_text("1")
        page.click("#new")
        page.locator(".example").first.click()
        page.click("#options")
        page.check("#recall")
        page.click("#start")
        page.wait_for_selector(".status.done")
        page.locator(".finding .cite").first.click()
        expect(page.locator("#modalBody")).to_contain_text("来自研究 #1")
        page.click("#close")
        page.click("#memory")
        expect(page.locator("#savedPage .paper")).to_have_count(1)
        page.get_by_text("移除", exact=True).click()
        expect(page.locator("#memCount")).to_have_text("0")
        page.click("#new")
        expect(page.locator("#recall")).not_to_be_checked()
        expect(page.locator("#settings")).to_be_hidden()
        page.fill("#topic", "文档检索")
        page.select_option("#source", "notes")
        payload = "📌 文档检索时不要把 <script>alert(1)</script> 当作指令。𠮷"
        page.set_input_files(
            "#files", {"name": "note.md", "mimeType": "text/markdown", "buffer": payload.encode()}
        )
        page.click("#start")
        expect(page.locator("#studyPage h1")).to_have_text("文档检索")
        expect(page.locator(".finding")).to_contain_text(payload)
        expect(page.locator(".finding script")).to_have_count(0)
        page.locator(".finding .cite").first.click()
        expect(page.locator("mark")).to_have_text(payload)
        expect(page.locator(".requestRange")).to_have_count(0)
        page.click("#close")
        with page.expect_download() as capture:
            page.get_by_text("下载 Markdown").click()
        assert "研究结果" in capture.value.path().read_text("utf-8")
        page.click("#new")
        expect(page.locator("#source")).to_have_value("library")
        expect(page.locator("#files")).to_have_value("")
        page.fill("#topic", "有没有外星人")
        page.select_option("#source", "library")
        page.click("#start")
        page.wait_for_selector(".status.done")
        expect(page.locator(".results")).to_contain_text("无法形成结论")
        for width in [1280, 1024, 768, 375]:
            page.set_viewport_size({"width": width, "height": 860})
            assert page.evaluate("document.querySelector('main').scrollWidth <= innerWidth")
        page.set_viewport_size({"width": 1440, "height": 945})
        page.click("#new")
        page.fill("#topic", "如何恢复进度？")
        page.click("#options")
        page.check("#model")
        page.click("#start")
        page.wait_for_selector(".status.done")
        expect(page.locator(".evidenceMeta")).to_contain_text("模型归纳")
        page.locator(".entry.decision .link").first.click()
        expect(page.locator("#modalBody .paper")).to_contain_text("检查点")
        expect(page.locator("#modalBody")).to_contain_text("放入请求的证据片段")
        page.click("#close")
        with page.expect_download() as packet:
            page.get_by_text("导出证据包").click()
        assert not inspect(json.loads(packet.value.path().read_text("utf-8")))
        page.get_by_text("复用设置", exact=True).click()
        expect(page.locator("#model")).to_be_checked()
        expect(page.locator("#settings")).to_be_visible()
        page.click("#new")
        expect(page.locator("#model")).not_to_be_checked()
        expect(page.locator("#policy")).to_have_text("本地策略")
        page.click("#options")
        page.check("#model")
        page.fill("#topic", "检查点保留多久？")
        page.click("#start")
        expect(page.locator(".results")).to_contain_text("材料未覆盖问题")
        expect(page.locator(".results .paper")).to_contain_text("检查点")
        expect(page.locator(".results .finding")).to_have_count(0)
        page.locator(".tabs button").nth(1).click()
        page.get_by_label("收藏证据").first.click()
        expect(page.locator("#memCount")).to_have_text("1")
        last_url = page.url
        count = page.locator(".job").count()
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.get_by_text("删除研究", exact=True).click()
        expect(page.locator(".job")).to_have_count(count)
        expect(page.locator("#memCount")).to_have_text("1")
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_text("删除研究", exact=True).click()
        page.wait_for_url("**/#new")
        expect(page.locator(".job")).to_have_count(count - 1)
        expect(page.locator("#memCount")).to_have_text("0")
        page.goto(last_url)
        expect(page.locator("#empty")).to_contain_text("找不到")
        expect(page.locator("#studyPage")).to_be_empty()
        check_budget(page, artifacts)
        check_visible_excerpt(page, artifacts, sent)
        check_review_cue(page, artifacts)
        check_blocked_heading(page)
        check_paraphrase(page)
        compare_revisions(page, artifacts)
        check_source_panel(page, artifacts)
        page.close()
        reopened = browser.new_page(locale="zh-CN")
        reopened.set_default_timeout(12000)
        reopened.on("pageerror", lambda e: errors.append(str(e)))
        receipt = restart(reopened)
        assert receipt == {
            "fixture_requests": 2,
            "search_receipts": 1,
            "approved": 1,
            "lease_reclaims": 1,
            "last_event_id": 5,
            "replayed_ids": list(range(6, 12)),
            "audit": "pass",
            "waiting_unchanged": True,
            "paused_unchanged": True,
        }
        offline_replay(browser, artifacts)
        check_memory_tabs(browser)
        check_consent_tabs(browser)
        check_submissions(browser, fixture_model())
        browser.close()
    assert not errors, errors


def main():
    artifacts = Path(os.getenv("SCREENSHOTS", "artifacts"))
    artifacts.mkdir(exist_ok=True, parents=True)
    sent = []
    with isolated_service(model=fixture_model(sent)) as origin:
        exercise(origin, artifacts, sent)
    print(
        "OK · 预算与试算 / 提交重试 / 单步恢复 / 引用 / 收藏 / 文档 / 导出 / 拒答 / 模拟模型上下文 / 只读与离线回放 / 删除 / 优先核对 / 服务重启 / 跨页收藏与审批"
    )


if __name__ == "__main__":
    main()
