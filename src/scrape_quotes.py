"""quotes.toscrape.com/js から名言のテキスト・著者名を収集し、Markdownとスクリーンショットで保存する。

- JavaScript で描画されるページのため Playwright（ブラウザ表示モード）で取得する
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

from playwright.sync_api import APIRequestContext, Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError

START_URL = "https://quotes.toscrape.com/js/"
USER_AGENT = "python-automation-scraper/1.0"
TIMEOUT_MS = 15_000
WAIT_RANGE = (1.0, 3.0)  # 秒

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "output"
LOG_DIR = PROJECT_ROOT / "logs"

logger = logging.getLogger("scrape_quotes")


class ScrapeError(Exception):
    """接続エラー・HTTP エラーなど、処理を続行できないエラー。"""


@dataclass
class Quote:
    text: str
    author: str


def setup_logging() -> None:
    """コンソールとファイル（logs/scrape_quotes.log）にログを出力する。"""
    LOG_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    file_handler = logging.FileHandler(LOG_DIR / "scrape_quotes.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)
    logger.setLevel(logging.INFO)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)


class Throttle:
    """前回のリクエストから 1〜3 秒（ランダム）経つまで待つ。"""

    def __init__(self) -> None:
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None:
            delay = random.uniform(*WAIT_RANGE)
            elapsed = time.monotonic() - self._last
            if elapsed < delay:
                time.sleep(delay - elapsed)
        self._last = time.monotonic()


def load_robots(request: APIRequestContext, base_url: str, throttle: Throttle) -> RobotFileParser:
    """robots.txt を取得・解析する（urllib.robotparser と同じ扱い）。

    - 404 などの 4xx: 制限なしとみなす
    - 401 / 403: 全パス禁止とみなす
    """
    robots_url = urljoin(base_url, "/robots.txt")
    robots = RobotFileParser()
    logger.info("robots.txt を取得: %s", robots_url)
    throttle.wait()
    res = request.get(robots_url, timeout=TIMEOUT_MS)
    if res.status in (401, 403):
        logger.warning("robots.txt へのアクセスが拒否されました（%s）。全パスを禁止扱いにします", res.status)
        robots.disallow_all = True
    elif 400 <= res.status < 500:
        logger.info("robots.txt が存在しません（%s）。制限なしとして扱います", res.status)
        robots.allow_all = True
    elif res.ok:
        robots.parse(res.text().splitlines())
        logger.info("robots.txt を読み込みました")
    else:
        raise ScrapeError(f"robots.txt の取得に失敗しました（HTTP {res.status}）: {robots_url}")
    return robots


def open_page(page: Page, url: str, throttle: Throttle) -> None:
    """ページを開き、JavaScript で名言が描画されるまで待つ。"""
    throttle.wait()
    logger.info("取得中: %s", url)
    res = page.goto(url, timeout=TIMEOUT_MS, wait_until="domcontentloaded")
    if res is not None and not res.ok:
        raise ScrapeError(f"HTTP {res.status}: {url}")
    page.wait_for_selector("div.quote", timeout=TIMEOUT_MS)


def parse_quotes(page: Page) -> list[Quote]:
    quotes = []
    for el in page.locator("div.quote").all():
        text = el.locator("span.text").inner_text().strip()
        author = el.locator("small.author").inner_text().strip()
        quotes.append(Quote(text=text, author=author))
    return quotes


def next_page_url(page: Page) -> str | None:
    link = page.locator("li.next a")
    if link.count() == 0:
        return None
    return urljoin(page.url, link.first.get_attribute("href") or "")


def scrape(start_url: str, screenshot_path: Path) -> list[Quote]:
    """「Next」リンクをたどって全ページの名言を収集する。1 ページ目のスクリーンショットを保存する。"""
    throttle = Throttle()
    quotes: list[Quote] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)  # ブラウザを画面に表示
        try:
            context = browser.new_context(user_agent=USER_AGENT)
            robots = load_robots(context.request, start_url, throttle)
            page = context.new_page()
            url: str | None = start_url
            while url:
                if not robots.can_fetch(USER_AGENT, url):
                    logger.warning("robots.txt で禁止されているためスキップ: %s", url)
                    break
                open_page(page, url, throttle)
                if not quotes:
                    page.screenshot(path=str(screenshot_path), full_page=True)
                    logger.info("スクリーンショットを保存しました: %s", screenshot_path)
                page_quotes = parse_quotes(page)
                quotes.extend(page_quotes)
                logger.info("%d 件取得（累計 %d 件）", len(page_quotes), len(quotes))
                url = next_page_url(page)
        finally:
            browser.close()
    return quotes


def escape_md(text: str) -> str:
    return text.replace("|", "\\|")


def save_markdown(quotes: list[Quote], path: Path, today: date) -> None:
    lines = [
        f"# 名言一覧（{today:%Y-%m-%d}）",
        "",
        f"- 取得元: {START_URL}",
        f"- 件数: {len(quotes)} 件",
        f"- スクリーンショット: [{path.with_suffix('.png').name}]({path.with_suffix('.png').name})",
        "",
        "| No. | 名言 | 著者 |",
        "| ---: | --- | --- |",
    ]
    for i, q in enumerate(quotes, 1):
        lines.append(f"| {i} | {escape_md(q.text)} | {escape_md(q.author)} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    setup_logging()
    today = date.today()
    OUTPUT_DIR.mkdir(exist_ok=True)
    md_path = OUTPUT_DIR / f"quotes_{today:%Y%m%d}.md"
    png_path = md_path.with_suffix(".png")
    try:
        quotes = scrape(START_URL, png_path)
    except (PlaywrightError, ScrapeError) as e:
        logger.error("接続エラーが発生したため終了します: %s", str(e).splitlines()[0])
        return 1
    save_markdown(quotes, md_path, today)
    logger.info("%d 件を保存しました: %s", len(quotes), md_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
