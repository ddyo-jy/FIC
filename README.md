# Fault Injection Converter (For RTL Code)
1. RTL Code에서 always 구문으로 선언되는 F/F 영역에서 입력으로 보이는 신호를 force가 가능하도록 함
   1. 여러 조건이 묶여있는 신호를 하나의 신호로 변경
   2. `ifdef문을 사용하여 기존 회로를 건들지 않고, F/F 영역의 입력 신호 변경
3. 변환 대상: `always_ff` 및 `always @(posedge/negedge ...)` 순차 블록

## 실행 환경
1. 별도 conda 환경 생성 (Python 3.12)
```bash
conda create -y -n fic_py312 python=3.12
```
2. 별도 패키지 설치 없이 표준 라이브러리만 사용

## CLI 실행
```bash
conda run -n fic_py312 python -m fault_injection_converter \
  --input <파일 또는 디렉토리> \
  --output out \
  --extensions .v,.sv,.svh \
  --ifdef-mode off \
  --ifdef-macro FAULT_INJECTION_CONVERTER
```

### 주요 옵션
- `--input`: 단일 파일 또는 디렉토리
- `--output`: 출력 루트 디렉토리 (기본 `out`)
- `--extensions`: 디렉토리 스캔 시 대상 확장자 목록 (기본 `.v,.sv,.svh`)
- `--ifdef-mode`: `off` 또는 `on`
- `--ifdef-macro`: `ifdef-mode=on` 일 때 사용할 매크로명
- `--fail-fast`: 파싱 실패 시 즉시 종료 (미지정 시 실패 파일 건너뛰고 계속 진행)

## 동작 규칙
1. 원본 파일은 수정하지 않음
2. 출력은 `out/` 아래에 입력 경로 구조를 유지하여 생성
3. 파싱 실패 발생 시 stderr에 즉시 `[PARSE_FAIL] ...` 출력
4. 파싱 실패 상세는 `<output>/logs/parse_failures.log`에 append
5. 처리 종료 시 요약(summary)에 실패 건수와 로그 경로 출력

## 테스트
```bash
conda run -n fic_py312 python -m unittest discover -s tests -v
```
