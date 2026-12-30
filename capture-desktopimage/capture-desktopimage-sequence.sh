#!/usr/bin/env bash
# 画面キャプチャとページ送りキー送信を自動化する Bash スクリプト。
#
# Ubuntu 22.04 (X11) では gnome-screenshot、Ubuntu 26.04 (Wayland) では
# xdg-desktop-portal (Python 経由) で静止画を連番保存し、xte でキーを送信する。
#
# Attributes:
#   INITIAL_SLEEP_SEC_DEFAULT: 開始前待機秒数の既定値。
#   KEY_AFTER_CAPTURE_SEC: 撮影後からキー送信までの待機秒数。
#   SOUND_FILE: 終了通知音のファイルパス。
#
# Dependencies:
#   - gnome-screenshot: X11 セッションでの画面キャプチャ
#   - xte: XWayland/X11 でのページ送りキー送信
#   - canberra-gtk-play: 終了通知音の再生（任意）
#   - zenity / kdialog: 終了通知ダイアログ（任意、GTK 3 へフォールバック）
#
# Author:
#   Google Gemini collaboration developping
#
# Version:
#   1.0.0 (2019/10/13) Ubuntu22.04/X11版 bash シェルスクリプト
#   2.0.0 (2026/12/29) Ubuntu26.04/Wayland対応および整形ルール準拠

set -euo pipefail

INITIAL_SLEEP_SEC_DEFAULT=5
KEY_AFTER_CAPTURE_SEC=0.5
SOUND_FILE="/usr/share/sounds/Yaru/stereo/system-ready.oga"

# 現在のセッション種別（x11 / wayland / unknown）を判定して出力する。
#
# Args:
#   なし
#
# Returns:
#   0: 判定完了
#
# Stdout:
#   x11 / wayland / unknown
get_session_type() {
    # [ステップ1] XDG_SESSION_TYPE を優先して確認する
    local session_type="${XDG_SESSION_TYPE:-}"
    session_type="${session_type,,}"
    if [[ "$session_type" == "x11" || "$session_type" == "wayland" ]]; then
        echo "$session_type"
        return 0
    fi

    # [ステップ2] ディスプレイ環境変数からフォールバック判定する
    if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
        echo "wayland"
        return 0
    fi
    if [[ -n "${DISPLAY:-}" ]]; then
        echo "x11"
        return 0
    fi
    echo "unknown"
}

# 値が指定範囲の整数かどうかを検証する。
#
# Args:
#   $1: 検証対象の値
#   $2: 最小値
#   $3: 最大値
#
# Returns:
#   0: 範囲内の整数、1: それ以外
is_int_in_range() {
    local target_value="$1"
    local min_value="$2"
    local max_value="$3"
    [[ "$target_value" =~ ^[0-9]+$ ]] && (( target_value >= min_value && target_value <= max_value ))
}

# Wayland の xdg-desktop-portal 経由で静止画を 1 枚保存する。
#
# Args:
#   $1: 保存先の画像ファイルパス
#
# Returns:
#   0: 保存成功、1: 取得失敗またはタイムアウト
capture_wayland_portal_to() {
    local dest_path="$1"

    # [ステップ1] D-Bus / GLib 経由で Screenshot ポータルを呼び出し移動する
    python3 - "$dest_path" <<'PY'
"""xdg-desktop-portal の Screenshot API で静止画を取得し指定パスへ移動する。"""

from pathlib import Path
import secrets
import shutil
import sys
from typing import Any
from urllib.parse import unquote, urlparse

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

PORTAL_TIMEOUT_SEC: int = 30


def capture_portal_image(dest_path: Path, timeout_sec: int = PORTAL_TIMEOUT_SEC) -> Path | None:
    """ポータルの Response シグナルを待ち受け、一時保存された画像パスを返す。

    Args:
        dest_path (Path): 最終保存先パス（検証・移動計画の基準）。
        timeout_sec (int): 応答待ちのタイムアウト秒数。

    Returns:
        Path | None: 取得できた一時画像ファイルパス。失敗時は ``None``。
    """
    # [ステップ1] D-Bus セッションバスと Screenshot インターフェースを初期化する
    _ = dest_path
    DBusGMainLoop(set_as_default=True)
    session_bus: dbus.SessionBus = dbus.SessionBus()
    portal_proxy: dbus.proxies.ProxyObject = session_bus.get_object(
        "org.freedesktop.portal.Desktop",
        "/org/freedesktop/portal/desktop",
    )
    screenshot_iface: dbus.Interface = dbus.Interface(
        portal_proxy, "org.freedesktop.portal.Screenshot"
    )

    # [ステップ2] リクエストパスを組み立て、応答受信用コールバックを登録する
    sender_name: str = session_bus.get_unique_name().lstrip(":").replace(".", "_")
    request_token: str = f"shot_{secrets.token_hex(8)}"
    request_path: str = (
        f"/org/freedesktop/portal/desktop/request/{sender_name}/{request_token}"
    )
    captured_path_holder: dict[str, Path | None] = {"path": None}
    main_loop: GLib.MainLoop = GLib.MainLoop()

    def handle_portal_response(response_code: int, response_data: dict[str, Any]) -> None:
        """ポータル応答から file:// URI を抽出し、メインループを終了する。

        Args:
            response_code (int): ポータル応答コード（0 で成功）。
            response_data (dict[str, Any]): 応答メタデータ辞書。
        """
        if response_code == 0 and "uri" in response_data:
            parsed_uri = urlparse(str(response_data["uri"]))
            if parsed_uri.scheme == "file":
                captured_path_holder["path"] = Path(unquote(parsed_uri.path))
        main_loop.quit()

    session_bus.add_signal_receiver(
        handle_portal_response,
        signal_name="Response",
        dbus_interface="org.freedesktop.portal.Request",
        bus_name="org.freedesktop.portal.Desktop",
        path=request_path,
    )

    # [ステップ3] スクリーンショット要求を送信し、タイムアウト付きで待機する
    screenshot_iface.Screenshot("", {"handle_token": request_token})
    timeout_source_id: int = GLib.timeout_add_seconds(timeout_sec, main_loop.quit)
    try:
        main_loop.run()
    finally:
        GLib.source_remove(timeout_source_id)

    return captured_path_holder["path"]


def main() -> int:
    """コマンド引数で受け取った保存先へ、ポータル経由の画像を移動する。

    Returns:
        int: 正常終了時は ``0``、取得失敗時は ``1``。
    """
    # [ステップ1] 保存先パスを取得してポータル撮影を実行する
    dest_path: Path = Path(sys.argv[1])
    captured_path: Path | None = capture_portal_image(dest_path)

    # [ステップ2] 一時ファイルの存在を確認し、指定パスへ移動する
    if captured_path is None or not captured_path.exists():
        return 1
    shutil.move(str(captured_path), str(dest_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
PY
}

# 終了通知ダイアログを表示する（zenity -> kdialog -> GTK 3 の順にフォールバック）。
#
# Args:
#   $1: ダイアログに表示するメッセージ
#
# Returns:
#   0: 処理完了
show_finish_dialog() {
    local message="$1"

    # [ステップ1] zenity / kdialog を優先して表示する
    if command -v zenity >/dev/null 2>&1; then
        zenity --info --title="完了" --text="$message" >/dev/null 2>&1 && return 0
    fi
    if command -v kdialog >/dev/null 2>&1; then
        kdialog --title "完了" --msgbox "$message" >/dev/null 2>&1 && return 0
    fi

    # [ステップ2] GTK 3 メッセージダイアログへフォールバックする
    python3 - "$message" <<'PY' >/dev/null 2>&1 || true
"""GTK 3 を用いて終了通知メッセージダイアログを表示する。"""

import sys
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk


def show_info_dialog(dialog_message: str) -> None:
    """情報ダイアログを表示し、OK 押下後に破棄する。

    Args:
        dialog_message (str): ダイアログに表示する文言。

    Returns:
        None: 戻り値なし。
    """
    # [ステップ1] ダイアログを生成して表示し、完了後に破棄する
    message_dialog = Gtk.MessageDialog(
        flags=0,
        message_type=Gtk.MessageType.INFO,
        buttons=Gtk.ButtonsType.OK,
        text=dialog_message,
    )
    message_dialog.run()
    message_dialog.destroy()


if __name__ == "__main__":
    show_info_dialog(sys.argv[1])
PY
}

# [ステップ1] 対話入力で実行パラメータを取得する
read -rp "開始前待機秒数 (0-60, デフォルト=${INITIAL_SLEEP_SEC_DEFAULT})? : " initial_sleep_sec
if [[ -z "$initial_sleep_sec" ]]; then
    initial_sleep_sec="$INITIAL_SLEEP_SEC_DEFAULT"
elif ! is_int_in_range "$initial_sleep_sec" 0 60; then
    echo "整数以外または 0〜60 の範囲外が入力されました"
    exit 1
fi
echo "INITIAL_SLEEP_SEC = $initial_sleep_sec"

read -rp "画面キャプチャ枚数 (1-100)? : " page_max
if ! is_int_in_range "$page_max" 1 100; then
    echo "整数以外または 1〜100 の範囲外が入力されました"
    exit 1
fi
echo "PAGE_MAX = $page_max"

read -rp "キャプチャ間インターバル秒数 (1-10)? : " interval_sleep_sec
if ! is_int_in_range "$interval_sleep_sec" 1 10; then
    echo "整数以外または 1〜10 の範囲外が入力されました"
    exit 1
fi
echo "INTERVAL_SLEEP_SEC = $interval_sleep_sec"

read -rp "キーボード入力のエミュレーション (Left/Right)? : " keyboard_shot
if [[ "$keyboard_shot" != "Left" && "$keyboard_shot" != "Right" ]]; then
    echo "Left/Right以外が入力されました"
    exit 1
fi
echo "KEYBOARD_SHOT = $keyboard_shot"

# [ステップ2] セッション種別と保存先を確認して開始待機する
session_type="$(get_session_type)"
out_dir="$(pwd)"
echo "SESSION_TYPE = $session_type"

read -rp "Enterキーを押すと、${initial_sleep_sec}秒後から画面キャプチャを開始し、カレントディレクトリ（${out_dir}）に画像を保存します :" dummy_input
: "$dummy_input"

sleep "$initial_sleep_sec"

# [ステップ3] 指定枚数ぶんの画面キャプチャとページ送りを繰り返す
for ((page_cur=0; page_cur<page_max; page_cur++)); do
    cur_time="$(date '+%Y-%m-%d-%H-%M-%S-%3N')"
    dest_path="${out_dir}/${cur_time}.png"

    echo "save image to ... ${cur_time}.png"
    if [[ "$session_type" == "x11" ]]; then
        if ! gnome-screenshot -f "$dest_path"; then
            echo "取得失敗（gnome-screenshot）" >&2
            break
        fi
    else
        if ! capture_wayland_portal_to "$dest_path"; then
            echo "取得失敗（Portal キャンセルまたはタイムアウト）" >&2
            break
        fi
    fi

    if (( page_cur < page_max - 1 )); then
        sleep "$KEY_AFTER_CAPTURE_SEC"
        echo "key push ... $keyboard_shot"
        xte "key $keyboard_shot"
        echo "sleep ... $interval_sleep_sec"
        sleep "$interval_sleep_sec"
    fi
done

# [ステップ4] 終了通知音とダイアログを表示する
echo "終了しました"
if [[ -x /usr/bin/canberra-gtk-play && -f "$SOUND_FILE" ]]; then
    /usr/bin/canberra-gtk-play --file="$SOUND_FILE" || true
fi
show_finish_dialog "終了しました"
