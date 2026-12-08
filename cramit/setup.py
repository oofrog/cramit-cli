import json
import shutil
import subprocess
import sys
from pathlib import Path

INSTALL = "curl -fsSL https://claude.ai/install.sh | bash"


class SetupError(RuntimeError):
    pass


def claude_path() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    # 공식 설치 스크립트가 넣는 곳. 설치 직후에는 아직 PATH에 없다.
    local = Path.home() / ".local" / "bin" / "claude"
    return str(local) if local.exists() else None


def auth_status(claude: str) -> dict:
    proc = subprocess.run([claude, "auth", "status", "--json"], capture_output=True, text=True, timeout=60)
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return {}


def ask(question: str) -> bool:
    # 스킬·백그라운드 실행처럼 답할 사람이 없으면 묻지 않는다.
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return False
    return answer in ("", "y", "yes", "네", "예", "ㅇ")


def ensure_claude() -> str:
    claude = claude_path()
    if claude is None:
        why = "cramit은 페이지 매칭과 교정에 Claude 구독을 씁니다. Claude Code(claude 명령)가 설치되어 있지 않습니다."
        if not ask(f"{why}\n지금 설치할까요? ({INSTALL})"):
            hint = f"설치: {INSTALL}\n설치한 뒤 claude auth login 으로 로그인하고 다시 실행해 주세요."
            raise SetupError(hint if sys.stdin.isatty() else f"{why}\n{hint}")
        subprocess.run(INSTALL, shell=True)
        claude = claude_path()
        if claude is None:
            raise SetupError(f"Claude Code를 설치하지 못했습니다. 직접 설치해 주세요: {INSTALL}")

    status = auth_status(claude)
    if not status.get("loggedIn"):
        why = "Claude에 로그인되어 있지 않습니다."
        if not ask(f"{why} 지금 브라우저로 로그인할까요?"):
            hint = "터미널에서 claude auth login 을 실행해 로그인한 뒤 다시 실행해 주세요."
            raise SetupError(hint if sys.stdin.isatty() else f"{why} {hint}")
        subprocess.run([claude, "auth", "login", "--claudeai"])
        status = auth_status(claude)
        if not status.get("loggedIn"):
            raise SetupError("로그인이 끝나지 않았습니다. claude auth login 을 실행해 로그인한 뒤 다시 실행해 주세요.")

    if status.get("authMethod") != "claude.ai":
        print("주의: Claude 구독이 아니라 API 키로 로그인되어 있어 쓴 만큼 요금이 나갑니다. "
              "구독으로 쓰려면 claude auth login --claudeai 로 다시 로그인하세요.", file=sys.stderr)
    return claude
