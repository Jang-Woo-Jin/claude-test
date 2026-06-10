"""로그 분석기 — GitHub 소스 + 실행 로그 → AI 원인/해결책 제시."""
import os
import re
import subprocess
import tempfile
import textwrap
from pathlib import Path

import anthropic
import streamlit as st

# ── 상수 ────────────────────────────────────────────────────────────────────
MAX_FILE_BYTES = 30_000        # 파일 1개 최대 크기 (30 KB)
MAX_TOTAL_CHARS = 120_000      # Claude에게 보낼 소스 코드 전체 최대 길이
MAX_FILES = 60                 # 소스 파일 최대 개수
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
             "dist", "build", ".next", "target", "vendor"}
TEXT_EXTS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".kt", ".cs",
    ".c", ".cpp", ".h", ".hpp", ".go", ".rs", ".rb", ".php",
    ".swift", ".dart", ".vue", ".html", ".css", ".scss",
    ".sh", ".bash", ".zsh", ".yaml", ".yml", ".toml", ".json",
    ".xml", ".sql", ".md", ".txt", ".cfg", ".ini", ".env.example",
}

# ── 페이지 설정 ──────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="로그 분석기",
    page_icon="🔍",
    layout="wide",
)

st.title("🔍 프로그램 로그 분석기")
st.caption("GitHub 저장소 소스 코드 + 실행 로그 → 오류 위치·원인·해결책 자동 분석")

# ── 사이드바 ──────────────────────────────────────────────────────────────────
with st.sidebar:
    st.header("⚙️ 설정")
    api_key = st.text_input(
        "Anthropic API Key",
        type="password",
        value=os.environ.get("ANTHROPIC_API_KEY", ""),
        help="sk-ant-... 형식의 키를 입력하세요.",
    )
    model = st.selectbox(
        "분석 모델",
        ["claude-sonnet-4-6", "claude-haiku-4-5-20251001", "claude-opus-4-8"],
        index=0,
    )
    st.divider()
    st.markdown(
        "**사용 방법**\n"
        "1. GitHub 저장소 URL 입력\n"
        "2. 실행 로그 파일 업로드\n"
        "3. '분석 시작' 클릭\n\n"
        "비공개 저장소는 Personal Access Token을 입력하세요."
    )

# ── 유틸 함수 ─────────────────────────────────────────────────────────────────

def clone_repo(url: str, token: str, branch: str, dest: Path) -> tuple[bool, str]:
    """저장소를 dest 디렉터리에 복제한다. (token이 있으면 HTTPS 인증 포함)"""
    if token:
        # https://token@github.com/... 형식
        url = re.sub(r"https://", f"https://{token}@", url)

    cmd = ["git", "clone", "--depth", "1"]
    if branch:
        cmd += ["--branch", branch]
    cmd += [url, str(dest)]

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        return False, result.stderr
    return True, ""


def collect_source(repo_path: Path) -> dict[str, str]:
    """저장소에서 텍스트 소스 파일을 모아 {상대경로: 내용} dict 반환."""
    files: dict[str, str] = {}
    total_chars = 0

    for fpath in sorted(repo_path.rglob("*")):
        if not fpath.is_file():
            continue
        # 제외 디렉터리
        if any(part in SKIP_DIRS for part in fpath.parts):
            continue
        if fpath.suffix.lower() not in TEXT_EXTS:
            continue
        if fpath.stat().st_size > MAX_FILE_BYTES:
            continue

        try:
            content = fpath.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue

        rel = str(fpath.relative_to(repo_path))
        files[rel] = content
        total_chars += len(content)

        if len(files) >= MAX_FILES or total_chars >= MAX_TOTAL_CHARS:
            break

    return files


def build_source_block(files: dict[str, str]) -> str:
    """소스 코드를 Claude에게 전달할 텍스트 블록으로 변환."""
    parts = []
    for path, content in files.items():
        parts.append(f"### {path}\n```\n{content}\n```")
    return "\n\n".join(parts)


def analyze(api_key: str, model: str, source_block: str, log_text: str) -> str:
    """Claude API로 로그 분석 요청, 결과 마크다운 반환."""
    client = anthropic.Anthropic(api_key=api_key)

    system = textwrap.dedent("""
        당신은 숙련된 소프트웨어 엔지니어입니다.
        사용자가 제공한 **프로그램 소스 코드**와 **실행 로그**를 분석하여
        다음 세 가지를 명확하게 한국어로 답하세요.

        1. **오류 위치** — 오류가 발생한 파일명과 줄 번호(또는 함수/클래스명)
        2. **원인 분석** — 왜 이 오류가 발생했는지 구체적인 이유
        3. **해결 방법** — 실제로 수정해야 할 코드 또는 설정 변경 방법 (코드 예시 포함)

        답변은 마크다운 형식으로 작성하고,
        각 항목을 `## 1. 오류 위치`, `## 2. 원인 분석`, `## 3. 해결 방법` 헤더로 구분하세요.
        비개발자도 이해할 수 있도록 쉬운 언어로 설명하되, 기술적 정확성을 유지하세요.
    """).strip()

    user_msg = (
        f"## 소스 코드\n\n{source_block}\n\n"
        f"---\n\n## 실행 로그\n\n```\n{log_text}\n```"
    )

    message = client.messages.create(
        model=model,
        max_tokens=4096,
        system=system,
        messages=[{"role": "user", "content": user_msg}],
    )
    return message.content[0].text


# ── 메인 UI ──────────────────────────────────────────────────────────────────

col1, col2 = st.columns([3, 2])

with col1:
    st.subheader("1️⃣ GitHub 저장소 연결")
    repo_url = st.text_input(
        "저장소 URL",
        placeholder="https://github.com/사용자명/저장소명",
    )
    col_branch, col_token = st.columns(2)
    with col_branch:
        branch = st.text_input("브랜치 (선택)", placeholder="main")
    with col_token:
        gh_token = st.text_input(
            "GitHub Token (비공개 저장소)",
            type="password",
            placeholder="ghp_...",
        )

with col2:
    st.subheader("2️⃣ 실행 로그 업로드")
    log_file = st.file_uploader(
        "로그 파일 선택",
        type=["txt", "log", "out", "err", "json", "csv"],
        help=".txt / .log 등 텍스트 형식의 로그 파일을 올려주세요.",
    )
    if log_file:
        log_preview = log_file.read().decode("utf-8", errors="replace")
        log_file.seek(0)
        with st.expander("로그 미리보기", expanded=False):
            st.code(log_preview[:3000] + ("…(이하 생략)" if len(log_preview) > 3000 else ""))

st.divider()

run_btn = st.button("🔍 분석 시작", type="primary", use_container_width=True)

if run_btn:
    # 입력 검증
    errors = []
    if not api_key:
        errors.append("사이드바에서 Anthropic API Key를 입력하세요.")
    if not repo_url:
        errors.append("GitHub 저장소 URL을 입력하세요.")
    if not log_file:
        errors.append("로그 파일을 업로드하세요.")
    if errors:
        for e in errors:
            st.error(e)
        st.stop()

    log_text = log_file.read().decode("utf-8", errors="replace")

    with tempfile.TemporaryDirectory() as tmp:
        repo_dest = Path(tmp) / "repo"

        # 1단계: 저장소 복제
        with st.status("📥 저장소 다운로드 중…", expanded=True) as status:
            ok, err_msg = clone_repo(repo_url, gh_token, branch.strip(), repo_dest)
            if not ok:
                status.update(label="다운로드 실패", state="error")
                st.error(f"git clone 실패:\n```\n{err_msg}\n```")
                st.stop()
            status.update(label="저장소 다운로드 완료", state="complete")

        # 2단계: 소스 수집
        with st.status("📂 소스 코드 수집 중…", expanded=False) as status:
            source_files = collect_source(repo_dest)
            if not source_files:
                status.update(label="소스 코드 없음", state="error")
                st.error("분석 가능한 소스 파일을 찾지 못했습니다.")
                st.stop()
            source_block = build_source_block(source_files)
            status.update(
                label=f"소스 코드 수집 완료 — {len(source_files)}개 파일",
                state="complete",
            )

        st.info(
            f"수집된 파일 {len(source_files)}개 / "
            f"총 {len(source_block):,}자 → Claude에게 전송"
        )

        # 3단계: AI 분석
        with st.status("🤖 AI 분석 중… (수십 초 소요될 수 있습니다)", expanded=True) as status:
            try:
                result_md = analyze(api_key, model, source_block, log_text)
                status.update(label="분석 완료", state="complete")
            except anthropic.AuthenticationError:
                status.update(label="인증 실패", state="error")
                st.error("API Key가 잘못되었습니다. 사이드바에서 확인해 주세요.")
                st.stop()
            except Exception as exc:
                status.update(label="분석 오류", state="error")
                st.error(f"분석 중 오류 발생: {exc}")
                st.stop()

    # 결과 출력
    st.divider()
    st.subheader("📋 분석 결과")
    st.markdown(result_md)

    # 수집된 파일 목록 접기
    with st.expander("📁 분석에 사용된 소스 파일 목록", expanded=False):
        for f in source_files:
            st.text(f"  • {f}")
