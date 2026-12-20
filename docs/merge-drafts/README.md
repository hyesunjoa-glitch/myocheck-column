# 합치기 초안 — 사장님 「승인」 전엔 공개하지 않아요

## 1. will-my-ex-contact-me → when-will-my-ex-contact-me (2026-12-21)

- 왜: 「헤어진 사람, 연락 올까?」와 「헤어진 남친 연락 오는 시기, 정해져 있나요?」가 같은 고민을 다뤄요. 두 글로 나눠 두면 서로 힘을 나눠 갖게 돼서, 대표 글 하나로 모아요.
- 합친 글 초안: `when-will-my-ex-contact-me.md` (이 폴더). 지금 공개된 글에 아래만 더했어요. 새로 지은 문장은 「내가 이별을 말했는데…」 소제목 바로 아래 두 문장의 순서·이음말뿐이에요. 나머지는 두 글에 이미 승인된 문장 그대로예요.
  - 소제목 3개 추가: 「"연락할게"라고 했으면」 · 「내가 이별을 말했는데 상대가 안 붙잡았어요」 · 「헤어진 뒤에도 연락이 오가요. 미련이 남은 걸까요?」
  - 맨 끝 소제목에 「기다리는 동안 하지 않는 게 좋은 것 세 가지」 추가
  - 실제 고민 인용 2개(아하), FAQ 2개(스토리·먼저 연락), 키워드 2개(헤어진 사람 연락·이별 후 미련) 추가
- 승인되면 할 일:
  1. 이 초안을 `content/columns/when-will-my-ex-contact-me.md`에 덮어쓰기
  2. `content/columns/will-my-ex-contact-me.md` 머리말에 `merged_into: when-will-my-ex-contact-me` 추가 → 옛 주소는 새 글로 바로 넘어가요(build.py가 넘김 페이지를 만듦, 사이트맵에서 빠짐)
  3. 옛 글로 걸린 링크 3곳을 새 글로 바꾸기 (글 문장이 바뀌므로 같이 승인)
     - breakup-aftershock: `[헤어진 사람, 연락 올까?](/reunion/will-my-ex-contact-me/)에서 기다리기 전에 볼 세 가지를 먼저 확인해 보세요.` → `[헤어진 남친 연락 오는 시기, 정해져 있나요?](/reunion/when-will-my-ex-contact-me/)에서 기다리는 동안 볼 것들을 먼저 확인해 보세요.`
     - ex-in-my-dreams(12/25 공개 예정): 같은 방식으로 `…에서 기다리는 동안 볼 것들을 확인해 보세요.`
     - reunion-saju-where-and-how: `- [헤어진 사람, 연락 올까?](/reunion/will-my-ex-contact-me/) — 기다리기 전에 먼저 볼 세 가지` → `- [헤어진 남친 연락 오는 시기, 정해져 있나요?](/reunion/when-will-my-ex-contact-me/) — 기다리는 동안 먼저 볼 것들`
  4. `topic_groups.json` G1에서 will-my-ex-contact-me 빼기
  5. 시안·휴대폰 폭 확인 → 커밋·푸시 → 배포 확인
- 시험 빌드(12/21, 작업방 복사본): 옛 주소 → 새 글 넘김 페이지 확인, 사이트맵에서 옛 주소 빠짐, `--check`에 「합쳐짐 → when-will-my-ex-contact-me」로 나옴, 새 경고 0.
