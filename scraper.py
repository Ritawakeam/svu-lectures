import json
import sys
from datetime import datetime, timezone
from urllib.parse import urljoin
from playwright.sync_api import sync_playwright

BASE_URL = "http://sessions.svuonline.org/new/"
PLACEHOLDER_VALUES = {"", "0", "-1", "select", "--select--", "اختر"}


def is_valid_option(opt: dict) -> bool:
    val = (opt.get("value") or "").strip().lower()
    txt = (opt.get("text") or "").strip().lower()
    if not txt or val in PLACEHOLDER_VALUES or txt in PLACEHOLDER_VALUES:
        return False
    if txt.startswith("--") or "اختر" in txt or txt.startswith("select "):
        return False
    return True


def get_dropdown_options(page, index: int) -> list[dict]:
    select = page.locator("select").nth(index)
    select.wait_for(state="visible", timeout=20000)
    return select.evaluate(
        """sel => Array.from(sel.options).map(o => ({
            value: o.value,
            text: o.text.trim(),
            selected: sel.value === o.value
        }))"""
    )


def select_by_value(page, index: int, value: str):
    select = page.locator("select").nth(index)
    current_val = select.evaluate("sel => sel.value")
    if current_val == value:
        return

    try:
        with page.expect_response(
            lambda r: "default.aspx" in r.url.lower() and r.status == 200,
            timeout=30000,
        ):
            select.select_option(value=value)
    except Exception:
        select.select_option(value=value)

    page.wait_for_timeout(800)


def select_dropdown_by_text(page, index: int, target_text: str):
    select = page.locator("select").nth(index)
    select.wait_for(state="visible", timeout=20000)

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

    options = get_dropdown_options(page, index)
    match = next(
        (
            o for o in options
            if target_text.lower() in o["text"].lower()
            or target_text.lower() in o["value"].lower()
        ),
        None,
    )
    if not match:
        raise ValueError(f"لم يتم العثور على '{target_text}' في القائمة رقم {index + 1}")

    select_by_value(page, index, match["value"])


def collect_links(page) -> set[str]:
    hrefs = page.evaluate(
        """() => Array.from(document.querySelectorAll('a[href]'))
            .map(a => a.getAttribute('href') || '')
            .filter(h => h && !h.startsWith('#') && !h.toLowerCase().startsWith('javascript:'))"""
    )
    return {urljoin(BASE_URL, h.strip()) for h in hrefs}


def extract_table_sessions(page, course_name: str, tutor_label: str, class_label: str, captured_download_url: list, seen_urls: set) -> list[dict]:
    select_links = page.locator("a", has_text="Select")
    try:
        select_links.first.wait_for(state="visible", timeout=6000)
    except Exception:
        return []

    total_rows = select_links.count()
    baseline_links = collect_links(page)
    items = []

    for i in range(total_rows):
        link = page.locator("a", has_text="Select").nth(i)
        row_cells = link.locator("xpath=ancestor::tr[1]/td").all_inner_texts()
        cls = row_cells[3].strip() if len(row_cells) > 3 else class_label
        order = row_cells[5].strip() if len(row_cells) > 5 else f"Session {i + 1}"
        tutor = row_cells[6].strip() if len(row_cells) > 6 else tutor_label
        date_str = row_cells[7].strip() if len(row_cells) > 7 else ""

        captured_download_url.clear()
        try:
            link.click()
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(700)

        download_url = None
        if captured_download_url:
            download_url = captured_download_url[-1]
        else:
            new_links = collect_links(page) - baseline_links
            if new_links:
                download_url = next(iter(new_links))

        if download_url and download_url not in seen_urls:
            seen_urls.add(download_url)
            items.append({
                "course": course_name,
                "title": f"{order} | {cls} | {tutor} | {date_str}".strip(" |"),
                "url": download_url,
            })

    return items


def scrape_course(browser, course: dict, seen_urls: set) -> list[dict]:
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

    # 1. اختيار القوائم الثلاث الأساسية: Term -> Program -> Course
    select_dropdown_by_text(page, 0, course["term"])
    select_dropdown_by_text(page, 1, course["program"])
    select_dropdown_by_text(page, 2, course["course"])

    # 2. تحديد قائمة الأساتذة (أستاذ واحد أو جميع الأساتذة عند كتابة ALL)
    tutor_filter = (course.get("tutor") or "ALL").strip()
    class_filter = (course.get("class") or "ALL").strip()

    all_tutors = [o for o in get_dropdown_options(page, 3) if is_valid_option(o)]
    if tutor_filter.upper() == "ALL":
        target_tutors = all_tutors
    else:
        target_tutors = [
            o for o in all_tutors
            if tutor_filter.lower() in o["text"].lower()
            or tutor_filter.lower() in o["value"].lower()
        ]

    results = []

    for tutor_opt in target_tutors:
        select_by_value(page, 3, tutor_opt["value"])

        # 3. تحديد الصفوف التابعة لهذا الأستاذ (صف واحد أو جميع الصفوف)
        all_classes = [o for o in get_dropdown_options(page, 4) if is_valid_option(o)]
        if class_filter.upper() == "ALL":
            target_classes = all_classes
        else:
            target_classes = [
                o for o in all_classes
                if class_filter.lower() in o["text"].lower()
                or class_filter.lower() in o["value"].lower()
            ]

        for class_opt in target_classes:
            select_by_value(page, 4, class_opt["value"])
            sessions = extract_table_sessions(
                page,
                course["name"],
                tutor_opt["text"],
                class_opt["text"],
                captured_download_url,
                seen_urls,
            )
            results.extend(sessions)

    context.close()
    return results


def main():
    with open("courses.json", "r", encoding="utf-8") as f:
        courses = json.load(f)

    all_lectures = []
    seen_urls = set()
    success_count = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for course in courses:
            try:
                items = scrape_course(browser, course, seen_urls)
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

    print(f"الإجمالي المحفوظ: {len(all_lectures)} رابط")


if __name__ == "__main__":
    main()
