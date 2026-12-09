"""같은 고객사·귀속연도에 작업 문서가 여러 개 있으면 하나만 남긴다(고객사·귀속연도 1건 = 문서 1개, 요청은 회차).

1) 요청의 고객사와 파일 안 고객사코드가 다른 문서(다른 회사 파일이 잘못 들어감)를 숨긴다.
2) 남기는 문서: 작업을 가장 많이 한 문서(수정 이력 + 이슈 처리 기록 + 보완 요청 수, 같으면 최근 문서).
나머지는 '삭제'(소프트 삭제)로 숨긴다. 기록은 남고, 관리자가 내 문서에서 되살릴 수 있다.

사용:
  python scripts/dedupe_documents.py            미리 보기(아무것도 바꾸지 않음)
  python scripts/dedupe_documents.py --apply    실제로 정리
DATABASE_URL이 있으면 그 DB(운영)를 대상으로 한다. 운영 DB는 승인 후에만 --apply 한다.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import connect  # noqa: E402
from app.services import documents  # noqa: E402
from config.settings import DB_PATH  # noqa: E402


def main():
    apply = "--apply" in sys.argv
    conn = connect(DB_PATH)
    try:
        bad = documents.mismatched_client(conn, apply=apply)
        for b in bad:
            print(f"문서 #{b['id']} ({b['request_no']}, 고객사 {b['client_code']}): 파일 안 고객사코드 {', '.join(b['file_clients'])} → 숨김")
        out = documents.dedupe(conn, apply=apply)
        for g in out:
            print(f"{g['client_code']} · {g['tax_year']} 귀속: 문서 #{g['keep']} 남김, 숨김 {', '.join('#' + str(i) for i in g['removed'])}")
        if apply:
            conn.commit()
        print(("정리 완료" if apply else "미리 보기(바꾸지 않음)") +
              f": 다른 고객사 파일 {len(bad)}개, 같은 고객사·연도 중복 {len(out)}건(숨길 문서 {sum(len(g['removed']) for g in out)}개)")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
