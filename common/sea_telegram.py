"""Read a crawler's local Telegram settings and send one bounded notification."""
import argparse
import json
import os
import re
import ssl
import subprocess
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def local_credentials(folder):
    config_path = Path(folder) / ".env.telegram"
    try:
        lines = config_path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return None
    values = {}
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
            values[key.strip()] = value.strip().strip('"\'')
    token = values.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = values.get("TELEGRAM_CHAT_ID", "")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("Invalid Telegram bot token format")
    if not re.fullmatch(r"-?[0-9]+|@[A-Za-z0-9_]+", chat_id):
        raise ValueError("Invalid Telegram chat ID format")
    return {"token": token, "chat_id": chat_id}


def _send_with_windows_curl(request):
    curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
    # The URL contains the bot token. Pass it through stdin to keep it out of process arguments.
    config = (
        f'url = "{request.full_url}"\n'
        'header = "Content-Type: application/x-www-form-urlencoded"\n'
        f'data-binary = "{request.data.decode("ascii")}"\n'
    )
    result = subprocess.run(
        [str(curl), "--disable", "--config", "-", "--silent", "--fail", "--max-time", "10"],
        input=config, text=True, capture_output=True, timeout=12,
    )
    return result.returncode == 0 and json.loads(result.stdout).get("ok") is True


def send(folder, message):
    try:
        credentials = local_credentials(folder)
        if credentials is None:
            return "미설정"
        data = urlencode({"chat_id": credentials["chat_id"], "text": message[:3500]}).encode("utf-8")
        request = Request(f"https://api.telegram.org/bot{credentials['token']}/sendMessage", data=data)
        try:
            with urlopen(request, timeout=10) as response:
                accepted = json.load(response).get("ok") is True
        except URLError as exc:
            if os.name != "nt" or not isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise
            accepted = _send_with_windows_curl(request)
        if accepted:
            return "발송 성공"
    except HTTPError as exc:
        return f"발송 실패 (Telegram HTTP {exc.code})"
    except Exception:
        pass
    return "발송 실패 (설정 또는 네트워크 확인)"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder")
    parser.add_argument("retailer")
    parser.add_argument("category")
    parser.add_argument("exit_code", type=int)
    parser.add_argument("--partial-code", type=int)
    parser.add_argument("--log")
    parser.add_argument("--batch")
    parser.add_argument("--step")
    args = parser.parse_args()
    if args.category.upper() == "HHP":
        return
    code = args.exit_code
    if code == 0:
        icon, status = "🟢", "실행 완료"
    elif code in (130, -1073741510, 3221225786):
        icon, status = "⚪", "사용자 중단"
    elif code == args.partial_code:
        icon, status = "🟠", "부분 실패"
    else:
        icon, status = "🔴", "실행 오류"
    lines = [f"{icon} [미국 {args.retailer} {args.category.upper()}] {status}", "", f"• 종료 코드: {code}"]
    for label, value in (("배치", args.batch), ("실패 단계", args.step)):
        if value:
            lines.append(f"• {label}: {value}")
    if args.log:
        lines.extend(("", f"📄 로그: {args.log}"))
    message = "\n".join(lines)
    print(f"[TELEGRAM] {send(args.folder, message)}")


if __name__ == "__main__":
    main()
