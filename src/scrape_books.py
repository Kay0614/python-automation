"""books.toscrape.com から書籍のタイトル・価格・在庫状況を収集し、Markdownで保存する。

- robots.txt を読み込み、禁止パスにはアクセスしない
- リクエスト間に 1〜3 秒のランダムな待機を入れる
- 接続エラー時はログにエラーを出力して終了する
"""

from __future__ import annotations

import logging
import random
import sys
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://books.toscrape.com/"
USER_AGENT = "python-automation-scraper/1.0"
TIMEOUT = 10  # 秒
WAIT_RANGE = (1.0, 3.0)  # 秒

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "output"
LOG_DIR = PROJECT_ROOT / "logs"

logger = logging.getLogger("scrape_books")


@dataclass
class Book:
    title: str
    price: str
    availability: str


def setup_logging() -> None:
    """コンソールとファイル（logs/scrape_books.log）にログを出力する。"""
    LOG_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    file_handler = logging.FileHandler(LOG_DIR / "scrape_books.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)
    logger.setLevel(logging.INFO)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)


class PoliteSession:
    """robots.txt の遵守とリクエスト間のランダム待機を行う HTTP セッション。"""

    def __init__(self, base_url: str) -> None:
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.robots = RobotFileParser()
        self._last_request: float | None = None
        self._load_robots(urljoin(base_url, "/robots.txt"))

    def _wait(self) -> None:
        """前回のリクエストから 1〜3 秒（ランダム）経つまで待つ。"""
        if self._last_request is None:
            return
        delay = random.uniform(*WAIT_RANGE)
        elapsed = time.monotonic() - self._last_request
        if elapsed < delay:
            time.sleep(delay - elapsed)

    def _request(self, url: str) -> requests.Response:
        self._wait()
        try:
            return self.session.get(url, timeout=TIMEOUT)
        finally:
            self._last_request = time.monotonic()

    def _load_robots(self, robots_url: str) -> None:
        """robots.txt を取得・解析する（urllib.robotparser と同じ扱い）。

        - 404 などの 4xx: 制限なしとみなす
        - 401 / 403: 全パス禁止とみなす
        """
        logger.info("robots.txt を取得: %s", robots_url)
        res = self._request(robots_url)  # 接続エラーは呼び出し元で処理
        if res.status_code in (401, 403):
            logger.warning("robots.txt へのアクセスが拒否されました（%s）。全パスを禁止扱いにします", res.status_code)
            self.robots.disallow_all = True
        elif 400 <= res.status_code < 500:
            logger.info("robots.txt が存在しません（%s）。制限なしとして扱います", res.status_code)
            self.robots.allow_all = True
        else:
            res.raise_for_status()
            self.robots.parse(res.text.splitlines())
            logger.info("robots.txt を読み込みました")

    def can_fetch(self, url: str) -> bool:
        return self.robots.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> requests.Response | None:
        """robots.txt で許可されていれば取得する。禁止なら None を返す。"""
        if not self.can_fetch(url):
            logger.warning("robots.txt で禁止されているためスキップ: %s", url)
            return None
        logger.info("取得中: %s", url)
        res = self._request(url)
        res.raise_for_status()
        res.encoding = "utf-8"  # 「£」の文字化け防止
        return res


def parse_books(html: str) -> list[Book]:
    """一覧ページの HTML から書籍情報を取り出す。"""
    soup = BeautifulSoup(html, "html.parser")
    books = []
    for article in soup.select("article.product_pod"):
        link = article.select_one("h3 a")
        price = article.select_one("p.price_color")
        stock = article.select_one("p.availability")
        books.append(
            Book(
                title=link.get("title", link.get_text(strip=True)) if link else "",
                price=price.get_text(strip=True) if price else "",
                availability=stock.get_text(strip=True) if stock else "",
            )
        )
    return books


def next_page_url(html: str, current_url: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    link = soup.select_one("li.next a")
    return urljoin(current_url, link["href"]) if link else None


def scrape(start_url: str) -> list[Book]:
    """一覧ページを「next」リンクでたどり、全書籍を収集する。"""
    client = PoliteSession(start_url)
    books: list[Book] = []
    url: str | None = start_url
    while url:
        res = client.get(url)
        if res is None:
            break
        page_books = parse_books(res.text)
        books.extend(page_books)
        logger.info("%d 件取得（累計 %d 件）", len(page_books), len(books))
        url = next_page_url(res.text, url)
    return books


def escape_md(text: str) -> str:
    return text.replace("|", "\\|")


def save_markdown(books: list[Book], today: date) -> Path:
    OUTPUT_DIR.mkdir(exist_ok=True)
    path = OUTPUT_DIR / f"books_{today:%Y%m%d}.md"
    lines = [
        f"# 書籍一覧（{today:%Y-%m-%d}）",
        "",
        f"- 取得元: {BASE_URL}",
        f"- 件数: {len(books)} 件",
        "",
        "| No. | タイトル | 価格 | 在庫状況 |",
        "| ---: | --- | ---: | --- |",
    ]
    for i, b in enumerate(books, 1):
        lines.append(f"| {i} | {escape_md(b.title)} | {b.price} | {b.availability} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main() -> int:
    setup_logging()
    try:
        books = scrape(BASE_URL)
    except requests.exceptions.RequestException as e:
        logger.error("接続エラーが発生したため終了します: %s", e)
        return 1
    path = save_markdown(books, date.today())
    logger.info("%d 件を保存しました: %s", len(books), path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
