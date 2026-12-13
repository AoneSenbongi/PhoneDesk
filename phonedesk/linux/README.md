# PhoneDesk for Linux

USB接続したAndroidの画面をLinuxデスクトップに表示し、マウスと物理キーボードで操作できます。管理画面がUSB端末を検出すると、PhoneDeskの映像ウィンドウが開きます。日本語変換はAndroid側のIMEで行います。

## ビルド

Python 3、PyGObject、GTK 3、ADB、SDL 3.2以降、FFmpeg 6.1以降が必要です。次は必要な開発パッケージが提供されているDebian系ディストリビューションでの例です。

~~~sh
sudo apt install adb python3-gi gir1.2-gtk-3.0 wget gcc pkg-config meson ninja-build \
  libsdl3-dev libavformat-dev libavcodec-dev libavutil-dev libswresample-dev
~~~

リポジトリのルートで実行します。公式v5.0.1のサーバーと、このリポジトリからビルドしたクライアントを組み合わせます。

~~~sh
wget -O scrcpy-server https://github.com/Genymobile/scrcpy/releases/download/v5.0.1/scrcpy-server-v5.0.1 &&
  echo '764eb6f79811d5211fe9df341120882ba9994c7a61b897d7bf3fb662e53bc536  scrcpy-server' | sha256sum --check &&
  meson setup build-linux -Dprebuilt_server=scrcpy-server -Dv4l2=false -Dvaapi=false -Dusb=false &&
  meson compile -C build-linux
~~~

`-Dusb=false` で無効になるのはscrcpyのUSB OTG機能です。ADBによるUSB接続とUHID入力は使えます。

## 起動と操作

1. リポジトリのルートで `/usr/bin/python3 phonedesk/linux/phonedesk_linux.py` を実行します。
2. USBデバッグを有効にしたスマホを接続し、スマホに表示される接続確認を許可します。
3. 複数台を接続している場合は、管理画面で操作したい端末を選び、「画面を表示」を押します。映像を閉じた端末を再表示するときも同じボタンを使います。

「詳細」で点灯・消灯・ロック、右回転と復元、音量、キーボード設定、スクショ、USBテザリングを操作できます。PC音声を切り替えると映像ウィンドウも再接続します。PC音声が有効で `wpctl` がある場合は、音量ボタンでPCの既定出力を調節します。それ以外はスマホの音量を調節します。

ディスプレイが複数ある端末では、管理画面に「画面0」などのタブが表示されます。タブを選ぶと、選択した画面へ映像ウィンドウをつなぎ直します。一度に表示する画面は1つです。

映像ウィンドウの左Alt+Oでスマホ本体を消灯し、左Alt+Shift+Oで点灯できます。PCへの音声転送はscrcpyと端末の対応に従います。

「USBアクセス権限を確認してください」と表示された場合は、ディストリビューションのAndroid向けudevルールとユーザー権限を確認し、USBを差し直します。

## WiFiデバッグ

1. スマホの「ワイヤレスデバッグ」を有効にし、表示されたIPアドレスとポートを接続先欄に入力します。
2. 初回は「ペア設定コードによるデバイスのペア設定」を開き、別に表示されるIPアドレスとポート、6桁コードをペア設定欄に入力します。
3. 「WiFiデバッグ接続」を押します。接続した端末はUSB端末と同じ一覧に表示されます。

## PC画面共有

X11セッションで `ffmpeg`、`xdotool`、`python3-aiohttp` を用意します。スマホの接続にはUSBを使います。

1. スマホにPhoneDesk Viewをインストールします。既存のAPKを使うか、JDK 17、Android SDK Platform 36、Build Tools 36.0.0、`zip` を用意して `bash phonedesk/linux/build-phone-view.sh` を実行します。
2. APKをPCからインストールする場合は、起動コマンドに `--phone-view-apk /path/to/phone-desk-view.apk` を追加します。スマホにインストール済みの場合は、通常どおり起動します。
3. 「詳細」の「PC画面を共有」を押します。スマホのPhoneDesk ViewでPC画面を表示し、マウスや文字入力を送れます。「共有を停止」で終了します。

Waylandではスマホのミラーリングを利用できます。PC画面共有はX11向けです。アラーム連動とクリップボード同期は未移植です。

## テスト

~~~sh
python3 -B -m unittest discover -s phonedesk/linux -v
~~~
