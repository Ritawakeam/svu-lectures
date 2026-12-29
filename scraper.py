import json
import sys
from datetime import datetime, timezone
from urllib.parse import urljoin
from playwright.sync_api import sync_playwright

BASE_URL = "http://sessions.svuonline.org/new/"


def select_dropdown_by_text(page, index: int, target_text: str):
    """ينتظر ظهور الخيار في القائمة المنسدلة ويختاره مع انتظار استجابة Default.aspx"""
    select = page.locator("select").nth(index)
    select.wait_for(state="visible", timeout=20000)

    # انتظار تحميل الخيارات بعد التحديث السابق
    page.wait_for_function(
        """([idx, text]) => {
            const sel = document.querySelectorAll('select')[idx];
            if (!sel) return false;
            return Array.from(sel.options).some(o =>
                o.text.toLowerCase().includes(text.toLowerCase()) ||
                o.value.toLowerCase().includes(text.toLowerCase())
            );
        }""",
        arg=[index, target_text],
        timeout=25000,
    )

    matched = select.evaluate(
        """(sel, text) => {
            const opt = Array.from(sel.options).find(o =>
                o.text.toLowerCase().includes(text.toLowerCase()) ||
                o.value.toLowerCase().includes(text.toLowerCase())
            );
            return opt ? { value: opt.value, alreadySelected: sel.value === opt.value } : null;
        }""",
        target_text,
    )

    if not matched:
        raise ValueError(f"لم يتم العثور على الخيار '{target_text}' في القائمة رقم {index + 1}")

    # إذا كان الخيار محدداً مسبقاً (مثل الفصل الافتراضي F25) لا نعيد إرسال الطلب
    if matched["alreadySelected"]:
        return

    with page.expect_response(
        lambda r: "default.aspx" in r.url.lower() and r.status == 200,
        timeout=30000,
    ):
        select.select_option(value=matched["value"])

    page.wait_for_timeout(700)


def collect_links(page) -> set[str]:
    hrefs = page.evaluate(
        """() => Array.from(document.querySelectorAll('a[href]'))
            .map(a => a.getAttribute('href') || '')
            .filter(h => h && !h.startsWith('#') && !h.toLowerCase().startsWith('javascript:'))"""
    )
    return {urljoin(BASE_URL, h.strip()) for h in hrefs}


def scrape_course(browser, course: dict) -> list[dict]:
    context = browser.new_context(accept_downloads=True)
    page = context.new_page()
    captured_download_url = []

    def handle_download(download):
        captured_download_url.append(download.url)
        try:
            download.cancel()
        except Exception:
            pass

    page.on("download", handle_download)

    page.goto(BASE_URL, wait_until="domcontentloaded", timeout=40000)

    # اختيار القوائم الخمس بالترتيب: Term -> Program -> Course -> Tutor -> Class
    steps = [
        course["term"],
        course["program"],
        course["course"],
        course["tutor"],
        course["class"],
    ]
    for idx, val in enumerate(steps):
        select_dropdown_by_text(page, idx, val)

    # انتظار ظهور روابط Select في جدول الجلسات
    select_links = page.locator("a", has_text="Select")
    select_links.first.wait_for(state="visible", timeout=20000)
    total_rows = select_links.count()

    baseline_links = collect_links(page)
    results = []

    for i in range(total_rows):
        link = page.locator("a", has_text="Select").nth(i)
        row_cells = link.locator("xpath=ancestor::tr[1]/td").all_inner_texts()
        order = row_cells[5].strip() if len(row_cells) > 5 else f"Session {i + 1}"
        date_str = row_cells[7].strip() if len(row_cells) > 7 else ""

        captured_download_url.clear()
        link.click()
        page.wait_for_load_state("networkidle", timeout=20000)
        page.wait_for_timeout(800)

        download_url = None
        if captured_download_url:
            download_url = captured_download_url[-1]
        else:
            new_links = collect_links(page) - baseline_links
            if new_links:
                download_url = next(iter(new_links))

        if download_url:
            results.append({
                "course": course["name"],
                "title": f"{order} - {date_str}".strip(" -"),
                "url": download_url,
            })

    context.close()
    return results


def main():
    with open("courses.json", "r", encoding="utf-8") as f:
        courses = json.load(f)

    all_lectures = []
    success_count = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for course in courses:
            try:
                items = scrape_course(browser, course)
                all_lectures.extend(items)
                success_count += 1
                print(f"[نجح] {course['name']}: تم جلب {len(items)} رابط")
            except Exception as e:
                print(f"[خطأ] {course['name']}: {e}")
        browser.close()

    if courses and success_count == 0:
        sys.exit(1)

    output = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "lectures": all_lectures,
    }
    with open("lectures.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
