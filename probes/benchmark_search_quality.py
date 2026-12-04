"""Run the search-quality cases against the real ScholarSpider web page."""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.edge.options import Options
from selenium.webdriver.support.ui import Select, WebDriverWait

ROOT = Path(__file__).resolve().parent.parent
CASES = Path(__file__).with_name("search_quality_cases.json")
TOP = 10


def identifiers(row: dict) -> set[str]:
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", (row.get("doi") or "").strip().lower())
    ids = {doi} if doi else set()
    url = row.get("url") or ""
    arxiv = re.search(r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/([^?#]+)", url)
    if arxiv:
        ids.add("arxiv:" + re.sub(r"(?:v\d+)?(?:\.pdf)?$", "", arxiv[1]))
    pubmed = re.search(r"^https?://pubmed\.ncbi\.nlm\.nih\.gov/(\d+)", url)
    if pubmed:
        ids.add("pmid:" + pubmed[1])
    for version in row.get("versions") or []:
        ids.update(identifiers(version))
    return ids


def ranks(paper_ids: list[str], indexed_rows: list[set[str]]) -> list[int]:
    targets = set(paper_ids)
    return [rank for rank, ids in enumerate(indexed_rows, 1) if not targets.isdisjoint(ids)]


def collect_page(driver):
    return driver.execute_async_script("""
        const complete = arguments[0];
        Promise.all([import("/js/store.js"), import("/js/results.js")])
            .then(([{state}, {visibleRows}]) => {
                const rows = visibleRows().rows.map(row => ({
                    title: row.title, doi: row.doi, url: row.url, site: row.site, date: row.date,
                    sourceRank: row.source_rank, relevance: row.relevance, versions: row.versions
                }));
                complete({rows, meta: state.searchMeta, status: document.querySelector("#search-status").textContent});
            })
            .catch(error => complete({error: String(error)}));
    """)


def measure(driver, wait, url: str, case: dict) -> dict:
    driver.get(url)
    wait.until(lambda page: page.find_elements(By.CSS_SELECTOR, "#result-year-from option"))
    button = driver.find_element(By.ID, "search-btn")
    if re.search(r"[\u3400-\u9fff]", case["query"]):
        driver.find_element(By.ID, "filter-toggle").click()
        Select(driver.find_element(By.ID, "result-language")).select_by_value("")
    if preset := case.get("preset"):
        driver.find_element(By.CSS_SELECTOR, "#preset-menu summary").click()
        driver.find_element(By.CSS_SELECTOR, f'#preset-menu [data-preset="{preset}"]').click()
    if sources := case.get("sources"):
        driver.execute_script("""
            for (const box of document.querySelectorAll("#source-picker input[data-source]")) {
                box.checked = arguments[0].includes(box.dataset.source);
            }
        """, sources)
    chosen = driver.execute_script("""
        const inputs = document.querySelectorAll("#source-picker input[data-source]:checked");
        return [...new Set([...inputs].map(input => input.dataset.source))];
    """)
    driver.find_element(By.ID, "topic").send_keys(case["query"])
    start = time.monotonic()
    button.click()
    if driver.find_element(By.ID, "current-query").text != case["query"]:
        raise RuntimeError("网页没有开始检索")
    first = None

    def finished(page):
        nonlocal first
        if first is None and page.find_elements(By.CSS_SELECTOR, "#results .result-entry"):
            first = round(time.monotonic() - start, 2)
        return button.is_enabled()

    wait.until(finished)
    seconds = round(time.monotonic() - start, 2)
    before = collect_page(driver)
    if before.get("error") or not before.get("meta"):
        raise RuntimeError(f"网页结果读取失败 {before.get('error', '')}")
    filters = case.get("filters", {})
    refine_started = time.monotonic()
    # One browser task applies both ends so a range sends one remote search.
    driver.execute_script("""
        for (const [id, value] of Object.entries(arguments[0])) {
            const select = document.getElementById(id);
            select.value = value;
            select.dispatchEvent(new Event("change", { bubbles: true }));
        }
    """, filters)
    if any(name.startswith("result-year-") for name in filters):
        expected = [filters.get("result-year-from", ""), filters.get("result-year-to", "")]
        wait.until(lambda page: page.execute_async_script("""
            const [expected, done] = arguments;
            import("/js/store.js").then(({state}) =>
                done(JSON.stringify(state.searchMeta?.years) === JSON.stringify(expected)
                     && !state.apiSearchRunning));
        """, expected))
    after = collect_page(driver) if filters else before
    refine_seconds = round(time.monotonic() - refine_started, 2) if filters else None
    if after.get("error"):
        raise RuntimeError(f"筛选结果读取失败 {after['error']}")
    initial_ids = [identifiers(row) for row in before["rows"]]
    visible_ids = [identifiers(row) for row in after["rows"]]
    targets = []
    for paper in case["papers"]:
        eligible_ids = paper.get("filterIds", paper["ids"])
        matching = ranks(eligible_ids, visible_ids)
        targets.append({
            "title": paper["title"], "reason": paper["reason"],
            "ranksBeforeFilter": ranks(paper["ids"], initial_ids),
            "eligibleRanksBeforeFilter": ranks(eligible_ids, initial_ids),
            "ranks": matching,
            "matches": [{"rank": rank, **after["rows"][rank - 1]} for rank in matching],
        })
    groups = case["papers"] + case.get("relatedVersions", [])
    duplicates = []
    for group in groups:
        matching = ranks(group["ids"], visible_ids[:TOP])
        if len(matching) > 1:
            duplicates.append({"title": group["title"], "ranks": matching})
    meta = before["meta"]
    source_errors = {**meta["sourceErrors"], **(after["meta"]["sourceErrors"] if filters else {})}
    doi_ok = (len(visible_ids) == 1 and bool(targets[0]["ranks"])) if case.get("exact") else None
    empty_ok = None
    if case.get("empty"):
        empty_ok = not visible_ids and bool(meta["sources"]) and not source_errors
    return {
        "id": case["id"], "field": case["field"], "query": case["query"],
        "preset": case.get("preset", "default"), "filters": case.get("filters", {}),
        "selectedSources": chosen, "sourceCounts": meta["sourceCounts"],
        "sourceErrors": source_errors, "firstSeconds": first, "seconds": seconds,
        "timing": meta.get("timing"), "refineSeconds": refine_seconds,
        "refineTiming": after["meta"].get("timing") if filters else None,
        "beforeFilter": len(before["rows"]), "visible": len(visible_ids), "status": after["status"],
        "targets": targets, "repeatedGroupsTop10": duplicates, "top10": after["rows"][:TOP],
        "exactDoiOk": doi_ok, "emptyOk": empty_ok,
    }


def summary(runs: list[dict]) -> dict:
    targets = [
        target for run in runs
        if "error" not in run and run["exactDoiOk"] is None and run["emptyOk"] is None
        for target in run["targets"]
    ]
    return {
        "cases": len(runs), "completed": sum("error" not in run for run in runs),
        "casesWithSourceErrors": sum(bool(run.get("sourceErrors")) for run in runs),
        "targetCount": len(targets),
        "targetFound": sum(bool(target["ranks"]) for target in targets),
        "targetTop10": sum(bool(target["ranks"] and target["ranks"][0] <= TOP) for target in targets),
        "checks": {status: sum(run.get("check") == status for run in runs)
                   for status in ("passed", "failed", "inconclusive")},
    }


def check_case(case: dict, run: dict) -> str | None:
    if "error" in run:
        return "inconclusive"
    if case.get("exact") or case.get("empty"):
        passed = run["exactDoiOk"] if case.get("exact") else run["emptyOk"]
    else:
        checks = [
            bool(target["ranks"] and target["ranks"][0] <= paper["maxRank"])
            for paper, target in zip(case["papers"], run["targets"], strict=True)
            if "maxRank" in paper
        ]
        if not checks:
            return None
        passed = all(checks)
    if passed:
        return "passed"
    return "inconclusive" if run["sourceErrors"] else "failed"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="已启动的网页端口")
    parser.add_argument("--case", action="append", help="仅运行指定样例，可重复")
    parser.add_argument("--timeout", type=float, default=100, help="单次检索等待秒数")
    parser.add_argument("--output", type=Path, help="JSON 输出路径")
    parser.add_argument("--check", action="store_true", help="验证样例指定的排名和 DOI/零命中对照")
    args = parser.parse_args()
    all_cases = json.loads(CASES.read_text(encoding="utf-8"))
    case_ids = {case["id"] for case in all_cases}
    if args.case and set(args.case) - case_ids:
        parser.error(f"未知样例 {', '.join(sorted(set(args.case) - case_ids))}")
    cases = [case for case in all_cases if not args.case or case["id"] in args.case]
    stamp = datetime.now().astimezone()
    output = args.output or ROOT / "archive" / "runs" / "search-quality" / (
        stamp.strftime("%Y%m%d-%H%M%S-%f") + ".json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    driver = webdriver.Edge(options=options)
    driver.set_window_size(1474, 950)
    wait = WebDriverWait(driver, args.timeout, poll_frequency=0.2)
    runs = []
    try:
        for case in cases:
            try:
                run = measure(driver, wait, f"http://127.0.0.1:{args.port}/", case)
                marks = [target["ranks"][:3] for target in run["targets"]]
                print(f"{case['id']}  {marks}  {run['visible']} 条  {run['seconds']:.2f} 秒", flush=True)
            except (NoSuchElementException, TimeoutException, RuntimeError) as exc:
                message = str(exc).splitlines()[0] or type(exc).__name__
                run = {"id": case["id"], "query": case["query"], "error": message}
                print(f"{case['id']}  {message}", flush=True)
            if outcome := check_case(case, run):
                run["check"] = outcome
                print(f"  {outcome}", flush=True)
            runs.append(run)
            report = {"startedAt": stamp.isoformat(), "summary": summary(runs), "runs": runs}
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    finally:
        driver.quit()
    print(output)
    if args.check:
        if any(run.get("check") == "failed" for run in runs):
            return 1
        if any(run.get("check") == "inconclusive" for run in runs):
            return 2
    return int(any("error" in run for run in runs))


if __name__ == "__main__":
    raise SystemExit(main())
