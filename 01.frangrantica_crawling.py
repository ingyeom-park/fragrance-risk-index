#!/usr/bin/env python3
"""Fragrantica 크롤러 (undetected_chromedriver 기반).

실행:
    python 01.frangrantica_crawling.py

목적:
- Fragrantica 향수 페이지를 크롤링해서 구조화된 CSV 데이터셋을 만든다.
- 블라인드 구매 위험지수 모델링에 들어갈 입력 데이터를 수집한다.

전체 단계:
1) 파일/폴더에서 seed URL 목록을 읽는다.
2) undetected Chrome 세션을 시작한다.
3) 재시도 + 랜덤 지연(jitter)으로 페이지를 방문한다.
4) Fragrantica 도메인 내부 링크를 수집하며 확장 탐색한다.
5) 향수 상세 페이지를 파싱해서 레코드로 정규화한다.
6) 결과 레코드를 CSV로 저장한다.

주요 입력:
- SEED_FILE (텍스트 파일 1개 또는 텍스트 파일 폴더)
  - 지원 형식:
    a) 한 줄에 URL 하나
    b) 파이썬 리스트 스타일: url_list = ["https://...", ...]

주요 출력:
- OUTPUT_CSV (UTF-8-SIG CSV)
- 향수 상세 페이지 1개당 1행
  (name, brand, accords, notes, vote map, rating, 리뷰 샘플)
"""

from __future__ import annotations

import csv
import json
import random
import re
import ast
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.support.ui import WebDriverWait

try:
    import undetected_chromedriver as uc
except ImportError as exc:
    raise SystemExit(
        "undetected_chromedriver가 필요합니다. 아래 명령으로 설치하세요: "
        "pip install undetected-chromedriver selenium beautifulsoup4"
    ) from exc


# =========================
# 사용자 설정
# =========================
SEED_FILE = Path("seed_urls.txt")
OUTPUT_CSV = Path("data/raw/fragrantica_perfumes.csv")

MAX_PAGES = 300
TIMEOUT_SEC = 25
RETRY_PER_URL = 2

MIN_DELAY_SEC = 1.8
MAX_DELAY_SEC = 3.6
HEADLESS = False
MAX_REVIEWS_PER_PAGE = 20

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_6) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.3 Safari/605.1.15",
]


def clean_text(value: str) -> str:
    """공백을 정규화한다.

    입력:
    - value: 원본 문자열
    출력:
    - 연속 공백이 1칸으로 정리된 trim 문자열
    """
    return re.sub(r"\s+", " ", value).strip()


def sleep_jitter(min_sec: float, max_sec: float) -> None:
    """고정 패턴 요청을 줄이기 위해 랜덤 시간만큼 대기한다.

    입력:
    - min_sec, max_sec: 대기 시간 범위(초)
    출력:
    - 없음 (부수효과: 실행 일시 정지)
    """
    if max_sec < min_sec:
        max_sec = min_sec
    time.sleep(random.uniform(min_sec, max_sec))


def to_absolute(base_url: str, href: str) -> Optional[str]:
    """href를 정규화된 절대 URL로 변환한다.

    입력:
    - base_url: 현재 페이지 URL
    - href: a 태그 href 원본 값
    출력:
    - 정규화된 절대 URL(쿼리/프래그먼트 제거) 또는 None
    """
    if not href or href.startswith("#") or href.startswith("javascript:"):
        return None
    abs_url = urljoin(base_url, href.strip())
    parsed = urlparse(abs_url)
    if parsed.scheme not in {"http", "https"}:
        return None
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def is_fragrantica_url(url: str) -> bool:
    """URL이 fragrantica.com 도메인인지 확인한다."""
    return "fragrantica.com" in urlparse(url).netloc.lower()


def is_perfume_url(url: str) -> bool:
    """URL이 향수 상세 페이지(/perfume/)인지 확인한다."""
    return "/perfume/" in urlparse(url).path.lower()


def _dedupe_keep_order(items: List[str]) -> List[str]:
    """처음 등장한 순서를 유지하며 중복을 제거한다."""
    seen: Set[str] = set()
    out: List[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _read_seed_urls_from_python_list(raw: str) -> List[str]:
    """파이썬 리스트 스타일 seed 파일을 파싱한다.

    입력:
    - raw: 파일 전체 텍스트
    출력:
    - URL 리스트 (형식 불일치 시 빈 리스트)
    """
    match = re.search(r"=\s*(\[[\s\S]*\])", raw)
    if not match:
        return []
    try:
        data = ast.literal_eval(match.group(1))
    except (ValueError, SyntaxError):
        return []
    if not isinstance(data, list):
        return []
    return [
        clean_text(x)
        for x in data
        if isinstance(x, str) and clean_text(x).startswith("http")
    ]


def read_seed_urls(path: Path) -> List[str]:
    """파일 또는 폴더에서 seed URL 목록을 읽는다.

    입력:
    - path: 파일 경로 또는 폴더 경로
    출력:
    - 중복 제거된 URL 리스트

    동작:
    - 폴더면: 내부 *.txt 파일을 모두 읽어 합친다.
    - 파일이면: (1) 한 줄 URL 형식을 먼저 시도하고,
      비어 있으면 (2) python-list 형식을 시도한다.
    """
    if not path.exists():
        raise SystemExit(f"seed 파일을 찾을 수 없습니다: {path}")
    if path.is_dir():
        all_urls: List[str] = []
        for txt_file in sorted(path.glob("*.txt")):
            all_urls.extend(read_seed_urls(txt_file))
        return _dedupe_keep_order(all_urls)

    raw = path.read_text(encoding="utf-8")
    urls: List[str] = []

    # 1) 일반 텍스트 형식: 한 줄에 URL 하나
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("http"):
            urls.append(line)

    # 2) 파이썬 리스트 형식: url_list = [ ... ]
    if not urls:
        urls = _read_seed_urls_from_python_list(raw)

    return _dedupe_keep_order(urls)


def build_driver():
    """탐지 회피에 유리한 기본 옵션으로 undetected Chrome 드라이버를 생성한다.

    입력:
    - 전역 설정값(HEADLESS, TIMEOUT_SEC, USER_AGENTS)
    출력:
    - 초기화된 Chrome WebDriver 인스턴스
    """
    options = uc.ChromeOptions()
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(f"--user-agent={random.choice(USER_AGENTS)}")
    if HEADLESS:
        options.add_argument("--headless=new")

    driver = uc.Chrome(options=options, headless=HEADLESS, use_subprocess=True)
    driver.set_page_load_timeout(TIMEOUT_SEC)
    return driver


def human_scroll(driver) -> None:
    """페이지 로딩 후 사람처럼 가벼운 랜덤 스크롤을 수행한다.

    입력:
    - driver: Selenium WebDriver
    출력:
    - 없음 (부수효과: 브라우저 스크롤 이벤트 발생)
    """
    for _ in range(random.randint(1, 3)):
        pixels = random.randint(300, 900)
        driver.execute_script("window.scrollBy(0, arguments[0]);", pixels)
        time.sleep(random.uniform(0.2, 0.7))


def fetch_html(driver, url: str) -> Optional[str]:
    """재시도 로직을 포함해 페이지 HTML을 가져온다.

    입력:
    - driver: Selenium WebDriver
    - url: 대상 페이지 URL
    출력:
    - page_source HTML 문자열 또는 None(재시도 모두 실패)
    """
    for attempt in range(RETRY_PER_URL + 1):
        try:
            driver.get(url)
            WebDriverWait(driver, TIMEOUT_SEC).until(
                lambda d: d.execute_script("return document.readyState") == "complete"
            )
            human_scroll(driver)
            return driver.page_source
        except (TimeoutException, WebDriverException):
            if attempt >= RETRY_PER_URL:
                return None
            sleep_jitter(2.5, 4.2)
    return None


def extract_links(html: str, current_url: str) -> Set[str]:
    """한 페이지에서 Fragrantica 링크를 추출하고 정규화한다.

    입력:
    - html: 페이지 소스
    - current_url: 상대경로 해석 기준이 되는 현재 URL
    출력:
    - 정규화된 절대 URL 집합(set)
    """
    soup = BeautifulSoup(html, "html.parser")
    out: Set[str] = set()
    for tag in soup.select("a[href]"):
        abs_url = to_absolute(current_url, tag.get("href", ""))
        if abs_url and is_fragrantica_url(abs_url):
            out.add(abs_url)
    return out


def first_text(soup: BeautifulSoup, selectors: List[str]) -> str:
    """selector 우선순위대로 첫 번째 비어있지 않은 텍스트를 반환한다.

    입력:
    - soup: 파싱된 HTML
    - selectors: 우선순위 순 CSS selector 리스트
    출력:
    - 첫 매칭 텍스트, 없으면 빈 문자열
    """
    for selector in selectors:
        node = soup.select_one(selector)
        if not node:
            continue
        text = clean_text(node.get_text(" ", strip=True))
        if text:
            return text
    return ""


def list_text(soup: BeautifulSoup, selectors: List[str]) -> List[str]:
    """selector 우선순위대로 첫 번째 비어있지 않은 텍스트 리스트를 반환한다.

    입력:
    - soup: 파싱된 HTML
    - selectors: 우선순위 순 CSS selector 리스트
    출력:
    - 텍스트 리스트, 없으면 빈 리스트
    """
    for selector in selectors:
        nodes = soup.select(selector)
        values = [clean_text(node.get_text(" ", strip=True)) for node in nodes]
        values = [value for value in values if value]
        if values:
            return values
    return []


def parse_count_map(page_text: str, keys: Iterable[str]) -> Dict[str, Optional[int]]:
    """페이지 텍스트에서 라벨별 카운트 숫자를 추출한다.

    입력:
    - page_text: 페이지 가시 텍스트를 평탄화한 문자열
    - keys: 추출할 라벨 목록 (예: love, like, dislike)
    출력:
    - {라벨: 정수 카운트 또는 None} 딕셔너리
    """
    result: Dict[str, Optional[int]] = {}
    normalized = " ".join(page_text.lower().split())
    for key in keys:
        pattern = rf"\b{re.escape(key)}\b\D{{0,16}}(\d[\d,]*)"
        match = re.search(pattern, normalized)
        result[key] = int(match.group(1).replace(",", "")) if match else None
    return result


def parse_perfume_page(url: str, html: str) -> Dict[str, object]:
    """향수 상세 페이지 1개를 구조화된 레코드로 파싱한다.

    입력:
    - url: 향수 상세 페이지 URL
    - html: 페이지 소스
    출력:
    - 단일 향수 레코드(dict)
    """
    soup = BeautifulSoup(html, "html.parser")
    page_text = soup.get_text(" ", strip=True)

    title = first_text(soup, ["h1", "title"])
    if not title:
        og_title = soup.select_one("meta[property='og:title']")
        title = clean_text(og_title.get("content", "")) if og_title else ""

    brand = first_text(
        soup,
        [".brand a", ".cell.small-12.medium-6 a[href*='/designers/']", "a[href*='/designers/']"],
    )
    accords = list_text(soup, [".accord-bar", ".accord-box", "[class*='accord']"])
    top_notes = list_text(soup, ["[id*='pyramid'] .top a", ".pyramid-top a", "[data-type*='top'] a"])
    middle_notes = list_text(
        soup,
        ["[id*='pyramid'] .middle a", ".pyramid-middle a", "[data-type*='middle'] a"],
    )
    base_notes = list_text(soup, ["[id*='pyramid'] .base a", ".pyramid-base a", "[data-type*='base'] a"])

    reaction_votes = parse_count_map(page_text, ["love", "like", "okay", "dislike", "hate"])
    longevity_votes = parse_count_map(
        page_text,
        ["very weak", "weak", "moderate", "long lasting", "eternal"],
    )
    sillage_votes = parse_count_map(page_text, ["intimate", "moderate", "strong", "enormous"])

    rating_value = None
    rating_count = None
    rating_match = re.search(r"rating\D{0,20}(\d\.\d{1,2})", page_text.lower())
    count_match = re.search(r"(\d[\d,]*)\s+votes", page_text.lower())
    if rating_match:
        rating_value = float(rating_match.group(1))
    if count_match:
        rating_count = int(count_match.group(1).replace(",", ""))

    review_nodes = soup.select(".review-item, .cell.fr-review, [class*='review']")
    reviews: List[str] = []
    for node in review_nodes:
        text = clean_text(node.get_text(" ", strip=True))
        if len(text) >= 40:
            reviews.append(text)
        if len(reviews) >= MAX_REVIEWS_PER_PAGE:
            break

    return {
        "url": url,
        "scraped_at_utc": datetime.now(timezone.utc).isoformat(),
        "name": title,
        "brand": brand,
        "accords": accords,
        "top_notes": top_notes,
        "middle_notes": middle_notes,
        "base_notes": base_notes,
        "reaction_votes": reaction_votes,
        "longevity_votes": longevity_votes,
        "sillage_votes": sillage_votes,
        "rating_value": rating_value,
        "rating_count": rating_count,
        "reviews_sample": reviews,
    }


def serialize_cell(value: object) -> str:
    """레코드 값을 CSV 저장 가능한 문자열로 변환한다.

    입력:
    - value: scalar/list/dict/None
    출력:
    - 직렬화된 문자열 (list/dict는 JSON 문자열)
    """
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def save_csv(records: List[Dict[str, object]], output_path: Path) -> None:
    """파싱된 레코드 리스트를 CSV로 저장한다.

    입력:
    - records: 향수 레코드(dict) 리스트
    - output_path: 출력 CSV 경로
    출력:
    - 없음 (부수효과: 파일 생성/덮어쓰기)
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not records:
        output_path.write_text("", encoding="utf-8")
        return

    fieldnames = list(records[0].keys())
    with output_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in records:
            writer.writerow({k: serialize_cell(v) for k, v in row.items()})


def crawl(seed_urls: List[str]) -> List[Dict[str, object]]:
    """핵심 크롤링 루틴.

    입력:
    - seed_urls: 크롤링 시작 URL 리스트
    출력:
    - 파싱 완료된 향수 레코드 리스트

    단계:
    - A: 큐/상태/드라이버 초기화
    - B: MAX_PAGES 제한 내에서 큐 순회
    - C: 현재 URL HTML 가져오기
    - D: 향수 상세 페이지면 파싱 후 저장
    - E: 다음 링크 추출 후 큐에 추가
    - F: 드라이버 종료 후 결과 반환
    """
    queue: deque[str] = deque(seed_urls)
    visited: Set[str] = set()
    seen_perfume_urls: Set[str] = set()
    records: List[Dict[str, object]] = []

    driver = build_driver()
    try:
        driver.get("https://www.fragrantica.com")
        sleep_jitter(2.0, 4.0)

        while queue and len(visited) < MAX_PAGES:
            url = queue.popleft()
            if url in visited or not is_fragrantica_url(url):
                continue
            visited.add(url)

            html = fetch_html(driver, url)
            if not html:
                continue

            if is_perfume_url(url) and url not in seen_perfume_urls:
                records.append(parse_perfume_page(url, html))
                seen_perfume_urls.add(url)
                print(f"[perfume] {len(records)} | {url}")

            for link in extract_links(html, url):
                if link in visited:
                    continue
                if is_perfume_url(link) and link not in seen_perfume_urls:
                    queue.append(link)
                    continue
                if any(token in link.lower() for token in ["/designers/", "/search/", "?p=", "/index."]):
                    queue.append(link)

            sleep_jitter(MIN_DELAY_SEC, MAX_DELAY_SEC)
    finally:
        driver.quit()

    return records


# =========================
# 스크립트 실행부
# =========================
# 최종 입력:
# - SEED_FILE (파일 또는 폴더)
# 최종 출력:
# - OUTPUT_CSV (향수 페이지 1개당 1행)
seed_urls = read_seed_urls(SEED_FILE)
if not seed_urls:
    raise SystemExit(f"seed 파일이 비어 있습니다: {SEED_FILE}")

print(f"[시작] 시드 수={len(seed_urls)} | 최대 페이지={MAX_PAGES} | headless={HEADLESS}")
rows = crawl(seed_urls)
save_csv(rows, OUTPUT_CSV)
print(f"[완료] 수집된 향수 수={len(rows)}")
print(f"[완료] CSV 저장 경로={OUTPUT_CSV}")
