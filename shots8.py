# -*- coding: utf-8 -*-
"""实验8真实浏览器截图：正常、等待、保存、取消、超时降级、刷新恢复、重复提交、输入校验。"""
import json
import re
import sqlite3
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8024"
DB = Path(__file__).resolve().parent / "smartnote.db"
OUT = Path(r"c:\Users\25583\Desktop\trea\6ab9c8378ab6923b317100cc\figs8")
OUT.mkdir(exist_ok=True)
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
checks = []
console_errors = []


def note(title, value):
    checks.append({"check": title, "value": value})
    print(f"[check] {title}: {value}", flush=True)


def clip_sections(page, indexes, path, title_selector=None):
    """把指定区段临时包进一个容器后按元素截图，避免超出视口的裁剪问题。"""
    page.evaluate(
        """([indexes, titleSelector]) => {
            const secs = [...document.querySelectorAll('#aiBody .sec')];
            const first = titleSelector ? document.querySelector(titleSelector) : secs[indexes[0]];
            const last = secs[indexes[1]];
            const wrap = document.createElement('div');
            wrap.id = 'shotwrap';
            wrap.style.cssText = 'background:#fff;padding:10px 8px;';
            first.parentNode.insertBefore(wrap, first);
            const nodes = [];
            let node = first;
            while (node) {
                nodes.push(node);
                if (node === last) break;
                node = node.nextElementSibling;
            }
            nodes.forEach(n => wrap.appendChild(n));
        }""",
        [indexes, title_selector],
    )
    page.locator("#shotwrap").screenshot(path=str(path))
    page.evaluate(
        """() => {
            const wrap = document.getElementById('shotwrap');
            while (wrap.firstChild) wrap.parentNode.insertBefore(wrap.firstChild, wrap);
            wrap.remove();
        }"""
    )


def main():
    conn = sqlite3.connect(DB)
    conn.execute("DELETE FROM review_packs")
    conn.execute("DELETE FROM ai_tasks")
    conn.commit()
    conn.close()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=EDGE, headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 1000}, device_scale_factor=2)
        page = context.new_page()
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(str(e)))

        # 图8-1 笔记列表入口
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_selector(".card")
        page.screenshot(path=str(OUT / "fig8_1_list.png"))
        note("列表卡片数", page.locator(".card").count())

        # 图8-2 生成前空状态
        page.goto(BASE + "/detail?id=1", wait_until="networkidle")
        page.wait_for_selector("#ai .state")
        page.wait_for_timeout(400)
        page.locator("#ai").screenshot(path=str(OUT / "fig8_2_empty.png"))

        # 图8-3 处理中（真实模型）
        page.click("#genBtn")
        page.wait_for_selector("#proc", timeout=15000)
        page.wait_for_timeout(500)
        page.locator("#ai").screenshot(path=str(OUT / "fig8_3_processing.png"))
        note("处理中提示", page.locator("#proc").inner_text().replace("\n", " ")[:90])

        # 图8-4/8-5 生成成功
        page.wait_for_selector(".pack-title", timeout=120000)
        page.wait_for_timeout(600)
        meta = page.locator(".pack-title span").inner_text()
        note("成功任务元信息", meta)
        clip_sections(page, [0, 1], OUT / "fig8_4_summary_terms.png", title_selector=".pack-title")
        clip_sections(page, [2, 3], OUT / "fig8_5_cards_evidence.png")
        note("摘要条数", page.locator("#aiBody .sec").nth(0).locator(".item").count())
        note("卡片数量", page.locator("#aiBody .cardq").count())

        # 图8-6 证据定位
        page.locator(".chip").first.click()
        page.wait_for_timeout(500)
        page.locator(".evbox").screenshot(path=str(OUT / "fig8_6_evidence_hl.png"))
        note("高亮证据片段数", page.locator(".evline.hl").count())

        # 图8-7 编辑复习包
        page.click("button[onclick=\"startEditPack()\"]")
        page.wait_for_selector("#es-0")
        page.fill("#es-0", page.input_value("#es-0") + "（人工核对：连接可靠）")
        page.wait_for_timeout(300)
        page.locator("#ai").screenshot(path=str(OUT / "fig8_7_edit.png"))

        # 图8-8 保存后人工编辑标记
        page.click("button[onclick=\"saveEditedPack()\"]")
        page.wait_for_selector("#ok", state="visible", timeout=15000)
        page.wait_for_timeout(700)
        badge = page.locator("h4 .tag").first.inner_text()
        note("保存后来源标记", badge)
        page.evaluate("document.querySelector('#ai').scrollIntoView({block:'start'})")
        page.wait_for_timeout(300)
        page.screenshot(path=str(OUT / "fig8_8_saved_edited.png"))

        # 图8-9 取消
        page.click("text=模拟慢响应")
        page.wait_for_selector("#proc", timeout=10000)
        page.wait_for_timeout(600)
        page.click("text=取消生成")
        page.wait_for_selector(".state.cancel", timeout=20000)
        page.wait_for_timeout(400)
        page.locator("#ai").screenshot(path=str(OUT / "fig8_9_cancelled.png"))
        note("取消状态", page.locator(".state.cancel").inner_text().replace("\n", " ")[:80])

        # 图8-10 AI不可用（超时）
        page.click("text=模拟 AI 不可用")
        page.wait_for_selector(".state.error", timeout=20000)
        page.wait_for_timeout(300)
        page.locator("#ai").screenshot(path=str(OUT / "fig8_10_timeout.png"))
        note("超时错误", page.locator(".state.error").inner_text().replace("\n", " ")[:90])

        # 图8-11 规则降级
        page.click("text=使用规则结果（不调用模型）")
        page.wait_for_function("() => document.querySelector('h4 .tag') && document.querySelector('h4 .tag').textContent.includes('规则降级')", timeout=15000)
        page.wait_for_timeout(500)
        page.locator("#ai").screenshot(path=str(OUT / "fig8_11_fallback.png"))
        note("降级来源", page.locator("h4 .tag").first.inner_text())
        note("降级说明", page.locator(".hint").first.inner_text()[:60])

        # 图8-12 刷新恢复
        page.click("text=模拟慢响应")
        page.wait_for_selector("#proc", timeout=10000)
        before = re.search(r"任务号\s+(\S+)", page.locator("#proc").inner_text()).group(1)
        page.reload(wait_until="networkidle")
        page.wait_for_selector("#proc", timeout=15000)
        page.wait_for_timeout(500)
        after = re.search(r"任务号\s+(\S+)", page.locator("#proc").inner_text()).group(1)
        note("刷新前后任务号一致", f"{before} == {after} -> {before == after}")
        page.evaluate("document.querySelector('#ai').scrollIntoView({block:'start'})")
        page.screenshot(path=str(OUT / "fig8_12_refresh_recover.png"))
        page.click("text=取消生成")
        page.wait_for_selector(".state.cancel", timeout=20000)

        # 图8-13 重复提交复用同一任务
        page.click("text=模拟慢响应")
        page.wait_for_selector("#proc", timeout=10000)
        with page.expect_response(lambda r: "/ai-task" in r.url and r.request.method == "POST") as resp_info:
            page.click("#genBtn")
        duplicate = resp_info.value.json().get("duplicate")
        page.wait_for_selector("#ok", state="visible", timeout=10000)
        page.wait_for_timeout(400)
        note("重复提交duplicate", duplicate)
        page.evaluate("document.querySelector('#ai').scrollIntoView({block:'start'})")
        page.screenshot(path=str(OUT / "fig8_13_duplicate.png"))
        page.click("text=取消生成")
        page.wait_for_selector(".state.cancel", timeout=20000)

        # 图8-14 短笔记提前拦截（试用反馈后的改进）
        page.goto(BASE + "/detail?id=2", wait_until="networkidle")
        page.wait_for_selector("#genBtn")
        page.wait_for_timeout(500)
        disabled = page.locator("#genBtn").is_disabled()
        note("短笔记按钮禁用", disabled)
        note("短笔记空状态", page.locator("#aiBody .state").inner_text().replace("\n", " ")[:80])
        page.locator("#ai").screenshot(path=str(OUT / "fig8_14_short_note_guard.png"))

        health = page.evaluate("async () => (await fetch('/api/health')).json()")
        browser.close()

    report = {"health": health, "checks": checks, "console_errors": console_errors}
    (OUT / "browser_check8.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
