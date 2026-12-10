# Apify Store 판매용 Actor 4종

찬별 님(별빛데이터랩)의 Apify Store 수익화용 Actor 네 개. 전부 브라우저·프록시 없이 **순수 HTTP(httpx + BeautifulSoup + apify SDK 4.x)** 로만 동작해서 서버비가 액터 1회당 1센트 미만이다.

| | Actor 1 | Actor 2 | Actor 3 | Actor 4 |
|---|---|---|---|---|
| 폴더 | `shopify-ai-seo-auditor/` | `ai-crawler-schema-auditor/` | `hiring-signal-monitor/` | `link-preview-api/` |
| 스토어 이름 | Shopify SEO Audit: Can ChatGPT Read Your Store? | AI Crawler Check: Is Your Site Invisible to AI? | Job Board Tracker: Who's Hiring at Any Company? | Link Preview API: Broken Link Cards, Caught First |
| 하는 일 | 쇼피파이 스토어 진단 + 리드 등급 (+ `/products.json` 대비 가격·재고 불일치, 15종 크롤러, 봇 방화벽) | 아무 웹사이트의 AI 크롤러(15종)·llms.txt·JSON-LD 진단 (+ 봇 방화벽, Shopify 피드 대조, 사이트맵 죽은 링크) | 회사 도메인 → ATS 자동 탐지 → 전 직무 + 신규/마감 채용 변화 | URL → 링크 미리보기 1건(제목·설명·이미지 실측·파비콘·OG·트위터카드·oEmbed·schema·리다이렉트) |
| 과금 이벤트 | `store-audited` **$0.05 / 스토어** | `site-audited` **$0.05 / 사이트** | `company-scanned` **$0.05 / 회사** (실패·미탐지 무과금) | `preview-generated` **$0.01 / URL** (읽기 실패·빈 페이지 무과금) |
| 검증 대상 | coloradobushcraft.com → **85점(A)** | ai-schema-generator → **85점(A)**, coloradobushcraft → 79점(B) | stripe.com → Greenhouse 738개, notion.so → Ashby 172개 | github.com → 1200×630 이미지 실측, YouTube → oEmbed + VideoObject, brunch.co.kr → OG 이미지 404 발견 |
| 산출물 | 스토어당 레코드 1개 | 사이트당 도메인 레코드 1개 + 페이지 레코드 N개 | 회사당 회사 레코드 1개 + 직무 레코드 N개 | URL당 미리보기 레코드 1개 |
| 아이콘 | `icon-shopify-seo.png` | `icon-ai-crawler.png` | `icon-hiring-signal.png` | `icon-link-preview.png` |

## 폴더 구조

```
shopify-ai-seo-auditor/
  .actor/actor.json          # 액터 정의 (제목·설명·메모리)
  .actor/input_schema.json   # 입력 폼 (storeUrls, checkProductsCount, extractContact)
  Dockerfile                 # apify/actor-python:3.12
  requirements.txt
  src/main.py
  README.md                  # 스토어 상세 페이지에 그대로 노출되는 영문 문서
```

두 폴더 구조는 동일하다(입력 스키마만 다름).

## 배포 절차 (계정 생기면 이 순서대로)

1. `apify.com` 가입 → Console → **Settings → Integrations** 에서 API 토큰 발급.
2. 로컬에서 로그인:
   ```bash
   npm install -g apify-cli     # 또는 brew install apify-cli
   apify login                  # 토큰 붙여넣기
   ```
3. 액터 폴더에서 배포(빌드 + 푸시):
   ```bash
   cd monetization/apify-actors/shopify-ai-seo-auditor
   apify push                   # actor.json의 name으로 새 액터 생성 후 빌드
   ```
   `ai-crawler-schema-auditor`도 같은 방식으로 한 번 더.
4. Console에서 각 액터 → **Publishing → Monetization** 설정:

   | 항목 | Actor 1 | Actor 2 |
   |---|---|---|
   | 과금 모델 | Pay per event | Pay per event |
   | 주 이벤트 | `store-audited` = $0.05 | `site-audited` = $0.05 |
   | `apify-default-dataset-item` | **삭제** | **삭제** |
   | `apify-actor-start` | 기본값 유지 | 기본값 유지 |
   | 실행당 최소 최대비용 | $0.50 | $0.50 |

   이벤트 이름은 코드의 `Actor.charge("store-audited")` / `Actor.charge("site-audited")` 와 **정확히 같아야** 한다. 다르면 결제가 무시된다.
5. **Publish to Store** 신청 → 심사(보통 1~3일). 심사에서 보는 것: README 품질, 입력 예시, 실제 실행 성공, 요금 투명성 — 세 가지 모두 README에 들어가 있다.
6. 배포 후 한 번 테스트 실행해서 `store-audited`/`site-audited` 이벤트가 결제되는지 Console의 **Analytics → Revenue** 에서 확인.

## 로컬 실행

```bash
cd monetization/apify-actors/shopify-ai-seo-auditor
pip install -r requirements.txt
python3 src/main.py ../.local-test/actor1-input.json
# 결과: storage/datasets/default/000000001.json
```

로컬에서는 `Actor.charge()`가 경고만 남기고 넘어가므로(과금 없음) 실제 실행과 동일하게 동작한다. 테스트 입력 파일은 `monetization/apify-actors/.local-test/` 에 있다.

## 검증 결과 요약 (2026-12-10, v1.1.0)

- **Actor 1** — `https://www.coloradobushcraft.com/`
  - Shopify 확인(신호 6개), 상품 69개 추정(상품 사이트맵), 가격 $35~$60, 통화 USD, `/products.json` 공개
  - 홈페이지 JSON-LD 0개 → Product 스키마는 상품 페이지에만 있음(3/3), availability 3/3, AggregateRating·Breadcrumb 없음
  - **피드 대조**: 표본 3개 가격·재고 모두 일치(`productDataTruth.verdict: "match"`)
  - 15종 크롤러 전부 허용(답변 9 / 학습 6), 봇 방화벽 프로브 3종 all-served, llms.txt 존재하나 요약 블록 없음
  - `sales@coloradobushcraft.com` 발견 + MX 검증 성공, 소셜 3개
  - SEO 점수 **85(A)**, 리드 등급 B, 수정 우선순위 5건
  - 가짜 쇼피파이 스토어(로컬 서버)로 **가격 불일치($45 피드 vs $39 마크업) + 재고 불일치(InStock vs OutOfStock) + 표본 3종 중 변형가 상품 오탐 없음 + 봇 방화벽 403** 모두 검출 확인
  - 비쇼피파이 사이트(`ai-schema-generator`)를 넣으면 Shopify 아님·리드 C로 정상 분류 (68/C)
  - 죽은 도메인/403 사이트 → `status: "error"`, `seoScore: null`, robots는 계속 보고
- **Actor 2** — `https://shining-startree.github.io/ai-schema-generator/`
  - robots.txt를 하위 경로(`/ai-schema-generator/robots.txt`)에서 찾아냄, 15종 크롤러(답변 9/학습 6) 허용 확인
  - llms.txt·llms-full.txt 구조 검사(soft-404 구분), 봇 방화벽 3종 UA 프로브 = all-served, 사이트맵 13 URL 표본 3건 정상
  - AI 준비 점수 **100(A)**
  - `coloradobushcraft.com` → **75(B)**. Shopify `/llms.txt`(5,876B)는 요약 블록 없음으로 `present with issues`, 피드 대조 3/3 일치
  - 실제 차단 탐지: nytimes.com = 답변봇 7종 blocked + 학습봇 5종 별도 표기(오류 아님) + 방화벽 3/3 403,
    theguardian.com = ClaudeBot·Claude-SearchBot·Claude-User·PerplexityBot blocked + OAI-SearchBot은 200·Perplexity/Claude는 403(방화벽이 robots와 다름), openai.com = 전부 allowed
  - 403 사이트(nytimes) → `status: "error"`, 점수 null, **차단된 크롤러 목록은 그대로 보고**
- **단위 테스트**: Actor1 20건 / Actor2 22건 전부 통과 (`python -m unittest discover -s tests`, 네트워크 불필요)

## 남은 일

- Apify 계정 생성·약관 동의·배포·스토어 심사 신청은 찬별 님이 직접 해야 한다(계정·결제 주체 문제).
- 배포 후 첫 실행에서 남은 이슈가 있으면 `src/main.py`를 고쳐 다시 `apify push` 하면 된다.
