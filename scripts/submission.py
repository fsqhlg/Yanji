"""Drop responses after real commits. Loopback Uvicorn, temporary DB and mock provider."""

import json
import os
import shutil

import httpx
from playwright.sync_api import Error, expect, sync_playwright

from scripts.service import isolated_service

CASES = (
    "retry_in_place",
    "retry_reload",
    "step_reload",
    "control_gap",
    "new",
    "invalid_receipt",
    "changed",
    "storage_blocked",
    "never_sent",
)


def scenario(page, client, origin, case):
    single = case in ("step_reload", "control_gap")
    keys, controls, submitted, conflicts = [], [], [], []
    topic = "检查点重试 " + case

    def intercept(route):
        req = route.request
        if req.method == "POST" and req.url.startswith(origin + "/jobs?"):
            keys.append(req.headers["idempotency-key"])
            if len(keys) == 1 and case == "never_sent":
                return route.abort("internetdisconnected")
            response = route.fetch()
            if response.status == 409:
                conflicts.append(response.status)
                return route.fulfill(response=response)
            assert response.status == 201, response.status
            submitted.append(response.json()["id"])
            if len(keys) == 1 and case != "control_gap":
                if case == "invalid_receipt":
                    return route.fulfill(status=201, json={"id": "1"})
                return route.abort("connectionclosed")
            return route.fulfill(response=response)
        if req.method == "POST" and req.url.endswith("/control"):
            controls.append(req.url)
            if case == "control_gap":
                return route.abort("internetdisconnected")
        route.continue_()

    def fill():
        page.wait_for_selector(".example")
        page.fill("#topic", topic)
        page.select_option("#source", "notes")
        page.set_input_files(
            "#files",
            {
                "name": "demo.txt",
                "mimeType": "text/plain",
                "buffer": "测试文档包含检查点。".encode(),
            },
        )
        page.click("#options")
        page.check("#model")

    def settle(job):
        path = "/jobs/" + str(job)
        client.get(path + "/events").raise_for_status()
        return client.get(path).raise_for_status().json()

    def storage():
        return page.evaluate("() => [Object.values(sessionStorage), Object.values(localStorage)]")

    page.route("**/jobs**", intercept)
    if case == "storage_blocked":
        page.add_init_script(
            "Object.defineProperty(window,'sessionStorage',{get(){throw Error()}})"
        )
    page.goto(origin)
    fill()
    button = "#stepStart" if single else "#start"
    page.click(button)
    if case != "control_gap":
        page.wait_for_selector("#notice.bad")
        if submitted:
            settle(submitted[0])
        expect(page.locator("#pendingCreate")).to_be_visible()
        if case != "storage_blocked":
            assert storage() == [[keys[0]], []]
        else:
            expect(page.locator("#retryMessage")).to_contain_text("无法保存")
        if case not in ("retry_in_place", "storage_blocked"):
            page.context.set_offline(True)
            try:
                page.reload()
            except Error as exc:
                assert "ERR_INTERNET_DISCONNECTED" in str(exc), str(exc)
            else:
                raise AssertionError("Expected reload to fail offline")
            finally:
                page.context.set_offline(False)
            page.goto(origin)
            page.wait_for_selector(".example")
            expect(page.locator("#pendingCreate")).to_be_visible()
            assert storage() == [[keys[0]], []] and len(keys) == 1
            if case == "new":
                page.once("dialog", lambda dialog: dialog.accept())
                page.click("#new")
                assert storage() == [[], []]
            fill()
        if case == "changed":
            page.fill("#topic", topic + " 改")
            with page.expect_response(lambda r: r.status == 409):
                page.click(button)
            page.fill("#topic", topic)
            with page.expect_response(lambda r: r.status == 409):
                page.click("#stepStart")
            page.once("dialog", lambda dialog: dialog.dismiss())
            page.click("#new")
            assert storage() == [[keys[0]], []]
        page.click(button)
    page.wait_for_url("**/#task/*")
    page.wait_for_selector(".status.paused" if single else ".status.done")
    if case != "storage_blocked":
        assert storage() == [[], []]
    rows = [settle(i) for i in sorted(set(submitted))]
    ids = {r["id"] for r in client.get("/jobs").json() if r["topic"] == topic}
    assert ids == set(submitted) and page.url.endswith("/#task/" + str(submitted[-1]))
    result = {
        "jobs": len(rows),
        "create_posts": len(keys),
        "distinct_keys": len(set(keys)),
        "control_posts": len(controls),
        "conflicts": len(conflicts),
        "steps": [r["step"] for r in rows],
        "calls": sum(r["usage"]["calls"] for r in rows),
        "input": sum(r["usage"]["input"] for r in rows),
        "output": sum(r["usage"]["output"] for r in rows),
    }
    count = 2 if case == "new" else 1
    assert len(ids) == len(set(keys)) == count and not controls, (case, result)
    assert len(conflicts) == (2 if case == "changed" else 0)
    assert result["steps"] == [1 if single else 4] * count
    assert result["calls"] == sum(result["steps"])
    assert result["input"] == 110 * result["calls"] and result["output"] == 22 * result["calls"]
    return result


def exercise(browser, model):
    errors, results = [], {}
    with (
        isolated_service(model=model) as origin,
        httpx.Client(base_url=origin, timeout=15, trust_env=False) as client,
    ):
        for case in CASES:
            page = browser.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            results[case] = scenario(page, client, origin, case)
            page.close()
    assert not errors, errors
    return results


if __name__ == "__main__":
    from smoke import fixture_model

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROME") or shutil.which("chromium"))
        print(json.dumps(exercise(browser, fixture_model()), indent=2))
        browser.close()
