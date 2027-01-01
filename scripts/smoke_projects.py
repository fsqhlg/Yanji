"""Chromium regression over disposable Java snapshots, with no download or model."""

import os
import shutil
from contextlib import ExitStack
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from scripts.service import isolated_service
from tests.test_project_explorer import sample
from tests.test_project_paths import router
from yanji.projects.indexing import parser_for


def exercise():
    if not parser_for("Java"):
        raise SystemExit("Install requirements-projects.txt for Java parsing.")
    demo, receive = sample()
    ack = next(c["id"] for c in demo["chunks"] if c["name"] == "ack")
    compact, process = router()
    fixtures = [(demo, [receive, ack]), (compact, [process])]

    def seed(store):
        for data, refs in fixtures:
            data.update(
                model="合成样例",
                calls=0,
                tokens=0,
                seconds=0,
                trace=[],
                map=dict(
                    title="离线示例",
                    summary="手写导航",
                    read=[],
                    questions=[],
                    steps=[dict(ref=k, title=k, detail="合成代码") for k in refs],
                ),
            )
            store.store(data)

    with ExitStack() as stack:
        guards = [
            stack.enter_context(patch(key, side_effect=AssertionError("unexpected dispatch")))
            for key in (
                "yanji.projects.routes.download",
                "yanji.projects.engine.Reader.generate",
                "yanji.projects.deepseek.DeepSeekReader.generate",
            )
        ]
        origin = stack.enter_context(isolated_service(project_seed=seed))
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(
            executable_path=os.getenv("CHROME") or shutil.which("chromium")
        )
        stack.callback(browser.close)
        page = browser.new_page(locale="zh-CN", service_workers="block")
        page.set_default_timeout(7000)
        errors = []

        def restrict(route):
            req = route.request
            allowed = req.method == "GET" or (
                req.method == "POST"
                and req.url == origin + "/api/projects/" + demo["id"] + "/locate"
            )
            if not allowed or not req.url.startswith(origin + "/"):
                errors.append("unexpected request")
                route.abort()
            else:
                route.continue_()

        page.route("**/*", restrict)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(origin)
        page.locator("#projectsLink").click()
        expect(page.locator("#foot")).to_contain_text("未配置")
        page.locator("#library a").filter(has_text="demo").click()
        page.get_by_role("link", name="追踪调用链").click()
        expect(page.locator(".pathSteps b")).to_have_text(["receive()", "ack()"])
        page.locator(".lensTabs").get_by_text("分支推演").click()
        tabs = page.locator(".caseTabs [data-trace=case]")
        expect(tabs).to_have_count(4)
        for i, calls in enumerate(
            [["reject()"], ["send()", "ack()"], ["send()", "reject()", "ack()"], ["send()"]]
        ):
            tabs.nth(i).click()
            expect(page.locator(".outcomes .caseStmt .actions a")).to_have_text(calls)
        page.locator(".guard [data-arg='2-1']").click()
        expect(tabs.nth(2)).to_have_attribute("aria-pressed", "true")
        page.reload()
        expect(tabs.nth(2)).to_have_attribute("aria-pressed", "true")
        page.locator(".outcomes .caseStmt .lineJump").last.click()
        expect(page.locator("#modal .code .sel")).to_contain_text("ack();")
        expect(page.locator("#modal .code .sel i")).to_have_text("12")
        page.keyboard.press("Escape")
        page.locator(".lensTabs").get_by_text("源码检索").click()
        page.locator("#codeQuery").fill("acknowledge")
        page.locator("#lookup button").click()
        expect(
            page.locator("#results .searchHit").filter(has_text="queue.acknowledge").first
        ).to_be_visible()
        page.goto(f"{origin}/projects#{compact['id']}/trace/{process}/branches/0")
        expect(tabs).to_have_count(2)
        expect(page.locator(".traceNotes")).to_contain_text("无法唯一确认目标")
        for i, name in enumerate(("left.ack()", "right.ack()")):
            tabs.nth(i).click()
            expect(page.locator(".outcomes")).to_contain_text(name)
            expect(page.locator(".caseStmt .actions a")).to_have_count(0)
            expect(page.locator("[data-trace=quiz]")).to_have_count(0)
        expect(page.locator("#error")).to_be_hidden()
        assert not errors, errors
        for guard in guards:
            guard.assert_not_called()
        print(f"Chromium {browser.version} · 4 paths, reload, source, search, 2 ambiguous paths OK")


if __name__ == "__main__":
    exercise()
