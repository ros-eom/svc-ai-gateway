#!/usr/bin/env bash
# 공개 대상 파일(커밋됐거나 커밋될 파일)에 개인 정보가 없는지 검사한다. make lint에서 돈다.
# - 공통 패턴: 로컬 홈 경로, 이메일 주소
# - 개인 목록: .privacy-denylist (gitignore, 한 줄에 정규식 하나). 개인 이름은 이 공개 스크립트에 쓰지 않는다.
set -euo pipefail
cd "$(dirname "$0")/.."

files=$( { git ls-files; git ls-files --others --exclude-standard; } | sort -u)
[ -n "$files" ] || exit 0

patterns='/(Users|home)/[A-Za-z0-9._-]+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'
if [ -f .privacy-denylist ]; then
  extra=$(grep -v -E '^[[:space:]]*(#|$)' .privacy-denylist | paste -sd '|' - || true)
  if [ -n "$extra" ]; then patterns="${patterns}|${extra}"; fi
fi

# 허용: 공개 noreply 주소, 예시 도메인
hits=$(printf '%s\n' "$files" | tr '\n' '\0' | xargs -0 grep -n -I -i -E "$patterns" \
  | grep -v -i -E 'noreply@|@example\.(com|org)' || true)
if [ -n "$hits" ]; then
  echo "개인 정보로 보이는 내용이 공개 대상 파일에 있습니다:"
  printf '%s\n' "$hits"
  exit 1
fi
echo "privacy OK ($(printf '%s\n' "$files" | wc -l | tr -d ' ')개 파일)"
