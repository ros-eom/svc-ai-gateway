# verify용 샘플

- `ko_sample.txt`: 기대 문장. verify.py가 정규화 후 CER 0.15 이하이면 통과로 본다.
- `ko_sample.wav`: 저장소에 없다. verify가 처음 실행될 때 이 Mac의 `say`로 자동 생성한다(한국어 음성 Yuna 우선, 없으면 다른 한국어 음성. 16kHz mono, gitignore). 사용자가 따로 할 일은 없다.
  macOS 시스템 음성으로 만든 결과물은 재배포하지 않기 위해 각자 생성한다.

수동으로 만들기: `say -v Yuna -o ko_sample.wav --data-format=LEI16@16000 "$(cat ko_sample.txt)"`

한국어 음성이 하나도 없을 때만 STT 관련 verify 항목이 SKIP된다. 시스템 설정 > 손쉬운 사용 > 읽기 및 말하기에서 한국어 음성을 추가하면 된다.
