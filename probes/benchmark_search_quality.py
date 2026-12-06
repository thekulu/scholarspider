"""Compare search-quality cases through the real web and terminal interfaces."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import (
    ElementNotInteractableException,
    NoSuchElementException,
    TimeoutException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.edge.options import Options
from selenium.webdriver.support.ui import Select, WebDriverWait

ROOT = Path(__file__).resolve().parent.parent
CASES = Path(__file__).with_name("search_quality_cases.json")
TOP = 10
sys.path.insert(0, str(ROOT))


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


def collect_page(driver, all_languages=False):
    return driver.execute_async_script("""
        const [allLanguages, complete] = arguments;
        Promise.all([import("/js/store.js"), import("/js/results.js")])
            .then(([{state}, {visibleRows}]) => {
                const rows = visibleRows(allLanguages ? {language: ''} : {}).rows.map(row => ({
                    title: row.title, doi: row.doi, url: row.url, site: row.site, date: row.date,
                    sourceRank: row.source_rank, relevance: row.relevance, versions: row.versions
                }));
                complete({
                    rows, meta: state.searchMeta,
                    languageFilter: allLanguages ? "" : document.querySelector("#result-language").value,
                    status: document.querySelector("#search-status").textContent,
                });
            })
            .catch(error => complete({error: String(error)}));
    """, all_languages)


def measure(driver, wait, url: str, case: dict) -> dict:
    driver.get(url)
    wait.until(lambda page: page.find_elements(By.CSS_SELECTOR, "#result-year-from option"))
    button = driver.find_element(By.ID, "search-btn")
    if driver.find_element(By.TAG_NAME, "html").get_attribute("lang") != case["language"]:
        driver.find_element(By.CSS_SELECTOR, "#ui-language summary").click()
        driver.find_element(By.CSS_SELECTOR, f'#ui-language button[value="{case["language"]}"]').click()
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
    wait.until(lambda page: page.find_element(By.ID, "current-query").text == case["query"])
    first = None

    def finished(page):
        nonlocal first
        if first is None and page.find_elements(By.CSS_SELECTOR, "#results .result-entry"):
            first = round(time.monotonic() - start, 2)
        return button.is_enabled()

    wait.until(finished)
    seconds = round(time.monotonic() - start, 2)
    default_language_filter = driver.find_element(By.ID, "result-language").get_property("value")
    expected_filter = "en" if case["language"] == "en" else ""
    if default_language_filter != expected_filter:
        raise RuntimeError(f"Unexpected default language filter: {default_language_filter!r}")
    # Mixed-language rank checks need all papers, even when the interface starts
    # with a language filter. The filter menu appears after the search.
    if re.search(r"[\u3400-\u9fff]", case["query"]):
        toggle = driver.find_element(By.ID, "filter-toggle")
        if toggle.is_displayed():
            if toggle.get_attribute("aria-expanded") != "true":
                toggle.click()
            Select(driver.find_element(By.ID, "result-language")).select_by_value("")
    before = collect_page(driver, case.get("allLanguages", False))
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
    after = collect_page(driver, case.get("allLanguages", False)) if filters else before
    refine_seconds = round(time.monotonic() - refine_started, 2) if filters else None
    if after.get("error"):
        raise RuntimeError(f"筛选结果读取失败 {after['error']}")
    return {
        **report_run(case, before, after, chosen, first, seconds, refine_seconds),
        "defaultLanguageFilter": default_language_filter,
        "languageFilter": after["languageFilter"],
    }


def report_run(case, before, after, chosen, first, seconds, refine_seconds) -> dict:
    filters = case.get("filters", {})
    initial_ids = [identifiers(row) for row in before["rows"]]
    visible_ids = [identifiers(row) for row in after["rows"]]
    targets = []
    for paper in case["papers"]:
        eligible_ids = paper.get("requiredIds", paper.get("filterIds", paper["ids"]))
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
    final_meta = after["meta"]
    source_errors = final_meta["sourceErrors"]
    doi_ok = (len(visible_ids) == 1 and bool(targets[0]["ranks"])) if case.get("exact") else None
    empty_ok = None
    if case.get("empty"):
        empty_ok = not visible_ids and bool(final_meta["sources"]) and not source_errors
    return {
        "interface": case["interface"], "id": case["id"], "field": case["field"], "query": case["query"], "language": case["language"],
        "preset": case.get("preset", "default"), "filters": case.get("filters", {}),
        "selectedSources": chosen, "sourceCounts": final_meta["sourceCounts"],
        "sourceStatus": final_meta["sourceStatus"], "sourceErrors": source_errors,
        **({"beforeFilterSourceErrors": meta["sourceErrors"]} if filters else {}),
        "firstSeconds": first, "seconds": seconds,
        "timing": meta.get("timing"), "refineSeconds": refine_seconds,
        "refineTiming": after["meta"].get("timing") if filters else None,
        "beforeFilter": len(before["rows"]), "visible": len(visible_ids), "status": after["status"],
        "targets": targets, "repeatedGroupsTop10": duplicates, "top10": after["rows"][:TOP],
        "exactDoiOk": doi_ok, "emptyOk": empty_ok,
    }


def measure_cli(case: dict, timeout: float) -> dict:
    from web.server import DEFAULT_TOPIC_SOURCES
    from web.source_catalog import API_PRESETS, PACK_VENUES

    preset = case.get("preset", "default")
    selected = case.get("sources") or [
        *API_PRESETS.get(preset, DEFAULT_TOPIC_SOURCES), *PACK_VENUES.get(preset, []),
    ]
    selected = list(dict.fromkeys(selected))
    base = [sys.executable, "-m", "spider.academic_spider", "search", case["query"],
            "--sites", ",".join(selected), "--limit", "30000", "--json"]
    env = {**os.environ, "SCHOLARSPIDER_LANG": case["language"]}

    def collect(extra):
        start = time.monotonic()
        done = subprocess.run([*base, *extra], cwd=ROOT, env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=timeout, check=False)
        try:
            data = json.loads(done.stdout)
        except ValueError as error:
            raise RuntimeError(done.stderr.strip() or str(error)) from error
        source_errors = (data["source_errors_en"] if case["language"] == "en" else data["source_errors"])
        source_errors = source_errors or ({"terminal": data["error"]} if data["error"] else {})
        return {"rows": data["rows"], "status": str(done.returncode), "meta": {
            "sources": data["sources"], "sourceCounts": data["source_counts"],
            "sourceStatus": data["source_status"], "sourceErrors": source_errors,
        }}, round(time.monotonic() - start, 2)

    before, seconds = collect([])
    filters = case.get("filters", {})
    flags = [value for suffix in ("from", "to") if (year := filters.get(f"result-year-{suffix}"))
             for value in (f"--year-{suffix}", year)]
    after, refine_seconds = collect(flags) if flags else (before, None)
    return report_run(case, before, after, selected, None, seconds, refine_seconds)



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


def source_summary(runs: list[dict]) -> dict:
    counts = defaultdict(Counter)
    for run in runs:
        for source, status in run.get("sourceStatus", {}).items():
            if status == "complete":
                status = "complete_with_results" if run["sourceCounts"].get(source) else "complete_zero"
            counts[source][status] += 1
    return {source: dict(statuses) for source, statuses in sorted(counts.items())}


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
    parser.add_argument("--interface", choices=("web", "cli", "both"), default="web")
    parser.add_argument("--port", type=int, default=8765, help="已启动的网页端口")
    parser.add_argument("--case", action="append", help="仅运行指定样例，可重复")
    parser.add_argument("--timeout", type=float, default=100, help="单次检索等待秒数")
    parser.add_argument("--output", type=Path, help="JSON 输出路径")
    parser.add_argument("--check", action="store_true", help="验证样例指定的排名和 DOI/零命中对照")
    parser.add_argument("--language", choices=("auto", "en", "zh-CN"), default="auto",
                        help="界面语言，auto 按检索词选择")
    args = parser.parse_args()
    all_cases = json.loads(CASES.read_text(encoding="utf-8"))
    case_ids = {case["id"] for case in all_cases}
    if args.case and set(args.case) - case_ids:
        parser.error(f"未知样例 {', '.join(sorted(set(args.case) - case_ids))}")
    cases = [case for case in all_cases if not args.case or case["id"] in args.case]
    stamp = datetime.now().astimezone()
    output = args.output or ROOT / "out" / "tests" / "search-quality" / (
        stamp.strftime("%Y%m%d-%H%M%S-%f") + ".json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    runs = []
    interfaces = ("web", "cli") if args.interface == "both" else (args.interface,)
    driver = None
    if "web" in interfaces:
        options = Options()
        options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
        driver = webdriver.Edge(options=options)
        driver.set_window_size(1474, 950)
        wait = WebDriverWait(driver, args.timeout, poll_frequency=0.2)
        anchor = driver.current_window_handle
    try:
        for original in cases:
            language = args.language
            if language == "auto":
                language = "zh-CN" if re.search(r"[\u3400-\u9fff]", original["query"]) else "en"
            for interface in interfaces:
                case = {**original, "language": language, "interface": interface,
                        "allLanguages": args.interface == "both"}
                if interface == "web":
                    driver.switch_to.new_window("tab")
                try:
                    run = (measure(driver, wait, f"http://127.0.0.1:{args.port}/", case)
                           if interface == "web" else measure_cli(case, args.timeout))
                    marks = [target["ranks"][:3] for target in run["targets"]]
                    print(f"{interface}  {case['id']}  {marks}  {run['visible']} 条  {run['seconds']:.2f} 秒", flush=True)
                except (ElementNotInteractableException, NoSuchElementException, TimeoutException,
                        subprocess.TimeoutExpired, RuntimeError) as exc:
                    message = str(exc).splitlines()[0] if str(exc).splitlines() else type(exc).__name__
                    run = {"interface": interface, "id": case["id"], "query": case["query"], "error": message}
                    print(f"{interface}  {case['id']}  {message}", flush=True)
                finally:
                    if interface == "web":
                        driver.close()
                        driver.switch_to.window(anchor)
                if outcome := check_case(case, run):
                    run["check"] = outcome
                    print(f"  {outcome}", flush=True)
                runs.append(run)
                report = {"startedAt": stamp.isoformat(), "summary": summary(runs), "interfaces": {
                    mode: {
                        **summary(mode_runs),
                        "sources": source_summary(mode_runs),
                    } for mode in interfaces
                    if (mode_runs := [run for run in runs if run["interface"] == mode])
                }, "runs": runs}
                output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    finally:
        if driver is not None:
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
