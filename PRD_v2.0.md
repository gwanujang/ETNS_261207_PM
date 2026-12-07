# PRD v2.0: 세법·급여 기준 변경 추적 + 연말정산 검수·수정 + ESRM 히스토리 (MVP)

- 문서 버전: v2.0 / 작성일: 2026-12-07
- 이전 문서: `PRD.md`(v1.1). v2.0은 v1.1의 원칙(샘플값 표시, 수치 하드코딩 금지, 원본 보존, append-only 감사 로그, 개인정보 마스킹)을 이어받는다. 범위가 겹치면 **v2.0이 우선**한다.
- 기술 스택: Python 3.11+, **Flask 3**, **SQLite**(단일 파일 DB), openpyxl, APScheduler, requests, jsonschema, pytest
- 저장 폴더: `C:\Users\etners\Desktop\(프로젝트) 페이롤 자동화`
- 고정 문구(모든 화면 하단): **"본 서비스는 검수 보조 도구이며 최종 판단과 책임은 담당자에게 있습니다."**

### v1.1 대비 주요 변경
| 영역 | v1.1 | v2.0 |
|------|------|------|
| 변경 감지 출처 | RSS·HTML·뉴스 크롤링 + 키워드 분류 | **법제처 신구법 비교 API + 국회 의안정보 API**의 구조화 필드(공포일·시행일·의결 상태)로 판정 |
| 알림 | 매일 아침 브리핑 | **단계가 바뀔 때만** 알림 |
| 기준 반영 | 구조화 값 있으면 자동 반영 / 승인 | **AI 룰 변경안 → 관리자 승인 → 회귀 테스트 통과 → 반영**. 자동 반영은 선택 옵션(기본 OFF) |
| 이력 확인 | 날짜별 브리핑 | **리플레이 모드**(과거 개정 이력을 날짜순 재생) |
| 검수 룰 | 공제 항목별 14개 + 4유형 | **국세청 연말정산 오답노트 기반 시드 룰 15개** |
| 재검수 | 없음 | **기준 DB 새 버전 반영 시 영향 문서 자동 재검수**, 결과가 달라진 문서만 알림 |
| 외부 연동 | 없음 | **ESRM 어댑터**(MVP는 모의 ESRM 테이블), 처리 메타데이터만 기록 |
| 사용자 | 단일 사용자, 로그인 없음 | 로컬 계정 + 역할 2종(담당자·관리자). 승인자 기록과 ESRM 기록에 필요 |

---

## 1. 목적

### 1.1 배경
- 세법·급여 기준은 매년 개정되지만, 개정이 **어느 단계**(발의·의결·공포·시행)에 있고 **어느 귀속연도**부터 적용되는지 담당자가 직접 추적한다. 확정 전 내용이 반영되거나, 확정된 내용이 누락되는 일이 생긴다.
- 연말정산 결과 엑셀은 담당자가 눈으로 검토한다. 국세청이 매년 공개하는 '연말정산 오답노트'의 대표 오류(부양가족 요건 위반, 중복 공제, 기본공제 대상이 아닌 가족의 지출 공제 등)가 반복된다.
- 처리 이력이 ESRM 요청 건과 연결되지 않아, 고객사 문의 시 "언제·어떤 기준으로·누가 승인해 고쳤는지" 추적하기 어렵다.

### 1.2 서비스 정의
1. 공식 API로 개정 항목을 **5단계(감지·후보·의결·확정·시행)**로 추적하고 **단계가 바뀔 때만** 알린다.
2. **확정**된 변경만 기준 DB에 반영한다. AI가 룰 변경안을 쓰고, 관리자가 승인하고, 회귀 테스트를 통과해야 새 버전이 된다. 버전 관리·롤백을 지원한다.
3. 연말정산 결과 엑셀(1개 양식)을 **코드와 룰로** 검수하고, 오류마다 위치·설명·근거·수정 제안·신뢰도를 담은 리포트를 만든다.
4. 수정은 기본적으로 **"이렇게 수정할까요?"**라고 묻고 승인한 것만 반영한다. 자동 수정은 사용자가 켤 때만, 안전 조건을 만족하는 오류에만 적용한다.
5. 기준이 바뀌면 그 룰로 검수했던 문서를 **자동 재검수**하고, 결과가 달라진 문서만 알린다.
6. 모든 처리 이벤트를 **ESRM 요청 번호 단위**로 기록한다. ESRM에는 개인정보 없이 메타데이터만 보낸다.

### 1.3 목표 / 성공 기준
| # | 목표 | 성공 기준 |
|---|------|-----------|
| G1 | 단계 판정의 근거성 | 모든 단계 전환에 API 원천 필드(의안번호·처리 상태·공포일·시행일) 근거가 저장됨. LLM으로 단계를 판정한 건 0건 |
| G2 | 확정 변경만 반영 | '확정' 미만 단계 항목으로 기준 DB 버전이 생성된 건 0건 |
| G3 | 안전한 반영 | 회귀 테스트 미통과 상태로 활성화된 기준 버전 0건 |
| G4 | 결정적 검수 | 같은 파일 + 같은 기준 버전 → 같은 결과 해시 |
| G5 | 근거 있는 수정안 | 룰 ID·버전·공식 출처가 없는 수정 제안 0건 |
| G6 | 원본 보존 | 원본 파일 SHA-256이 처리 전후 동일 |
| G7 | 영향 재검수 | 기준 반영 후 영향 문서 100% 재검수, 결과가 달라진 문서만 알림 |
| G8 | ESRM 개인정보 0 | ESRM 기록에서 주민번호·성명·사번 패턴 검출 0건(자동 테스트) |
| G9 | 오프라인 시연 | 외부 API·LLM 없이 샘플 모드로 전 기능 시연 가능 |

### 1.4 원칙
1. **세법 수치를 임의로 만들지 않는다.** 시드 기준값은 전부 `샘플값(검증 필요)`으로 표시하고, 관리자가 공식 출처를 입력해야 검증 완료로 바뀐다.
2. **계산·판정은 코드와 룰**로만 한다. LLM은 (a) 오류 설명 문구, (b) 확정 개정에 대한 룰 변경안 **초안** 작성에만 쓴다. LLM 결과는 판정·수치에 직접 들어가지 않으며, 키가 없으면 템플릿으로 대체한다.
3. 원본 파일은 수정하지 않는다. 수정본은 항상 새 파일이다.
4. 기준 DB는 덮어쓰지 않는다. 변경은 새 버전, 롤백도 새 버전이다.
5. 외부 시스템(법제처, 국회, LLM, ESRM)은 모두 **어댑터**로 분리하고, 각각 모의(Mock) 구현을 둔다.

### 1.5 범위
- **포함**: 개정 항목 추적 보드, 단계 전환 알림, AI 룰 변경안·승인·회귀 테스트, 기준 DB 버전·롤백, 리플레이 모드, 엑셀 1개 양식 검수(시드 룰 15개), 확인 후 수정·자동 수정, 변경 이력 시트·되돌리기, 영향 문서 재검수, ESRM 히스토리(모의 테이블), 감사 로그.
- **제외(후속 단계)**: 여러 엑셀 양식, 홈택스 연동, 급여 계산 대체, 실제 ESRM API 연동, 메일·메신저 알림 채널, 다단계(2인) 승인.

---

## 2. 사용자와 역할

| 역할 | 설명 | 주요 권한 |
|------|------|-----------|
| 담당자(operator) | 급여·연말정산 실무자 | 문서 업로드·검수, 수정 승인/건너뛰기/되돌리기, 자동 수정 설정(본인 작업 범위), 히스토리 조회 |
| 관리자(admin) | 기준 DB 책임자 | 담당자 권한 + 룰 변경안 승인·반려, 기준 버전 활성화·롤백, 자동 반영 옵션, 출처 API 설정, 시드값 검증 처리 |

- MVP 인증: 로컬 계정(`users` 테이블, 비밀번호 해시 `werkzeug.security`), 세션 로그인. 127.0.0.1 바인딩 기본.
- 초기 계정은 `scripts/init_db.py`가 만들고, 첫 로그인 시 비밀번호 변경을 강제한다.

---

## 3. 사용자 시나리오

### S1. 개정 항목 추적과 알림
1. 스케줄러(기본: 매일 07:00, 설정 가능)가 법제처·국회 API를 조회한다.
2. 소득세법·조세특례제한법 및 각 시행령·시행규칙 관련 의안·개정이 **새로 감지**되거나 **단계가 바뀐** 항목만 알림 센터에 뜬다. 단계 변화가 없으면 알림이 없다.
3. 담당자는 추적 보드(칸반: 감지·후보·의결·확정·시행)에서 항목별 공포일·시행일·적용 귀속연도·영향 룰을 확인한다.

### S2. 확정 개정을 기준 DB에 반영
1. 항목이 '확정'이 되면 시스템이 **룰 변경안**을 만든다(AI 초안, 키 없으면 템플릿 + 빈 값).
2. 관리자가 변경안 화면에서 현재 값→제안 값 diff, 근거(신구법 비교 조문)를 보고 값을 수정·승인한다.
3. 승인하면 **회귀 테스트**가 자동 실행된다. 통과하면 새 기준 버전이 활성화되고, 실패하면 반영이 막히고 실패 케이스가 표시된다.
4. 반영 후 **영향 문서 재검수**가 실행되고, 결과가 달라진 문서만 담당자에게 알린다.
5. 잘못 반영되었으면 기준 버전 이력에서 롤백한다(새 버전으로 복제, 롤백도 회귀 테스트·재검수 대상).

### S3. 연말정산 결과 검수
1. 담당자가 ESRM 요청 번호(모의 ESRM 목록에서 선택)와 귀속연도를 고르고 엑셀을 업로드한다.
2. 시드 룰 15개로 검수하고 리포트를 보여준다. ESRM에 `검수 요청`·`검수 완료` 이벤트가 기록된다.
3. 오류 카드마다 "B사 정산결과 시트 H12의 의료비 공제액이 기본공제 대상이 아닌 형제(연소득 초과)의 지출을 포함합니다. 해당 지출을 제외한 1,200,000원으로 수정할까요?" 같은 질문과 `[수정] [건너뛰기] [근거 보기]`가 있다.
4. 승인한 것만 수정본(`원본명_v2.xlsx`)에 반영되고 '변경 이력' 시트가 추가된다. 항목별 되돌리기가 된다.

### S4. 자동 수정
1. 담당자가 설정에서 자동 수정을 켠다.
2. 다음 검수부터 안전 조건을 만족하는 오류(예: 합계 오류, 형식 오류)만 즉시 수정되고, 공제 요건 판단 오류·고액·저신뢰도 건은 '확인 대기'로 남는다.

### S5. 리플레이
1. 관리자가 리플레이 모드에서 기간(예: 2024-01-01 ~ 2026-12-31)을 고른다.
2. 재생하면 날짜순으로 개정 항목의 단계 이동과 기준 DB 버전 변경이 보드와 타임라인에 나타난다. 일시정지·단계 이동·속도 조절이 된다.
3. 특정 날짜에서 멈추면 그 날짜 기준의 보드 상태와 기준값을 볼 수 있다(읽기 전용).

### S6. ESRM 히스토리 조회
1. 고객사 문의가 오면 히스토리 화면에서 요청 번호·고객사·기간으로 조회한다.
2. 요청 건별 타임라인(검수 요청 → 검수 완료 → 수정 승인 → 기준 반영 → 재검수)과 건수·오류 유형·룰 버전·승인자를 확인한다.

---

## 4. 기능 요구사항

우선순위: **P0** 필수 / **P1** 권장.

### 4.1 [모듈 1] 세법·급여 기준 변경 추적 및 기준 DB 관리

#### 4.1.1 출처 어댑터
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-T1 | `LawSourceAdapter` 인터페이스: `fetch_changes(since) -> list[RawLawEvent]`. 구현체 ① `MoleqApiAdapter`(법제처 국가법령정보 공동활용 Open API의 **신구법 비교** 목록·본문), ② `AssemblyBillApiAdapter`(국회 열린국회정보 **의안정보** API), ③ `SampleLawAdapter`(`data/sample_law_events/*.json`). | P0 |
| FR-T2 | API 인증키(법제처 OC, 국회 KEY)와 서비스 ID·엔드포인트는 `config/sources.json` + 환경 변수로 관리한다. 코드에 하드코딩하지 않는다. 엔드포인트·필드명은 개발 착수 시 공식 가이드로 확인하고 매핑 파일(`config/source_field_map.json`)에 둔다. | P0 |
| FR-T3 | 추적 대상 법령은 설정으로 관리한다. 기본값: 소득세법, 소득세법 시행령, 소득세법 시행규칙, 조세특례제한법, 조세특례제한법 시행령. | P0 |
| FR-T4 | 수집 실패는 출처별로 격리한다(한 출처 실패가 다른 출처·검수 기능을 막지 않음). 실패 사유·마지막 성공 시각을 화면에 표시. 재시도 3회(지수 백오프). | P0 |
| FR-T5 | 원천 응답(JSON/XML)은 `law_raw_events`에 원문 그대로 저장해 판정 근거로 남긴다. 같은 원천 키(의안번호 또는 법령ID+공포번호) + 내용 해시로 중복을 막는다. | P0 |

#### 4.1.2 개정 항목과 5단계 분류
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-T6 | 원천 이벤트를 **개정 항목(amendment_item)** 단위로 묶는다. 연결 키: 국회 의안번호 ↔ 법제처 공포 법령(법령명 + 공포번호). 시행령·시행규칙은 법제처 입법예고/공포 기준으로 독립 항목. | P0 |
| FR-T7 | 단계는 **원천 필드 기반 규칙**으로만 판정한다(아래 표). 판정 규칙은 `config/stage_rules.json`에 두고 코드는 해석기만 가진다. | P0 |
| FR-T8 | **확정** 조건: 공포일·시행일·**적용 귀속연도** 3개 모두 확인. 적용 귀속연도는 부칙의 적용례에서 관리자가 확인·입력하며(자동 추출값은 '제안'으로만 표시), 입력 전까지 '의결' 또는 '확정 보류' 사유를 표시한다. | P0 |
| FR-T9 | **시행** 전환: 확정 항목의 시행일 ≤ 오늘이면 '시행'. 귀속연도 기준 적용 시점(예: 해당 연도 1월 1일 이후 발생 소득분)도 함께 표시. | P0 |
| FR-T10 | 단계는 앞으로만 이동하는 것이 기본이다. 폐기·철회·대안반영폐기 등은 **종결(closed)** 상태로 표시하고 보드에서 별도 열(접힘)로 둔다. 역방향 전환이 필요한 경우(원천 데이터 정정)는 관리자 수동 전환 + 사유 필수. | P0 |
| FR-T11 | 각 항목에 **영향 룰** 추천: 개정 조문 번호 ↔ 기준 DB 파라미터의 `source_ref`(조문) 매핑으로 결정적으로 찾는다. 매핑에 없으면 '영향 룰 미지정'으로 두고 관리자가 지정. | P0 |
| FR-T12 | 추적 보드: 5단계 칸반 + 종결 열. 카드 표시: 법령명, 개정 요지(신구 조문 요약), 의안번호/공포번호, 공포일, 시행일, 적용 귀속연도, 영향 룰, 마지막 단계 변경일. 필터: 법령, 귀속연도, 영향 룰, 단계. | P0 |

**단계 판정 규칙(기본값, `config/stage_rules.json`)**

| 단계 | 코드 | 판정 근거(원천 필드) |
|------|------|----------------------|
| 감지 | `detected` | 국회 의안 접수(발의일 존재) 또는 법제처 입법예고 확인 |
| 후보 | `candidate` | 소관위원회 의결(대안 포함) 또는 정부 개정안 입법예고 종료·국무회의 상정 예정 |
| 의결 | `passed` | 국회 본회의 의결(법률) 또는 국무회의 의결(시행령) |
| 확정 | `confirmed` | 공포 확인(법제처 공포일·공포번호) + 시행일 + 적용 귀속연도 모두 존재 |
| 시행 | `effective` | 확정 + 시행일 ≤ 오늘 |
| 종결 | `closed` | 폐기, 철회, 임기만료폐기, 대안반영폐기 |

#### 4.1.3 단계 전환 알림
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-T13 | 알림은 **신규 감지 또는 단계가 바뀐 경우에만** 생성한다. 같은 (항목, 도착 단계)는 한 번만 알린다(유니크 제약). 단계 변화 없는 재수집은 알림 없음. | P0 |
| FR-T14 | 알림 내용: 항목명, 이전 단계 → 새 단계, 근거 필드(예: "공포일 2026-12-24, 공포번호 제xxxxx호"), 영향 룰, 바로가기 링크. | P0 |
| FR-T15 | 알림 채널은 `Notifier` 인터페이스로 분리. MVP는 **앱 내 알림 센터**(읽음/안읽음, 역할별 수신). 메일·메신저는 후속 단계. | P0 |
| FR-T16 | 알림 수신 설정: 단계별 수신 여부(예: 감지는 끄고 의결·확정·시행만 받기), 법령별 구독. | P1 |

#### 4.1.4 AI 룰 변경안 → 관리자 승인 → 회귀 테스트 → 반영
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-T17 | 항목이 '확정'이 되면 영향 룰마다 **룰 변경안(rule_change_proposal)**을 `draft`로 만든다. 확정 미만 단계에서는 변경안을 만들지 않는다. | P0 |
| FR-T18 | 변경안 초안 작성자는 `ProposalDrafter` 인터페이스: ① `LlmProposalDrafter` — 신구법 조문 텍스트와 현재 파라미터(JSON)를 주고 **JSON 스키마에 맞는 diff**(`[{param_key, current, proposed, source_ref, rationale}]`)만 받는다. 스키마 검증 실패 시 폐기. ② `TemplateProposalDrafter` — 키가 없을 때, 영향 파라미터 목록과 빈 제안 값으로 초안 생성. | P0 |
| FR-T19 | AI가 제안한 수치는 화면에 **"AI 제안(검증 필요)"** 배지로 표시한다. 관리자가 신구법 원문과 대조해 값을 확정·수정해야 승인 버튼이 활성화된다(제안 값 각각 '확인' 체크 필수). | P0 |
| FR-T20 | 승인 시 적용 정보 입력: 적용 귀속연도, 시행일, 근거(조문·공포번호·URL). 근거가 빈 값이면 승인 불가. | P0 |
| FR-T21 | 승인되면 **회귀 테스트**를 실행한다: ① 룰별 골든 케이스(`regression_cases`: 입력 → 기대 판정/기대 값) 전체, ② 고정 샘플 문서 세트(`data/regression_docs/*.xlsx`)의 기대 결과 해시 비교, ③ 파라미터 스키마·범위 검증(음수·비율 0~1 범위 등). 변경된 룰과 관련해 **의도된 결과 변경**은 관리자가 변경안에 '기대 결과 갱신'으로 명시해야 통과로 인정한다. | P0 |
| FR-T22 | 회귀 테스트 통과 → 새 기준 버전 `active`. 실패 → `blocked`, 실패 케이스 목록(케이스 ID, 기대, 실제) 표시. 관리자가 변경안을 고쳐 재실행 가능. | P0 |
| FR-T23 | **자동 반영(선택 옵션, 기본 OFF)**: 관리자가 켜면, 확정 항목의 변경안 중 ① 제안 값이 모두 구조화 원천(신구법 비교 표의 수치 필드)에서 그대로 추출되었고 ② LLM이 만든 수치가 없고 ③ 회귀 테스트를 통과한 경우에만 승인 단계를 건너뛰고 반영한다. 반영 직후 관리자에게 알림 + 24시간 내 사후 확인 요청. 자동 반영 버전은 `origin=auto_apply`로 구분. | P1 |

#### 4.1.5 기준 DB 버전 관리·롤백
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-T24 | 기준 DB = **룰 정의**(검수 로직 식별자, 코드에 구현) + **파라미터**(한도·연령·소득 기준 등 수치, DB에 저장). 수치는 코드에 리터럴로 두지 않는다. | P0 |
| FR-T25 | 버전 단위는 **기준 세트(rule_set_version)**: 귀속연도별로 전체 파라미터 스냅샷을 하나의 버전 번호로 관리한다(예: `TY2026-v3`). 개별 룰 버전(`rule_id@n`)도 함께 기록해 리포트 근거에 쓴다. | P0 |
| FR-T26 | 수정은 새 버전 INSERT만 허용. 기존 버전 행은 `status`(`active`→`superseded`) 전환만 허용(트리거로 강제). | P0 |
| FR-T27 | 롤백: 선택한 과거 버전을 복제해 새 버전으로 만든다(`origin=rollback`, `origin_ref`=원본 버전). 롤백도 회귀 테스트·영향 문서 재검수를 거친다. | P0 |
| FR-T28 | 버전 diff 화면: 두 버전 간 파라미터 변경 목록(키, 이전, 이후, 근거). | P0 |
| FR-T29 | 시드값은 `is_sample=1`, 화면에 `샘플값(검증 필요)` 배지. 샘플값 파라미터로 나온 오류는 신뢰도 상한 '낮음' + 자동 수정 불가. 관리자가 공식 출처를 입력하면 검증 완료로 전환(새 버전). | P0 |

#### 4.1.6 리플레이 모드
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-T30 | 기간을 고르면 해당 기간의 **단계 전환 이력**(`amendment_stage_history`)과 **기준 버전 이력**(`rule_set_versions`)을 날짜순 이벤트 스트림으로 만든다. | P0 |
| FR-T31 | 재생 컨트롤: 재생/일시정지, 이전/다음 이벤트, 날짜 점프, 속도(1·2·5·10배, 하루 단위). 화면: 상단 타임라인 + 해당 시점의 추적 보드 + 우측 이벤트 로그. | P0 |
| FR-T32 | **as-of 조회**: 특정 날짜 기준 보드 상태(각 항목의 당시 단계)와 기준값(당시 active 버전)을 계산해 보여준다. 이력 테이블에서 계산하며, 현재 데이터를 바꾸지 않는다(읽기 전용). | P0 |
| FR-T33 | 리플레이 데이터: 샘플 모드에서 과거 3개 귀속연도 분량의 개정 이벤트 샘플(`data/sample_law_events/`)을 제공해 시연 가능해야 한다. | P0 |
| FR-T34 | (선택) 리플레이 중 특정 날짜 기준으로 문서를 **가상 검수**(당시 기준 버전으로 검수, 결과 저장 안 함). | P1 |

### 4.2 [모듈 2] 연말정산 결과 엑셀 검수 엔진

#### 4.2.1 입력 양식(1개)
| 시트 | 주요 열 |
|------|---------|
| 직원정보 | 고객사코드, 사번, 성명, 주민등록번호, 입사일, 퇴사일, 귀속연도 |
| 부양가족 | 사번, 관계코드, 성명, 주민등록번호, 장애인여부, 동거여부, 연간 소득금액, 근로소득 총급여(해당 시), 기본공제 여부, 경로우대·부녀자·한부모 여부 |
| 공제내역 | 사번, 항목코드, 지출대상자 주민등록번호, 지출액, 공제대상금액, 공제율, 공제금액, 적용 기준값(한도 등), 적용 귀속연도 |
| 정산결과 | 사번, 총급여, 근로소득공제, 인적공제 합계, 소득공제 합계, 과세표준, 산출세액, 세액공제 합계, 결정세액, 기납부세액, 차감징수세액 |
| 전년결과 | 사번, 총급여, 결정세액, 부양가족 수 |

- 열 매핑은 `config/xlsx_template.json`(시트명·헤더명·열 위치·필수 여부). 양식 불일치 시 누락 시트·헤더를 안내하고 중단.
- 파일 최대 10MB, `.xlsx`만. 업로드 시 SHA-256 저장.

#### 4.2.2 시드 룰 15개 (국세청 연말정산 오답노트 유형 기반)
> 수치(연령·소득 기준, 한도 등)는 모두 **기준 DB 파라미터**에서 귀속연도별로 조회한다. 아래 '파라미터'는 키 이름이며 값은 시드에서 `샘플값(검증 필요)`이다. 근거 출처(`source_ref`)는 조문 표기 + 국세청 오답노트 해당 연도 자료로 관리자가 확인해 입력한다.

| 룰 ID | 분류 | 점검 내용 | 주요 파라미터 | 공제 요건 판단 | 자동 수정 |
|-------|------|-----------|---------------|:---:|:---:|
| YE-01 | 부양가족 소득요건 | 기본공제 대상자의 연간 소득금액이 기준 초과 | `dep_income_limit` | ● | 불가 |
| YE-02 | 부양가족 소득요건(근로소득만) | 근로소득만 있는 부양가족의 총급여가 기준 초과 | `dep_wage_only_limit` | ● | 불가 |
| YE-03 | 부양가족 연령요건 | 직계비속·직계존속·형제자매 연령 기준 위반(장애인 예외 반영) | `age_child_max`, `age_parent_min`, `age_sibling_*` | ● | 불가 |
| YE-04 | 관계요건 | 관계코드 무효, 관계별 동거 요건 미충족, 본인 중복 등록 | `relation_codes`, `cohabit_required` | ● | 불가 |
| YE-05 | 같은 고객사 내 중복 기본공제 | 같은 부양가족(주민번호 해시)이 같은 고객사·귀속연도의 다른 근로자에게도 기본공제됨 | — | ● | 불가 |
| YE-06 | 기본공제 대상 아닌 가족의 지출 공제 | 지출대상자가 기본공제 대상이 아닌데 공제된 지출. 항목별 요건 차이 반영(의료비는 연령·소득 무관 여부, 교육비·카드는 소득요건 등)은 `deduction_target_policy` 파라미터로 정의 | `deduction_target_policy` | ● | 불가 |
| YE-07 | 추가공제 요건 | 경로우대 연령 미달, 부녀자·한부모 동시 적용, 장애인 추가공제 대상 아님 | `senior_age_min`, `single_parent_excl` | ● | 불가 |
| YE-08 | 이전 귀속연도 기준값 잔존 | 공제내역의 `적용 기준값`·`적용 귀속연도`가 현재 귀속연도 기준이 아니고 직전 연도 파라미터 값과 일치 | 해당 항목 파라미터(당해·전년) | | 가능* |
| YE-09 | 한도 초과 | 공제금액 > 해당 항목 한도 | 항목별 `*_cap` | | 가능* |
| YE-10 | 공제율 산식 불일치 | 공제금액 ≠ 공제대상금액 × 공제율(룰 기준 율) | 항목별 `*_rate` | | 가능* |
| YE-11 | 합계 오류 | 소득공제 합계·세액공제 합계·인적공제 합계가 항목 합산과 불일치 | — | | 가능 |
| YE-12 | 결정·차감 세액 산식 | 결정세액 = 산출세액 − 세액공제 합계(하한 0), 차감징수세액 = 결정세액 − 기납부세액 불일치 | — | | 가능 |
| YE-13 | 형식 오류 | 주민번호 형식·검증, 날짜 형식, 숫자 열의 문자·음수, 필수값 누락 | — | | 숫자·날짜 정규화만 가능 |
| YE-14 | 전년 대비 급변 | 결정세액·총급여·부양가족 수의 전년 대비 변동률이 임계 초과 | `yoy_threshold_*` | | 불가(확인만) |
| YE-15 | 귀속연도 불일치 | 직원정보·공제내역의 귀속연도가 업로드 시 선택한 귀속연도와 다름, 퇴사일이 귀속연도 밖 | — | | 불가 |

\* 영향 금액이 임계치 이하이고 신뢰도 '높음'일 때만(4.3.2 안전 조건).

| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-V1 | 각 룰은 `Check` 클래스(입력: 파싱된 문서 + 기준 세트 스냅샷, 출력: `Finding` 목록)로 구현한다. 순수 함수: 난수·현재 시각·네트워크·LLM 의존 금지. | P0 |
| FR-V2 | YE-05 중복 판정은 문서 내 + **같은 고객사·같은 귀속연도로 이미 검수한 다른 문서**를 함께 본다. 다른 문서는 원본을 다시 열지 않고, 검수 시 저장한 `dependent_index`(주민번호 **HMAC 해시**, 사번 해시, 문서 ID)로만 비교한다. | P0 |
| FR-V3 | 결과 정렬 키 고정(시트, 행, 열, 룰 ID). 결과 해시 = SHA-256(정렬된 finding의 정규화 JSON + 기준 세트 버전). | P0 |
| FR-V4 | 검수 실행 시 사용한 **기준 세트 버전 + 룰별 버전 스냅샷**을 `inspection_runs.rule_snapshot`에 저장한다(재검수·재현의 기준). | P0 |

#### 4.2.3 오류(Finding) 항목
| 필드 | 내용 |
|------|------|
| 위치 | 시트, 셀(예: `정산결과!H12`), 행 키(사번, 마스킹 표시), 관련 행(부양가족 행 등) |
| 오류 설명 | 템플릿 문구(기본) 또는 LLM 다듬은 문구. 판정 결과에 영향 없음 |
| 근거 | 룰 ID, 룰 버전(`YE-09@3`), 기준 세트 버전, 파라미터 키·값, 공식 출처(조문·국세청 오답노트 연도·URL) |
| 수정 제안 | 현재 값 → 제안 값, 영향 금액(세액 기준 추정, 산정 불가 시 null). 제안 값을 결정적으로 계산할 수 없으면 비워 두고 '확인 필요'로 표시 |
| 신뢰도 | 0.00~1.00 점수 + 등급(높음 ≥0.90, 중간 ≥0.70, 낮음 <0.70) |
| 상태 | `pending` / `approved` / `skipped` / `fixed` / `auto_fixed` / `reverted` |

**신뢰도 산정(결정적)**: `룰 기본 신뢰도 × 데이터 완전성 계수 × 기준값 검증 계수`
- 룰 기본 신뢰도: 산식·합계·형식 0.98, 한도·율 0.95, 이전 연도 값 잔존 0.90, 요건 판단 0.80, 급변 0.50 (값은 `config/confidence.json`)
- 데이터 완전성: 판정에 필요한 입력 열 중 빈 값 비율에 따라 감소(예: 1개 누락 ×0.8)
- 기준값 검증: 샘플값 파라미터 사용 시 상한 0.69(낮음)

| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-V5 | **근거 출처 없는 수정 제안 금지**: 사용한 파라미터의 `source_ref`가 비어 있으면 제안 값을 비우고 '근거 확인 필요'로 표시. | P0 |
| FR-V6 | LLM은 설명 문구에만 사용. 입력은 룰 ID·위치·현재/제안 값·파라미터·근거로 제한하고, 개인정보(성명·주민번호·사번·연락처)는 전송 전에 제거한다. LLM 출력에 숫자가 있으면 입력 값과 일치하는지 검사해 불일치하면 템플릿 문구로 대체. | P0 |
| FR-V7 | 검수 리포트 화면: 요약(오류 수, 룰별·신뢰도별 분포, 영향 금액 합계), 필터, 오류 카드, 근거 보기 모달. | P0 |
| FR-V8 | 리포트 엑셀 다운로드: `요약`, `오류목록`, `근거룰` 시트. 주민번호 마스킹. | P0 |

### 4.3 [모듈 3] 수정 승인·자동 수정과 영향 문서 재검수

#### 4.3.1 확인 후 수정(기본값)
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-F1 | 기본 모드 = **확인 후 수정**. 오류 카드마다 질문 문구 "{위치}의 {설명}. {제안 값}으로 수정할까요?" + `[수정] [건너뛰기] [근거 보기]`. 승인한 것만 반영. | P0 |
| FR-F2 | 일괄 처리: 체크 선택 일괄 승인, "신뢰도 높음 + 요건 판단 아님만 선택" 단축 버튼. 제안 값 없는 오류는 일괄 대상에서 제외. | P0 |
| FR-F3 | 제안 값을 담당자가 직접 고쳐서 승인 가능(방식 `manual_edited`, 원 제안 값도 이력에 저장). | P1 |

#### 4.3.2 자동 수정(선택 옵션)
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-F4 | 설정에서 자동 수정 ON(기본 OFF). 범위: 전체 또는 룰별 선택(자동 가능 룰만 선택지에 나타남). 켜고 끌 때 감사 로그 + ESRM 이벤트 없이 로컬 감사만. | P0 |
| FR-F5 | **자동 수정 제외 조건**(하나라도 해당하면 확인 대기): ① 공제 요건 판단 룰(YE-01~07, `is_eligibility=1`) ② 영향 금액 > 임계치(설정, 기본 `100,000원` — 운영 정책값) 또는 영향 금액 산정 불가 ③ 신뢰도 < 0.90 ④ 샘플값 파라미터 사용 ⑤ 인적사항(성명·주민번호·관계) 변경 ⑥ 최근 반영 기준(반영 후 N일, 기본 30일) 사용 ⑦ 제안 값 없음. 제외 사유를 카드에 표시. | P0 |
| FR-F6 | 자동 수정은 검수 직후 실행하고, 결과를 리포트 상단에 "자동 수정 N건 / 확인 대기 M건"으로 표시. 자동 수정 건도 되돌리기 가능. | P0 |

#### 4.3.3 원본 보존·수정본·변경 이력·되돌리기
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-F7 | 원본은 `storage/{run_code}/original/`에 읽기 전용으로 보관하고 수정하지 않는다. 처리 전후 SHA-256 비교 테스트. | P0 |
| FR-F8 | 수정이 반영될 때마다 새 파일 `storage/{run_code}/revised/{원본명}_v{n}.xlsx` 생성. openpyxl로 서식·수식 유지(수식 셀을 수정 대상으로 하는 경우 값이 아닌 수식 셀은 수정 제외하고 '수식 셀 확인 필요'로 표시). | P0 |
| FR-F9 | 수정본에 **'변경 이력' 시트** 추가: 번호, 위치, 이전 값, 수정 값, 룰 ID·버전, 기준 세트 버전, 수정 방식(확인/일괄/자동/직접수정/되돌리기), 승인자, 시각. | P0 |
| FR-F10 | **항목별 되돌리기**: 변경 이력의 한 줄을 되돌리면 이전 값 복원 + 새 버전 파일 생성 + 해당 오류 상태 `reverted`→`pending`. 이력은 지우지 않고 되돌리기 행을 추가. | P0 |

#### 4.3.4 영향 문서 재검수
| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-F11 | 기준 세트 새 버전이 활성화되면(반영·롤백 모두) **영향 문서**를 찾는다: 같은 귀속연도이고, `rule_snapshot`에 변경된 룰이 포함된 최근 검수 실행. 범위는 설정(기본: 최근 90일 내 업로드 문서). | P0 |
| FR-F12 | 영향 문서를 **백그라운드 잡**으로 재검수한다(원본 파일 + 새 기준 버전). 현재 수정본이 아닌 원본 기준으로 재검수하고, 이미 승인·반영된 수정은 별도로 "새 기준에서 유효/무효" 표시. | P0 |
| FR-F13 | 이전 결과와 비교해 **결과가 달라진 문서만** 알린다. 비교 단위: finding의 (룰 ID, 위치, 제안 값). 결과 해시가 같으면 알림 없음. 알림 내용: 문서명, ESRM 요청 번호, 새로 생긴 오류 N, 사라진 오류 M, 제안 값 변경 K. | P0 |
| FR-F14 | 재검수 결과는 새 `inspection_run`(`trigger=rule_update`, `parent_run_id`)으로 저장. 기존 실행은 보존. ESRM에 `영향 문서 재검수` 이벤트 기록. | P0 |

### 4.4 [모듈 4] ESRM 연동 히스토리 관리

| ID | 요구사항 | 우선순위 |
|----|----------|----------|
| FR-E1 | `EsrmAdapter` 인터페이스: `list_requests(filter)`, `get_request(request_no)`, `record_event(request_no, event)`, `list_events(filter)`. 구현체: ① `MockDbEsrmAdapter`(MVP, 모의 ESRM 테이블) ② `ApiEsrmAdapter`(후속, 스텁만) ③ `FileEsrmAdapter`(후속: JSON/CSV 내보내기·가져오기). 사용 구현체는 설정 `ESRM_ADAPTER=mock|api|file`로 선택. | P0 |
| FR-E2 | **모의 ESRM 테이블**은 ESRM 요청 건 형식을 본뜬다: 요청 번호, 고객사 코드·명, 요청 유형(연말정산 검수 등), 요청일, 요청자, 담당자, 상태, 기한. 샘플 요청 10건 시드. | P0 |
| FR-E3 | 기록 이벤트 6종: `INSPECTION_REQUESTED`(검수 요청), `INSPECTION_COMPLETED`(검수 완료), `FIX_APPROVED`(수정 승인), `AUTO_FIXED`(자동 수정), `RULE_APPLIED`(기준 반영), `IMPACT_REINSPECTED`(영향 문서 재검수). | P0 |
| FR-E4 | **개인정보 금지**: ESRM 이벤트 payload는 허용 필드 화이트리스트(JSON 스키마, `additionalProperties: false`)로만 구성: 건수(직원 수·오류 수·수정 수), 오류 유형(룰 ID별 건수), 룰 버전·기준 세트 버전, 승인자(시스템 계정 ID/이름), 파일 해시(앞 12자리), 처리 시각. 스키마 위반 또는 주민번호·전화번호 패턴 검출 시 기록 거부 + 감사 로그. | P0 |
| FR-E5 | **아웃박스 패턴**: 이벤트는 먼저 로컬 `esrm_outbox`에 저장하고, 어댑터가 전송 후 `sent`로 표시. 실패 시 재시도(최대 5회), 실패 건은 화면에 표시. 모의 어댑터에서도 같은 경로를 탄다(교체 시 코드 변경 최소화). | P0 |
| FR-E6 | `RULE_APPLIED`처럼 특정 요청 번호가 없는 이벤트는 시스템 요청 번호(`SYS-RULE`)에 기록하고, 그로 인한 재검수는 각 문서의 요청 번호에 `IMPACT_REINSPECTED`로 기록. | P0 |
| FR-E7 | 히스토리 화면: 필터(요청 번호, 고객사, 기간, 이벤트 유형), 요청 건별 타임라인, 이벤트 상세(메타데이터), CSV 내보내기. | P0 |
| FR-E8 | 문서 업로드 시 ESRM 요청 번호 선택을 필수로 한다(샘플 모드에서는 모의 요청 목록). | P0 |

### 4.5 공통 요구사항
| ID | 요구사항 |
|----|----------|
| FR-C1 | 화면 공통: 상단 내비, 알림 센터 아이콘(안읽음 수), 하단 고정 면책 문구. |
| FR-C2 | 개인정보: 주민번호 화면 마스킹(`900101-1******`), 리포트·로그도 마스킹. 문서 간 비교용 식별자는 HMAC-SHA256(키는 환경 변수 `PII_HMAC_KEY`). LLM·ESRM 전송 전 제거. |
| FR-C3 | 감사 로그 `audit_logs`(append-only, UPDATE/DELETE 트리거 차단): 로그인, 업로드, 검수, 승인·건너뜀·자동 수정·되돌리기, 변경안 생성·승인·반려, 회귀 테스트, 기준 반영·롤백, 설정 변경, 다운로드. |
| FR-C4 | 업로드 파일은 프로젝트 폴더 내 `storage/`에만 저장, 서버가 파일명 생성. 확장자·MIME·크기 검증. |
| FR-C5 | 경로는 `pathlib.Path`, 프로젝트 루트 기준 상대 경로로 DB 저장. 공백·괄호 포함 경로(`(프로젝트) 페이롤 자동화`)에서 동작해야 한다. |
| FR-C6 | 보안: 127.0.0.1 바인딩 기본, CSRF 보호, 세션 쿠키 HttpOnly, 역할 기반 접근 제어 데코레이터. |
| FR-C7 | 백그라운드 잡(수집, 회귀 테스트, 재검수, 아웃박스 전송)은 APScheduler + `jobs` 테이블로 상태 관리(대기·실행·성공·실패). 화면에서 진행 상태 확인. |

### 4.6 설정 항목
| 키 | 설명 | 기본 |
|----|------|------|
| `collect_cron` | 개정 수집 주기 | 매일 07:00 |
| `tracked_laws` | 추적 법령 목록 | 4.1.1 기본값 |
| `notify_stages` | 알림 받을 단계 | 전체 |
| `auto_apply_enabled` | 기준 자동 반영 | OFF |
| `fix_mode` | `confirm` / `auto` | `confirm` |
| `auto_fix_rules` | 자동 수정 대상 룰 | YE-08~13 |
| `auto_fix_amount_threshold` | 자동 수정 영향 금액 상한 | 100,000원(운영 정책값) |
| `auto_fix_min_confidence` | 자동 수정 최소 신뢰도 | 0.90 |
| `recent_rule_protect_days` | 최근 반영 기준 보호 기간 | 30 |
| `reinspect_window_days` | 재검수 대상 기간 | 90 |
| `yoy_threshold_*` | 전년 대비 급변 임계 | 샘플값 |
| `llm_enabled`, `llm_model` | LLM 사용 여부·모델 ID | OFF / 설정값 |
| `sample_mode` | 샘플 모드(외부 API 대신 샘플 데이터) | ON |
| `esrm_adapter` | `mock` / `api` / `file` | `mock` |

---

## 5. 시스템 구조

```
[법제처 API]   [국회 의안 API]   [샘플 이벤트]
      └──── LawSourceAdapter ────┘
                    │
            Amendment Tracker ── 단계 판정(stage_rules.json) ── Notifier(앱 내 알림)
                    │ (확정)
            ProposalDrafter(LLM/템플릿) → 관리자 승인 → Regression Runner
                    │ (통과)
              Rule Set (기준 DB, 버전) ──── Replay(as-of 조회)
                    │ (새 버전 이벤트)
            Impact Reinspector ─────────┐
                                        ▼
[엑셀 업로드] → Parser → Inspection Engine(YE-01~15) → Findings → Fixer(확인/자동) → 수정본+변경이력
                                        │                                  │
                                 Explainer(템플릿/LLM)                     │
                                        └────────── Event Bus ─────────────┘
                                                        │
                                          esrm_outbox → EsrmAdapter(Mock/API/File)
                                                        │
                                                   audit_logs
```

- 내부 이벤트 버스: 단순 동기 디스패처(`services/events.py`). 핸들러: ESRM 기록, 감사 로그, 알림.
- LLM 어댑터: `LlmClient` 인터페이스, Anthropic Claude API 구현(선택, 모델 ID는 설정값) + `NullLlmClient`(키 없을 때).

---

## 6. 데이터 모델 (SQLite)

공통: 시각은 `TEXT` ISO8601(로컬 시간), `PRAGMA foreign_keys=ON`, `journal_mode=WAL`. JSON 열은 `TEXT` + 저장 시 jsonschema 검증.

### 6.1 인증·설정·감사
- `users`: id, username UNIQUE, display_name, password_hash, role(`operator`/`admin`), must_change_pw, created_at
- `settings`: key PK, value(JSON), updated_at, updated_by
- `audit_logs`: id, ts, actor_id, action, target_type, target_id, detail(JSON, 마스킹), result — UPDATE/DELETE 차단 트리거
- `jobs`: id, job_type(`collect`/`regression`/`reinspect`/`outbox`), status, params(JSON), started_at, finished_at, error

### 6.2 모듈 1: 개정 추적
- `law_sources`: id, code(`moleg`/`assembly`/`sample`), name, enabled, last_success_at, last_error
- `law_raw_events`: id, source_id FK, source_key(의안번호 등), payload(원문 JSON), content_hash, fetched_at — UNIQUE(source_key, content_hash)
- `amendment_items`: id, law_name, bill_no, promulgation_no, title, summary, stage, closed_reason, proposed_date, passed_date, promulgation_date, effective_date, tax_year_from, tax_year_confirmed_by, created_at, updated_at
- `amendment_stage_history`: id, item_id FK, from_stage, to_stage, evidence(JSON: 원천 필드·raw_event_id), changed_at, changed_by(`system`/user_id), reason
- `amendment_rule_links`: id, item_id FK, rule_id, param_key, link_method(`article_map`/`manual`)
- `notifications`: id, item_id FK NULL, kind(`stage_change`/`reinspect_diff`/`rule_applied`/`regression_failed`/`auto_applied`), title, body, target_role, created_at, read_at — 단계 알림 UNIQUE(item_id, to_stage)

### 6.3 모듈 1: 기준 DB
- `rules`: rule_id PK(`YE-01`…), name, category, check_class(코드 식별자), is_eligibility, auto_fixable, base_confidence, description
- `rule_set_versions`: id, tax_year, version_no, label(`TY2026-v3`), status(`draft`/`testing`/`active`/`superseded`/`blocked`), origin(`seed`/`proposal`/`auto_apply`/`rollback`/`manual`), origin_ref, approved_by, approved_at, activated_at, note — UNIQUE(tax_year, version_no), (tax_year) 당 active 1개(부분 유니크 인덱스)
- `rule_params`: id, rule_set_version_id FK, rule_id FK, rule_version, param_key, value(JSON), unit, source_ref(조문), source_url, source_doc(국세청 오답노트 연도 등), is_sample, verified_by, verified_at — UNIQUE(rule_set_version_id, rule_id, param_key)
- `rule_change_proposals`: id, item_id FK, base_version_id FK, status(`draft`/`reviewing`/`approved`/`rejected`/`testing`/`passed`/`blocked`/`applied`), drafter(`llm`/`template`), diff(JSON: param_key, current, proposed, source_ref, rationale, ai_suggested, checked), expected_result_updates(JSON), created_at, reviewed_by, reviewed_at, result_version_id FK NULL
- `regression_cases`: id, rule_id FK, name, input(JSON), expected(JSON), tax_year, active
- `regression_runs`: id, proposal_id FK NULL, candidate_version_id FK, status, total, passed, failed, failures(JSON), started_at, finished_at

### 6.4 모듈 2·3: 검수·수정
- `documents`: id, esrm_request_no, client_code, tax_year, original_name, stored_path(상대), sha256, uploaded_by, uploaded_at
- `inspection_runs`: id, run_code UNIQUE, document_id FK, trigger(`upload`/`rule_update`/`manual`), parent_run_id NULL, rule_set_version_id FK, rule_snapshot(JSON: rule_id→rule_version), result_hash, finding_count, status, started_at, finished_at
- `findings`: id, run_id FK, seq, rule_id, rule_version, sheet, cell, row_key_masked, related_cells(JSON), description, description_by(`template`/`llm`), param_refs(JSON), source_ref, current_value, suggested_value, impact_amount, confidence_score, confidence_grade, auto_excluded_reasons(JSON), status, decided_by, decided_at
- `revisions`: id, document_id FK, version_no, file_path(상대), created_at, created_by
- `change_log`: id, document_id FK, finding_id FK NULL, revision_id FK, sheet, cell, old_value, new_value, rule_id, rule_version, rule_set_label, method(`confirm`/`bulk`/`auto`/`manual_edited`/`revert`), reverts_change_id NULL, actor_id, created_at
- `dependent_index`: id, client_code, tax_year, document_id FK, employee_hash, dependent_hash, relation_code, basic_deduction(0/1) — 인덱스(client_code, tax_year, dependent_hash)
- `reinspect_results`: id, rule_set_version_id FK, document_id FK, prev_run_id FK, new_run_id FK, changed(0/1), diff(JSON: added, removed, changed), notified(0/1)

### 6.5 모듈 4: ESRM
- `esrm_mock_requests`(모의 ESRM): request_no PK, client_code, client_name, request_type, requested_at, requester, assignee, status, due_date
- `esrm_mock_events`(모의 ESRM 측 기록): id, request_no FK, event_type, occurred_at, payload(JSON 메타데이터)
- `esrm_outbox`(우리 쪽): id, request_no, event_type, payload(JSON), status(`pending`/`sent`/`failed`/`rejected`), attempts, last_error, created_at, sent_at

### 6.6 관계 요약
`amendment_items 1—N stage_history`, `amendment_items 1—N rule_change_proposals → rule_set_versions 1—N rule_params`, `documents 1—N inspection_runs 1—N findings 1—N change_log`, `rule_set_versions → reinspect_results → inspection_runs`, 모든 처리 이벤트 → `esrm_outbox` → ESRM 어댑터, 모든 행위 → `audit_logs`.

---

## 7. 화면 목록

| # | 화면 | 경로 | 역할 | 주요 구성 |
|---|------|------|------|-----------|
| 1 | 대시보드 | `/` | 전체 | 단계별 개정 항목 수, 최근 단계 전환 5건, 승인 대기 변경안, 회귀 테스트 실패, 재검수로 결과 변경된 문서, 최근 검수 |
| 2 | 개정 추적 보드 | `/amendments` | 전체 | 5단계 칸반 + 종결 열, 필터, [지금 수집] |
| 2-1 | 개정 항목 상세 | `/amendments/<id>` | 전체 | 신구 조문 비교, 단계 이력(근거 필드), 영향 룰, 귀속연도 확인 입력(관리자) |
| 3 | 알림 센터 | `/notifications` | 전체 | 유형·읽음 필터 |
| 4 | 룰 변경안 | `/proposals`, `/proposals/<id>` | 관리자 | diff 표(현재→제안, AI 제안 배지, 확인 체크), 근거 입력, 승인/반려, 회귀 테스트 결과 |
| 5 | 기준 DB | `/rules`, `/rules/<rule_id>` | 전체(편집은 관리자) | 룰 목록, 귀속연도별 파라미터, 샘플값 배지, 검증 처리 |
| 5-1 | 기준 버전 이력 | `/rulesets/<tax_year>` | 관리자 | 버전 목록, 두 버전 diff, [롤백] |
| 5-2 | 회귀 케이스 | `/regression` | 관리자 | 케이스 목록·추가, 최근 실행 결과 |
| 6 | 리플레이 | `/replay` | 전체 | 기간 선택, 재생 컨트롤, 타임라인, as-of 보드·기준값 |
| 7 | 문서 검수 | `/inspections` | 담당자 | 업로드(ESRM 요청 번호·귀속연도 선택), 검수 이력 |
| 7-1 | 검수 리포트 | `/inspections/<run_code>` | 담당자 | 요약, 오류 카드(질문·버튼·근거), 일괄 처리, 자동 수정 결과, 수정본·리포트 다운로드, 변경 이력·되돌리기, 재검수 비교(있을 때) |
| 8 | ESRM 히스토리 | `/esrm` | 전체 | 요청 번호·고객사·기간·이벤트 필터, 요청 건 타임라인, 아웃박스 상태, CSV |
| 9 | 설정 | `/settings` | 관리자(일부 담당자) | 4.6 항목 |
| 10 | 감사 로그 | `/audit` | 관리자 | 기간·행위·대상 필터, CSV |

---

## 8. 주요 API(내부, Flask Blueprint)

| 메서드 | 경로 | 설명 |
|--------|------|------|
| POST | `/api/amendments/collect` | 수집 잡 실행 |
| POST | `/api/amendments/<id>/confirm-tax-year` | 적용 귀속연도 확인 입력(관리자) |
| POST | `/api/proposals/<id>/approve` · `/reject` | 변경안 승인(→회귀 테스트 잡)·반려 |
| POST | `/api/rulesets/<id>/rollback` | 롤백 버전 생성(→회귀 테스트) |
| GET | `/api/replay/events?from=&to=` | 리플레이 이벤트 스트림 |
| GET | `/api/replay/as-of?date=` | 특정 날짜 보드·기준값 |
| POST | `/api/inspections` | 업로드 + 검수 실행 |
| POST | `/api/findings/<id>/approve` · `/skip` | 개별 수정 승인·건너뛰기 |
| POST | `/api/inspections/<run>/bulk-approve` | 일괄 승인 |
| POST | `/api/changes/<id>/revert` | 항목별 되돌리기 |
| GET | `/api/inspections/<run>/download?type=revised|report` | 수정본·리포트 다운로드 |
| GET | `/api/esrm/history?request_no=&client=&from=&to=` | ESRM 히스토리 조회 |
| GET | `/api/jobs/<id>` | 백그라운드 잡 상태 |

---

## 9. 폴더 구조

```
(프로젝트) 페이롤 자동화/
├─ PRD.md                         # v1.1 (참고)
├─ PRD_v2.0.md                    # 본 문서
├─ requirements.txt
├─ README.md
├─ run.py
├─ config/
│  ├─ settings.py                 # BASE_DIR(pathlib), 기본값, 환경 변수
│  ├─ sources.json                # 법제처·국회 API 엔드포인트·서비스 ID
│  ├─ source_field_map.json       # 원천 필드 → 내부 필드 매핑
│  ├─ stage_rules.json            # 5단계 판정 규칙
│  ├─ article_rule_map.json       # 조문 → 룰/파라미터 매핑
│  ├─ confidence.json             # 신뢰도 계수
│  ├─ xlsx_template.json          # 엑셀 양식 매핑
│  └─ schemas/                    # proposal_diff, esrm_event, rule_param JSON 스키마
├─ app/
│  ├─ __init__.py                 # create_app, 스케줄러
│  ├─ db.py, schema.sql
│  ├─ auth.py                     # 로그인, 역할 데코레이터
│  ├─ blueprints/                 # dashboard, amendments, proposals, rules, replay,
│  │                              # inspections, esrm, notifications, settings, audit, api
│  ├─ adapters/
│  │  ├─ law/                     # base.py, moleg.py, assembly.py, sample.py
│  │  ├─ esrm/                    # base.py, mock_db.py, api_stub.py, file_stub.py
│  │  ├─ llm/                     # base.py, claude.py, null.py
│  │  └─ notify/                  # base.py, in_app.py
│  ├─ services/
│  │  ├─ tracker/                 # collector.py, linker.py, stage_classifier.py, notifier.py
│  │  ├─ ruleset/                 # versions.py, proposals.py, regression.py, rollback.py, auto_apply.py
│  │  ├─ replay/                  # timeline.py, as_of.py
│  │  ├─ inspection/
│  │  │  ├─ parser.py
│  │  │  ├─ checks/               # ye01_dep_income.py … ye15_tax_year.py
│  │  │  ├─ engine.py             # 실행·정렬·해시·스냅샷
│  │  │  ├─ confidence.py
│  │  │  ├─ explainer.py          # 템플릿 + LLM(선택)
│  │  │  └─ report_xlsx.py
│  │  ├─ fixing/                  # fixer.py, safety.py(자동 수정 조건), revert.py, changelog_sheet.py
│  │  ├─ reinspect.py             # 영향 문서 탐색·재검수·diff·알림
│  │  ├─ events.py                # 내부 이벤트 버스
│  │  ├─ esrm_service.py          # 이벤트→메타데이터 변환, 스키마 검증, 아웃박스
│  │  ├─ privacy.py               # 마스킹, HMAC, PII 검출·제거
│  │  └─ audit.py
│  ├─ templates/                  # base.html(면책 문구, 알림 아이콘) + 화면별
│  └─ static/
├─ data/
│  ├─ app.db
│  ├─ seed/                       # rules.json(YE-01~15), params_TY2024~2026.json(샘플값),
│  │                              # regression_cases.json, esrm_mock_requests.json, users.json
│  ├─ sample_law_events/          # 리플레이·샘플 모드용 개정 이벤트(3개 귀속연도)
│  └─ regression_docs/            # 회귀 테스트용 고정 엑셀 + 기대 결과 해시
├─ storage/                       # 업로드 원본·수정본·리포트(프로젝트 폴더 내부만)
├─ scripts/
│  ├─ init_db.py                  # 스키마 + 시드 + 초기 계정
│  ├─ make_sample_xlsx.py         # 가상 직원·부양가족, YE-01~15 오류 주입
│  └─ make_sample_law_events.py
└─ tests/
   ├─ test_stage_classifier.py, test_notifications.py, test_proposals_regression.py,
   ├─ test_ruleset_versions.py, test_replay.py, test_checks_ye01_15.py,
   ├─ test_engine_determinism.py, test_fixer_safety.py, test_revert.py,
   ├─ test_reinspect.py, test_esrm_no_pii.py, test_privacy.py, test_paths.py
```

### 9.1 requirements.txt (추가분)
기존 `requirements.txt`에 다음을 추가한다: `jsonschema>=4.21`, `python-dateutil>=2.9`, `Flask-WTF>=1.2`(CSRF). LLM 사용 시 `anthropic`(선택). `feedparser`, `beautifulsoup4`는 v2.0에서 필수 아님(공식 API로 대체).

### 9.2 실행 (PowerShell)
```powershell
cd "C:\Users\etners\Desktop\(프로젝트) 페이롤 자동화"
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python scripts\init_db.py
python scripts\make_sample_xlsx.py
python run.py   # http://127.0.0.1:5000
```

### 9.3 환경 변수
| 변수 | 설명 | 기본 |
|------|------|------|
| `SECRET_KEY` | 세션·CSRF 키 | 개발용 임의값 |
| `PII_HMAC_KEY` | 주민번호 해시 키 | 필수(초기화 스크립트가 생성 안내) |
| `MOLEG_OC` | 법제처 Open API 인증값 | 없음(샘플 모드) |
| `ASSEMBLY_API_KEY` | 국회 열린국회정보 인증키 | 없음(샘플 모드) |
| `LLM_API_KEY` | LLM 사용 시 | 없음(템플릿) |
| `ESRM_ADAPTER` | `mock`/`api`/`file` | `mock` |

---

## 10. 테스트 시나리오(수용 기준)

### 10.1 개정 추적·알림
| ID | 시나리오 | 기대 결과 |
|----|----------|-----------|
| T-T1 | 의안 접수만 있는 원천 이벤트 | `detected`, 알림 1건 |
| T-T2 | 같은 이벤트 재수집(변화 없음) | 단계 유지, **알림 없음** |
| T-T3 | 본회의 의결 필드 추가 | `passed`로 전환, 알림 1건, 이력에 근거 필드 저장 |
| T-T4 | 공포일·시행일은 있으나 귀속연도 미확인 | `confirmed` 아님, 보류 사유 표시 |
| T-T5 | 관리자 귀속연도 확인 입력 | `confirmed`, 변경안 자동 생성 |
| T-T6 | 시행일 도래 | `effective` 전환, 알림 |
| T-T7 | 폐기 의안 | `closed`, 변경안 없음 |
| T-T8 | 법제처 API 실패 | 해당 출처만 실패 표시, 국회 수집·검수 정상 |

### 10.2 변경안·회귀 테스트·버전
| ID | 시나리오 | 기대 결과 |
|----|----------|-----------|
| T-R1 | `candidate` 항목 | 변경안 생성되지 않음 |
| T-R2 | LLM 응답이 스키마 위반 | 폐기, 템플릿 초안으로 대체 |
| T-R3 | AI 제안 값 확인 체크 누락 | 승인 버튼 비활성 |
| T-R4 | 근거 미입력 승인 시도 | 거부 |
| T-R5 | 승인 → 회귀 테스트 통과 | 새 버전 `active`, 이전 `superseded`, 감사·ESRM `RULE_APPLIED` |
| T-R6 | 회귀 테스트 실패 | `blocked`, 실패 케이스 표시, 기준 미변경 |
| T-R7 | 롤백 | 과거 내용으로 새 버전, 회귀 테스트·재검수 실행 |
| T-R8 | 자동 반영 OFF(기본) | 승인 없이 반영되는 경로 없음 |
| T-R9 | 자동 반영 ON + LLM 제안 수치 포함 | 자동 반영 안 됨(승인 필요) |
| T-R10 | 버전 행 UPDATE 시도(값 변경) | 트리거로 차단 |
| T-R11 | 검수 코드 내 세율·한도 리터럴 점검 | 없음(정적 검사 테스트) |

### 10.3 리플레이
| ID | 시나리오 | 기대 결과 |
|----|----------|-----------|
| T-P1 | 기간 재생 | 이벤트가 날짜순, 단계·버전 변경 반영 |
| T-P2 | 특정 날짜 as-of | 그 날짜의 항목 단계·active 버전 값과 일치 |
| T-P3 | 리플레이 후 | 현재 데이터 변경 0건 |

### 10.4 검수 엔진
| ID | 시나리오 | 기대 결과 |
|----|----------|-----------|
| T-V1~15 | 샘플 엑셀의 YE-01~15 주입 오류 각 1건 이상 | 각 룰이 해당 위치에서 검출, 위치·설명·근거(룰 ID·버전·출처)·제안·신뢰도 포함 |
| T-V16 | 오류 없는 정상 행 | 오탐 0건 |
| T-V17 | 같은 고객사 다른 문서의 같은 부양가족 기본공제 | YE-05 검출(해시로만 비교) |
| T-V18 | 동일 파일·동일 기준 2회 | 결과 해시 동일 |
| T-V19 | `source_ref` 빈 파라미터 사용 | 제안 값 없음, '근거 확인 필요' |
| T-V20 | 샘플값 파라미터 사용 | 신뢰도 낮음 |
| T-V21 | LLM 설명에 입력과 다른 숫자 | 템플릿 문구로 대체 |
| T-V22 | 양식 불일치 | 누락 시트·헤더 안내, 중단 |
| T-V23 | 직원 500명 파일 | 검수 15초 이내(로컬) |

### 10.5 수정·자동 수정·재검수
| ID | 시나리오 | 기대 결과 |
|----|----------|-----------|
| T-F1 | [수정] | 새 수정본, 원본 해시 불변, 변경 이력 시트·`change_log` 행, ESRM `FIX_APPROVED` |
| T-F2 | [건너뛰기] | 파일 변경 없음 |
| T-F3 | 자동 수정 ON, YE-11 합계 오류(소액) | 자동 수정, ESRM `AUTO_FIXED` |
| T-F4 | 자동 수정 ON, YE-01~07 오류 | 확인 대기, 사유 '공제 요건 판단' |
| T-F5 | 영향 금액 > 임계치 | 확인 대기, 사유 '고액' |
| T-F6 | 신뢰도 < 0.90 | 확인 대기, 사유 '저신뢰도' |
| T-F7 | 항목 되돌리기 | 이전 값 복원, 새 버전 파일, 되돌리기 행 추가 |
| T-F8 | 기준 새 버전 반영, 영향 문서 3건 중 1건만 결과 변경 | 3건 재검수, **알림 1건**, ESRM `IMPACT_REINSPECTED` 3건 |
| T-F9 | 변경 룰을 쓰지 않은 문서 | 재검수 대상 아님 |

### 10.6 ESRM·공통
| ID | 시나리오 | 기대 결과 |
|----|----------|-----------|
| T-E1 | 6종 이벤트 발생 | 각 요청 번호에 기록, 히스토리 타임라인 표시 |
| T-E2 | payload에 주민번호·성명 필드 삽입 시도 | 스키마 거부 + 감사 로그 |
| T-E3 | 전체 ESRM 기록 PII 스캔 | 주민번호·전화번호·성명·사번 패턴 0건 |
| T-E4 | 어댑터 전송 실패 | 아웃박스 `failed`, 재시도, 화면 표시 |
| T-E5 | 요청 번호·고객사·기간 필터 | 조건에 맞는 이벤트만 |
| T-E6 | 어댑터를 `file`로 교체 | 서비스 코드 변경 없이 동작(스텁 인터페이스 테스트) |
| T-C1 | 공백·괄호 포함 경로 실행 | 정상 |
| T-C2 | 담당자 계정으로 변경안 승인 시도 | 403 |
| T-C3 | 감사 로그 UPDATE/DELETE | 차단 |

---

## 11. 개발 단계(마일스톤)

| 단계 | 기간(예상) | 산출물 |
|------|-----------|--------|
| M0 기반 | 1주 | 프로젝트 골격, 스키마, 인증·역할, 감사 로그, 설정, 샘플 데이터 스크립트 |
| M1 검수 엔진 | 2주 | 엑셀 파서, YE-01~15, 신뢰도, 리포트 화면·엑셀, 기준 DB 조회(시드) |
| M2 수정 | 1주 | 확인 후 수정, 일괄, 자동 수정 안전 조건, 수정본·변경 이력 시트·되돌리기 |
| M3 ESRM | 1주 | 어댑터·모의 테이블·아웃박스·PII 가드, 히스토리 화면 |
| M4 개정 추적 | 2주 | 법제처·국회 어댑터(+샘플), 5단계 판정, 보드, 단계 전환 알림 |
| M5 기준 반영 | 2주 | 변경안(LLM/템플릿), 승인 화면, 회귀 테스트, 버전·롤백, 영향 문서 재검수, 자동 반영 옵션 |
| M6 리플레이·마감 | 1주 | 리플레이 모드, 통합 테스트, 시연 시나리오, README |

시연 순서: 샘플 모드 → 개정 보드에서 단계 전환 알림 확인 → 확정 항목 변경안 승인 → 회귀 테스트 통과 → 영향 문서 재검수 알림 → 엑셀 업로드·검수 → 확인 후 수정·자동 수정 → 되돌리기 → ESRM 히스토리 → 리플레이.

---

## 12. 리스크와 가정

| 항목 | 내용 | 대응 |
|------|------|------|
| 공식 API 규격 | 엔드포인트·필드명·호출 한도가 바뀌거나 문서와 다를 수 있음 | 매핑 파일 분리, 원문 저장, 샘플 어댑터, 착수 시 공식 가이드 확인 |
| 적용 귀속연도 | 부칙 적용례 해석이 필요해 자동 추출이 불완전 | 관리자 확인 입력 필수, 자동 추출값은 제안으로만 |
| 세법 수치 | 시드값은 실제 값이 아님 | 전부 `샘플값(검증 필요)`, 자동 수정 불가, 관리자 검증 후 사용 |
| AI 변경안 오류 | LLM이 수치를 잘못 제안 | 스키마 검증, 제안 값별 확인 체크, 회귀 테스트, 자동 반영 기본 OFF |
| 요건 판단 해석 | 부양가족 요건은 사실관계 확인이 필요 | 요건 룰은 항상 확인 대기, 신뢰도 상한 |
| 중복 공제 비교 | 다른 문서 비교 시 개인정보 보관 문제 | HMAC 해시만 저장, 키 분리 |
| ESRM 실제 형식 | 모의 테이블이 실제와 다를 수 있음 | 어댑터·아웃박스로 격리, 필드 매핑 파일 |
| 가정 | 엑셀 양식 1종, 로컬 실행, 사용자 소수 | 후속 단계에서 확장 |

## 13. 후속 단계(이번 범위 제외)
1. 실제 ESRM API 또는 파일 연동 구현, 2. 메일·메신저 알림, 3. 엑셀 양식 다중화·매핑 UI, 4. 홈택스 간소화 자료 대조, 5. 2인 승인·전자 서명, 6. 4대보험·최저임금 기준 확장, 7. 운영 DB(PostgreSQL) 이전·배포·백업.
