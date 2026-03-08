import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
import time
import random
import pandas as pd
import os

# 대상 브랜드 리스트 (Fragrantica URL 슬러그 기준, 롯데·신세계·현대·갤러리아 4대 백화점 입점 브랜드)
raw_brands = [
	"Chanel",
	"Christian-Dior",
	"Hermes",
	"Yves-Saint-Laurent",
	"Louis-Vuitton",
	"Gucci",
	"Guerlain",
	"Maison-Francis-Kurkdjian",
	"Parfums-de-Marly",
	"By-Kilian",
	"Frederic-Malle",
	"Ex-Nihilo",
	"Penhaligon-s",
	"Maison-Margiela",
	"Tom-Ford",
	"Le-Couvent-des-Minimes",
	"Goutal",
	"Trudon",
	"Buly-1803",
	"Santa-Maria-Novella",
	"Giorgio-Armani",
	"Celine",
	"Van-Cleef-Arpels",
	"Burberry",
	"Bvlgari",
	"Estee-Lauder",
	"Givenchy",
	"Chloe",
	"Acqua-di-Parma",
	"Jo-Malone-London",
	"Jo-Loves",
	"Diptyque",
	"Byredo",
	"Aesop",
	"Creed",
	"Le-Labo",
	"Kiehl-s",
	"Sisley",
	"Ormonde-Jayne",
	"Lush",
	"Liquides-Imaginaires",
]

OUTPUT_FILE = "perfume_links_all.csv"

def create_driver():
	options = uc.ChromeOptions()
	options.add_argument(r"--user-data-dir=C:\Users\Administrator\AppData\Local\Google\Chrome\User Data\TempProfile")
	options.add_argument("--no-sandbox")
	options.add_argument("--disable-dev-shm-usage")
	driver = uc.Chrome(options=options, version_main=145)
	driver.set_window_size(1366, 768)
	return driver

start_idx = 0
batch_size = 15

OUTPUT_FILE = "perfume_links_all.csv"

# 이어하기: 기존 파일 있으면 완료된 브랜드 건너뜀
if os.path.exists(OUTPUT_FILE):
	done_df = pd.read_csv(OUTPUT_FILE, encoding="utf-8-sig")
	done_brands = done_df["향수브랜드"].unique().tolist()
	all_perfume_links = done_df.to_dict("records")
	raw_brands = [b for b in raw_brands if b not in done_brands]
	print(f">>> 이어하기 모드: {len(done_brands)}개 브랜드 완료, {len(raw_brands)}개 남음\n")
else:
	all_perfume_links = []
	print(">>> 처음부터 시작\n")

summary_report = []

try:
	for i in range(start_idx, len(raw_brands), batch_size):
		batch_num = (i // batch_size) + 1
		current_batch_brands = raw_brands[i:i + batch_size]

		driver = create_driver()
		print(f"\n{'='*20} 배치 {batch_num} 시작 ({i+1} ~ {min(i+batch_size, len(raw_brands))}) {'='*20}")

		for idx, brand in enumerate(current_batch_brands, 1):
			global_pos = i + idx
			brand_url = f"https://www.fragrantica.com/designers/{brand}.html"

			print(f"\n[{global_pos}/{len(raw_brands)}] 접속 중: {brand}")

			try:
				driver.get(brand_url)
				time.sleep(random.uniform(5.0, 8.0))

				# 차단 확인
				if "Too Many Requests" in driver.page_source or "429" in driver.title:
					print(f"!!! [중단] {brand}에서 429 차단 발생. 현재 위치: {global_pos}번")
					summary_report.append({"no": global_pos, "brand": brand, "status": "BLOCKED (429)"})
					time.sleep(300)
					break

				# 404 확인
				if "page not found" in driver.title.lower() or "404" in driver.title:
					print(f"  └ [실패] {brand}: 404")
					summary_report.append({"no": global_pos, "brand": brand, "status": "FAIL (404)"})
					continue

				# 링크 수집 (전체, 상한 없음)
				container = driver.find_element(By.XPATH, '//*[@id="list-view"]')
				anchors = container.find_elements(By.TAG_NAME, "a")

				current_count = 0
				seen_hrefs = set()
				for a in anchors:
					href = a.get_attribute('href')
					full_text = a.text.strip()
					if href and "/perfume/" in href and href not in seen_hrefs:
						seen_hrefs.add(href)
						lines = full_text.split('\n')
						p_name = lines[0].strip() if len(lines) >= 1 else a.get_attribute('title')
						raw_year = lines[2].strip() if len(lines) >= 3 else ""
						p_year = raw_year if raw_year.isdigit() else ""
						all_perfume_links.append({
							"향수브랜드": brand,
							"향수 이름": p_name,
							"년도": p_year,
							"링크": href
						})
						current_count += 1

				print(f"  └ [성공] {current_count}개 추출 완료")
				summary_report.append({"no": global_pos, "brand": brand, "status": f"SUCCESS ({current_count})"})

				# 브랜드 하나 완료할 때마다 누적 덮어쓰기
				pd.DataFrame(all_perfume_links).to_csv(OUTPUT_FILE, index=False, encoding="utf-8-sig")
				pd.DataFrame(summary_report).to_csv("crawling_summary_report.csv", index=False, encoding="utf-8-sig")

				time.sleep(random.uniform(3.0, 5.0))

			except Exception as e:
				print(f"  └ [에러] {brand}: {str(e)[:80]}...")
				summary_report.append({"no": global_pos, "brand": brand, "status": "ERROR"})
				continue

		driver.quit()

finally:
	print(f"\n{'='*20} 최종 작업 요약 {'='*20}")
	if summary_report:
		report_df = pd.DataFrame(summary_report)
		print(report_df.to_string(index=False))
		report_df.to_csv("crawling_summary_final.csv", index=False, encoding="utf-8-sig")
	print(f"\n>>> 완료. 총 {len(all_perfume_links)}개 링크 저장: {OUTPUT_FILE}")