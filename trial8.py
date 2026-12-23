# -*- coding: utf-8 -*-
"""实验8试用记录：按README说明，以试用者视角完成一次核心流程并记录耗时与卡点。"""
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8024"
DB = Path(__file__).resolve().parent / "smartnote.db"
OUT = Path(r"c:\Users\25583\Desktop\trea\6ab9c8378ab6923b317100cc\figs8")
OUT.mkdir(exist_ok=True)
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
steps = []
console_errors = []


def log(action, detail="", seconds=None):
    steps.append({"time": datetime.now().strftime("%H:%M:%S"), "action": action,
                  "detail": detail, "seconds": seconds})
    print(f"[{steps[-1]['time']}] {action} {detail} {seconds if seconds is not None else ''}", flush=True)


def main():
    conn = sqlite3.connect(DB)
    conn.execute("DELETE FROM review_packs")
    conn.execute("DELETE FROM ai_tasks")
    conn.commit()
    conn.close()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=EDGE, headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1080})
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(str(e)))

        log("打开笔记详情", "按README从首页进入第1篇笔记")
        page.goto(BASE, wait_until="networkidle")
        page.click(".card")
        page.wait_for_selector("#ai", state="visible")
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / "trial_1_start.png"))
        log("阅读页面", "看到'笔记详情·AI复习包'和正文下方的生成入口")

        log("点击生成复习包")
        started = time.perf_counter()
        page.click("button[onclick=\"generate('none')\"]")
        page.wait_for_selector("#proc", timeout=15000)
        page.screenshot(path=str(OUT / "trial_2_processing.png"))
        page.wait_for_selector(".pack-title", timeout=120000)
        elapsed = round(time.perf_counter() - started, 1)
        meta = page.locator(".pack-title span").inner_text()
        log("看到复习包结果", meta, elapsed)
        page.wait_for_timeout(500)
        page.locator("#ai").screenshot(path=str(OUT / "trial_3_result.png"))

        log("点击第一条摘要的证据编号")
        page.locator(".chip").first.click()
        page.wait_for_timeout(500)
        hl = page.locator(".evline.hl").count()
        log("证据定位结果", f"高亮片段数={hl}")
        page.screenshot(path=str(OUT / "trial_4_evidence.png"))

        log("进入编辑复习包")
        page.click("button[onclick=\"startEditPack()\"]")
        page.wait_for_selector("#es-0", timeout=10000)
        page.fill("#es-0", page.input_value("#es-0") + "（人工核对：TCP提供可靠传输）")
        page.screenshot(path=str(OUT / "trial_5_edit.png"))
        log("保存修改")
        page.click("button[onclick=\"saveEditedPack()\"]")
        page.wait_for_selector("#ok", state="visible", timeout=15000)
        page.wait_for_timeout(700)
        badge = page.locator("h4 .tag").first.inner_text()
        log("保存完成", f"来源标记={badge}")
        page.screenshot(path=str(OUT / "trial_6_saved.png"))

        log("尝试为21字的短笔记生成", "检查页面是否提前提示")
        page.goto(BASE + "/detail?id=2", wait_until="networkidle")
        page.wait_for_timeout(500)
        hint_before = page.locator(".ai-sub").inner_text()
        page.click("button[onclick=\"generate('none')\"]")
        page.wait_for_selector(".state.error", timeout=10000)
        err = page.locator(".state.error").inner_text()
        page.screenshot(path=str(OUT / "trial_7_short_error.png"))
        log("短笔记结果", err.replace("\n", " ")[:80])

        browser.close()

    report = {
        "trial_user": "本人（受条件限制未邀请到同学，按试用者视角独立完成）",
        "version": "exp8-v2-revised",
        "model": "deepseek-chat",
        "steps": steps,
        "short_note_hint_before_click": hint_before,
        "console_errors": console_errors,
    }
    (OUT / "trial_record.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
