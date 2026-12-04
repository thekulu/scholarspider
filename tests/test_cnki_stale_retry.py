"""Regression tests for CNKI replacing its result table mid-read.

A sort/filter request swaps ``#gridTable`` asynchronously.  Element handles
captured just before the swap go stale, and the previous implementation
swallowed that as "no rows" and reported zero results for a page that clearly
listed results.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from spider import academic_spider as spider

TITLE_SELECTOR = "#gridTable tbody tr td.name a, #gridTable tbody tr td:nth-child(2) a"
ROW_SELECTOR = "#gridTable tbody tr"


def _cell(text: str = "") -> MagicMock:
    cell = MagicMock()
    cell.text = text
    cell.get_attribute.return_value = ""
    return cell


def _row(title: str, url: str, citation: str = "") -> MagicMock:
    link = MagicMock()
    link.text = title
    link.get_attribute.return_value = url
    title_cell = _cell(title)
    title_cell.find_element.return_value = link
    row = MagicMock()
    row.find_elements.return_value = [
        _cell("1"), title_cell, _cell("作者"), _cell("来源"),
        _cell("2026-01-01"), _cell("期刊"), _cell(citation),
    ]
    row.get_attribute.return_value = ""
    return row


def _stale_row() -> MagicMock:
    row = MagicMock()
    row.find_elements.side_effect = spider.StaleElementReferenceException("stale element")
    return row


class CnkiStaleTableTests(unittest.TestCase):
    def _driver(self, batches):
        driver = MagicMock()
        queue = list(batches)

        def find(by, selector):
            if selector == ROW_SELECTOR:
                return queue.pop(0) if queue else []
            return [MagicMock()]

        driver.find_elements.side_effect = find
        return driver

    def test_read_rows_reports_stale_table_without_rows(self):
        rows = []
        self.assertTrue(spider._read_cnki_rows([_stale_row()], rows))
        self.assertEqual(rows, [])

    def test_extract_rereads_when_the_table_is_replaced_mid_read(self):
        driver = self._driver([[_stale_row()], [_row("A", "https://example.test/a", "5")]])
        with patch.object(spider.time, "sleep"):
            rows = spider.extract_cnki(driver, 5)
        self.assertEqual([row["title"] for row in rows], ["A"])
        self.assertEqual(rows[0]["citation_count"], 5)
        self.assertEqual(rows[0]["quality_tags"], "期刊")

    def test_extract_stops_after_repeated_stale_tables(self):
        driver = self._driver([[_stale_row()]] * 3)
        with patch.object(spider.time, "sleep"):
            rows = spider.extract_cnki(driver, 5)
        self.assertEqual(rows, [])

    def test_extract_reports_empty_page_without_retrying(self):
        driver = self._driver([])
        with patch.object(spider.time, "sleep"):
            rows = spider.extract_cnki(driver, 5)
        self.assertEqual(rows, [])

    def test_extract_deduplicates_rows_reread_by_a_retry(self):
        first = [_row("A", "https://example.test/a", "5"), _stale_row()]
        second = [_row("A", "https://example.test/a", "5"), _row("B", "https://example.test/b", "3")]
        driver = self._driver([first, second])
        with patch.object(spider.time, "sleep"):
            rows = spider.extract_cnki(driver, 5)
        self.assertEqual([row["title"] for row in rows], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
