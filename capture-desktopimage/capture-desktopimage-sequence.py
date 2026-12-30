#!/usr/bin/env python3
"""画面キャプチャとページ送りキー送信を自動化するスクリプト。

X11 セッションでは gnome-screenshot、Wayland セッションでは xdg-desktop-portal を
用いて静止画を連番保存し、xte（または ydotool）でページ送りキーを送信する。

Attributes:
    BASE_DIR (Path): スクリプト配置ディレクトリの基準パス。
    INITIAL_SLEEP_SEC (int): 開始前待機秒数の既定値。
    KEY_AFTER_CAPTURE_SEC (float): 撮影後からキー送信までの待機秒数。
    PORTAL_TIMEOUT_SEC (int): Portal 応答待ちのタイムアウト秒数。
    SOUND_FILE (Path): 終了通知音のファイルパス。
    VALID_KEYS (tuple[str, ...]): 許可するキー名の一覧。
    KEY_CODES (dict[str, str]): キー名と Linux キーコードの対応表。

Author:
    Google Gemini collaboration developping

Version:
    1.0.0 (2019/10/13) Ubuntu22.04/X11版 bash シェルスクリプト
    2.0.0 (2026/12/28) Ubuntu26.04/Wayland対応 Pythonスクリプト
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import time
from urllib.parse import unquote, urlparse

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

BASE_DIR: Path = Path(__file__).resolve().parent
INITIAL_SLEEP_SEC: int = 5
KEY_AFTER_CAPTURE_SEC: float = 0.5
PORTAL_TIMEOUT_SEC: int = 30
SOUND_FILE: Path = Path("/usr/share/sounds/Yaru/stereo/system-ready.oga")

VALID_KEYS: tuple[str, ...] = ("Left", "Right")
KEY_CODES: dict[str, str] = {
    "Left": "105",   # KEY_LEFT
    "Right": "106",  # KEY_RIGHT
}


def get_session_type() -> str:
    """現在のセッション種別を判定して返す。

    Returns:
        str: ``"x11"``、``"wayland"``、または ``"unknown"``。
    """
    # [ステップ1] 環境変数 XDG_SESSION_TYPE を優先して確認する
    session_type: str = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    if session_type in {"x11", "wayland"}:
        return session_type

    # [ステップ2] ディスプレイ環境変数からフォールバック判定する
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def capture_once_via_gnome_screenshot(dest_path: Path) -> bool:
    """X11 セッション向けに gnome-screenshot で静止画を 1 枚保存する。

    Args:
        dest_path (Path): 保存先の画像ファイルパス。

    Returns:
        bool: 保存に成功した場合は ``True``、失敗した場合は ``False``。
    """
    # [ステップ1] コマンドの存在を確認する
    if shutil.which("gnome-screenshot") is None:
        return False

    # [ステップ2] gnome-screenshot を実行して出力ファイルを確認する
    proc: subprocess.CompletedProcess[str] = subprocess.run(
        ["gnome-screenshot", "-f", str(dest_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and dest_path.is_file()


def capture_once_via_portal(timeout_sec: int = PORTAL_TIMEOUT_SEC) -> Path | None:
    """xdg-desktop-portal の Screenshot を呼び出し、保存された画像パスを返す。

    Args:
        timeout_sec (int): 応答待ちのタイムアウト秒数。

    Returns:
        Path | None: 取得できた画像ファイルのパス。失敗時は ``None``。
    """
    # [ステップ1] D-Bus セッションバスとポータルインターフェースを初期化する
    DBusGMainLoop(set_as_default=True)
    bus: dbus.SessionBus = dbus.SessionBus()
    portal: dbus.proxies.ProxyObject = bus.get_object(
        "org.freedesktop.portal.Desktop",
        "/org/freedesktop/portal/desktop",
    )
    screenshot_iface: dbus.Interface = dbus.Interface(
        portal, "org.freedesktop.portal.Screenshot"
    )

    # [ステップ2] リクエストパスと応答受信コールバックを登録する
    sender: str = bus.get_unique_name().lstrip(":").replace(".", "_")
    token: str = f"shot_{secrets.token_hex(8)}"
    request_path: str = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
    result_holder: dict[str, Path | None] = {"path": None}
    loop: GLib.MainLoop = GLib.MainLoop()

    def on_response(response: int, results: dict) -> None:
        """Portal の Response シグナルからローカルファイルパスを抽出する。

        Args:
            response (int): ポータル応答コード（0 で成功）。
            results (dict): 応答メタデータ辞書。
        """
        if response == 0 and "uri" in results:
            parsed = urlparse(str(results["uri"]))
            if parsed.scheme == "file":
                result_holder["path"] = Path(unquote(parsed.path))
        loop.quit()

    bus.add_signal_receiver(
        on_response,
        signal_name="Response",
        dbus_interface="org.freedesktop.portal.Request",
        bus_name="org.freedesktop.portal.Desktop",
        path=request_path,
    )

    # [ステップ3] スクリーンショット要求を送信し、タイムアウト付きで待機する
    screenshot_iface.Screenshot("", {"handle_token": token})
    timer_id: int = GLib.timeout_add_seconds(timeout_sec, loop.quit)
    try:
        loop.run()
    finally:
        GLib.source_remove(timer_id)

    return result_holder["path"]


def send_key_page(key_name: str) -> tuple[bool, str]:
    """XWayland 経由の xte を優先し、ページ送りキーを送信する。

    Args:
        key_name (str): 送信するキー名（``"Left"`` または ``"Right"``）。

    Returns:
        tuple[bool, str]: 送信成否と使用バックエンド（または理由）の組。
    """
    # [ステップ1] 入力キー名を検証する
    if key_name not in VALID_KEYS:
        return False, "未対応キー"

    # [ステップ2] xte を優先してキー送信を試行する
    if shutil.which("xte") is not None:
        proc: subprocess.CompletedProcess[str] = subprocess.run(
            ["xte", f"key {key_name}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return True, "xte"

    # [ステップ3] ydotool へフォールバックしてキー送信を試行する
    if shutil.which("ydotool") is not None:
        code: str = KEY_CODES[key_name]
        proc = subprocess.run(
            ["ydotool", "key", f"{code}:1", f"{code}:0"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return True, "ydotool"

    return False, "利用可能なキー送信コマンドなし"


def play_finish_sound() -> None:
    """終了通知音を再生する。

    Returns:
        None: 戻り値なし。
    """
    # [ステップ1] 再生コマンドと音声ファイルの存在を確認して再生する
    player: Path = Path("/usr/bin/canberra-gtk-play")
    if player.is_file() and SOUND_FILE.is_file():
        subprocess.run([str(player), f"--file={SOUND_FILE}"], check=False)


def show_finish_dialog(message: str = "終了しました") -> None:
    """終了通知ダイアログを表示する。

    Args:
        message (str): ダイアログに表示するメッセージ。

    Returns:
        None: 戻り値なし。
    """
    # [ステップ1] zenity での表示を試行する
    if shutil.which("zenity") is not None:
        proc: subprocess.CompletedProcess[str] = subprocess.run(
            ["zenity", "--info", "--title=完了", f"--text={message}"],
            check=False,
        )
        if proc.returncode == 0:
            return

    # [ステップ2] kdialog へフォールバックする
    if shutil.which("kdialog") is not None:
        proc = subprocess.run(
            ["kdialog", "--title", "完了", "--msgbox", message],
            check=False,
        )
        if proc.returncode == 0:
            return

    # [ステップ3] GTK 3 メッセージダイアログへフォールバックする
    gtk_code: str = (
        "import gi; gi.require_version('Gtk', '3.0'); "
        "from gi.repository import Gtk; "
        "dlg = Gtk.MessageDialog("
        "flags=0, message_type=Gtk.MessageType.INFO, "
        f"buttons=Gtk.ButtonsType.OK, text={message!r}); "
        "dlg.run(); dlg.destroy()"
    )
    subprocess.run(["python3", "-c", gtk_code], check=False)


def prompt_optional_int_in_range(
    label: str, default_val: int, min_val: int, max_val: int
) -> int:
    """指定範囲の整数を入力させる（空欄時は既定値を返す）。

    Args:
        label (str): 入力プロンプト文字列。
        default_val (int): 空欄時に返す既定値。
        min_val (int): 許容する最小値。
        max_val (int): 許容する最大値。

    Returns:
        int: 検証済みの整数値。
    """
    # [ステップ1] 入力値を取得し、空欄なら既定値を返す
    raw: str = input(label).strip()
    if raw == "":
        return default_val

    # [ステップ2] 整数形式と範囲を検証する
    if not raw.isdigit():
        raise ValueError(f"整数以外が入力されました: {raw!r}")
    value: int = int(raw)
    if not (min_val <= value <= max_val):
        raise ValueError(f"{min_val}〜{max_val}の範囲外です: {value}")
    return value


def prompt_int_in_range(label: str, min_val: int, max_val: int) -> int:
    """指定範囲の整数を入力させる。

    Args:
        label (str): 入力プロンプト文字列。
        min_val (int): 許容する最小値。
        max_val (int): 許容する最大値。

    Returns:
        int: 検証済みの整数値。
    """
    # [ステップ1] 入力値の整数形式と範囲を検証する
    raw: str = input(label).strip()
    if not raw.isdigit():
        raise ValueError(f"整数以外が入力されました: {raw!r}")
    value: int = int(raw)
    if not (min_val <= value <= max_val):
        raise ValueError(f"{min_val}〜{max_val}の範囲外です: {value}")
    return value


def prompt_key_name(label: str) -> str:
    """Left または Right を入力させる。

    Args:
        label (str): 入力プロンプト文字列。

    Returns:
        str: 検証済みのキー名。
    """
    # [ステップ1] 入力キー名を検証する
    key_name: str = input(label).strip()
    if key_name not in VALID_KEYS:
        raise ValueError(f"Left/Right 以外が入力されました: {key_name!r}")
    return key_name


def main() -> None:
    """対話入力で条件を受け取り、連番キャプチャとページ送りを実行する。

    Returns:
        None: 戻り値なし。
    """
    # [ステップ1] 対話入力で実行パラメータを取得する
    initial_sleep_sec: int = prompt_optional_int_in_range(
        f"開始前待機秒数 (0-60, デフォルト={INITIAL_SLEEP_SEC})? : ",
        INITIAL_SLEEP_SEC,
        0,
        60,
    )
    print(f"INITIAL_SLEEP_SEC = {initial_sleep_sec}")

    page_max: int = prompt_int_in_range("画面キャプチャ枚数 (1-100)? : ", 1, 100)
    print(f"PAGE_MAX = {page_max}")

    interval_sec: int = prompt_int_in_range(
        "キャプチャ間インターバル秒数 (1-10)? : ", 1, 10
    )
    print(f"INTERVAL_SLEEP_SEC = {interval_sec}")

    key_shot: str = prompt_key_name(
        "キーボード入力のエミュレーション (Left/Right)? : "
    )
    print(f"KEYBOARD_SHOT = {key_shot}")

    # [ステップ2] 保存先とセッション種別を確認して開始待機する
    out_dir: Path = Path.cwd()
    session_type: str = get_session_type()
    print(f"SESSION_TYPE = {session_type}")
    input(
        f"Enterキーを押すと、{initial_sleep_sec}秒後から画面キャプチャを開始し、"
        f"カレントディレクトリ（{out_dir}）に画像を保存します :"
    )
    time.sleep(initial_sleep_sec)

    # [ステップ3] 指定枚数ぶんの画面キャプチャとページ送りを繰り返す
    for page_index in range(page_max):
        stamp: str = datetime.now().strftime("%Y-%m-%d-%H-%M-%S-%f")[:-3]
        dest_path: Path = out_dir / f"{stamp}.png"

        print(f"[{page_index + 1}/{page_max}] save image to ... {dest_path.name}")
        if session_type == "x11":
            if not capture_once_via_gnome_screenshot(dest_path):
                print(f"[{page_index + 1}/{page_max}] 取得失敗（gnome-screenshot）")
                break
        else:
            src_path: Path | None = capture_once_via_portal()
            if src_path is None or not src_path.exists():
                print(f"[{page_index + 1}/{page_max}] 取得失敗（キャンセルまたはタイムアウト）")
                break
            shutil.move(str(src_path), str(dest_path))

        if page_index < page_max - 1:
            if KEY_AFTER_CAPTURE_SEC > 0:
                time.sleep(KEY_AFTER_CAPTURE_SEC)

            print(f"[{page_index + 1}/{page_max}] key push ... {key_shot}")
            send_ok: bool
            backend: str
            send_ok, backend = send_key_page(key_shot)
            if send_ok:
                print(f"[{page_index + 1}/{page_max}] キー送信完了 ({backend}): {key_shot}")
            else:
                print(
                    f"[{page_index + 1}/{page_max}] キー送信失敗 ({backend})。"
                    f"手動で {key_shot} を押してください"
                )

            print(f"[{page_index + 1}/{page_max}] sleep ... {interval_sec}")
            time.sleep(interval_sec)

    # [ステップ4] 終了通知音とダイアログを表示する
    print("終了しました")
    play_finish_sound()
    show_finish_dialog("終了しました")


if __name__ == "__main__":
    main()

