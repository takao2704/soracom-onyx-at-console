# soracom-onyx-at-console

SORACOM Onyx に内蔵されている Quectel EG25-G へ、PyUSB 経由で AT コマンドを送るための小さなツールです。

macOS で Onyx を USB 接続したとき、USB デバイスとしては見えていても `/dev/cu.*` のシリアルポートが作られないことがあります。このリポジトリでは、OS のシリアルドライバーに依存せず、USB bulk endpoint に直接アクセスします。

- `eg25-at`: AT コマンドを 1 回ずつ実行する CLI
- `eg25-pty`: AT インターフェースを PTY として公開し、`screen` などから使うブリッジ

## 対象

- SORACOM Onyx
- Quectel EG25-G が USB デバイスとして見えている環境
- Python 3.10 以降

`eg25-at` は PyUSB/libusb が使える環境で動作します。`eg25-pty` は POSIX PTY を使うため、macOS/Linux 向けです。

## 事前準備

macOS では libusb をインストールします。

```bash
brew install libusb
```

Python の仮想環境を作ってインストールします。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```

Linux では、必要に応じて libusb と udev ルールを用意してください。Windows では、PyUSB が参照できる libusb backend とデバイスドライバー設定が必要です。

## デバイス確認

macOS では、USB デバイスとして Onyx 内部の EG25-G が見えているか確認します。

```bash
system_profiler -listDataTypes | grep USB
system_profiler SPUSBHostDataType | grep -Ei -A 12 'EG25|Quectel|2c7c|0125'
```

例:

```text
EG25-G:
  Manufacturer: Quectel
  USB Vendor ID: 0x2c7c
  USB Product ID: 0x0125
```

PyUSB から見える interface は次のコマンドで確認できます。

```bash
eg25-at --list
```

## AT コマンドを 1 回実行する

```bash
eg25-at AT ATI AT+QCCID
```

interface を明示する場合は `--interface` を指定します。今回の検証環境では `2` でしたが、環境によって異なる可能性があるため、まず `--list` の結果を確認してください。

```bash
eg25-at --interface 2 AT
```

## screen から使う

別ターミナルで PTY ブリッジを起動します。

```bash
eg25-pty --symlink /tmp/eg25-at
```

その後、`screen` から接続します。

```bash
screen /tmp/eg25-at 115200
```

baud rate は PTY では実質使われませんが、`screen` の指定形式に合わせて `115200` を指定しています。

## 注意点

- このツールは `/dev/cu.*` を作るものではありません。
- 他のプロセスが同じ USB interface を占有している場合は失敗します。
- Onyx を抜き差しした場合は、PTY ブリッジを起動し直してください。
- SIM の接続状態や AT コマンドの可否は、モデム側の状態に依存します。

## 参考

[SORACOM Onyx の AT コマンド実行手順](https://users.soracom.io/ja-jp/guides/usb-dongles/soracom-onyx/at-command/)
