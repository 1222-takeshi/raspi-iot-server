# ESP32 シリアルレス・デバッグガイド

USB シリアルを繋がずに ESP32（wifi-climate ファームウェア）を診断・復旧・更新する手順。

## 前提

- ファームウェア: `mcu-hal-sim-rs/firmware/original-esp32-wifi-climate`
  - 30秒ごとにセンサーデータを HTTP POST
  - バックグラウンドで OTA サーバー（ポート 8080）が常時稼働
- サーバー: Raspberry Pi (192.168.1.220) の FastAPI

## 1. ワンコマンド診断

Raspberry Pi 上で:

```bash
bash scripts/diagnose-device.sh work-room             # IP 自動検出
bash scripts/diagnose-device.sh work-room 192.168.1.208
```

チェック内容:

| # | チェック | NG のときの意味 |
|---|---------|----------------|
| 1 | IoT サーバー `/health` | サーバー停止（ESP32 は無関係） |
| 2 | `/api/sensors/latest` の受信経過時間 | 90秒超 = WARN（欠測の可能性）、600秒超 = NG（送信停止）|
| 3 | ESP32 への ping | WiFi 未接続・電源断・IP 変更 |
| 4 | OTA ポート 8080 | 閉じている = ファーム異常。開いていても updater/wifi-climate のどちらかは別途判別（§2 末尾） |
| 5 | サーバーログの POST 履歴 | 最後に届いた時刻の確認 |

## 2. 症状別の切り分けフロー

```
ダッシュボードに出ない
├─ サーバー /health が死んでいる → サーバー再起動（ESP32 は無実）
├─ ping 不達
│   ├─ 電源を確認（LED 点灯？ LCD に温度表示ある？）
│   │   └─ 何も表示なし → 電源不良。USB 電源アダプタを交換
│   └─ ルーターの DHCP リース一覧で MAC 24:62:ab:f9:22:8c を探す
│       （IP が変わっただけなら ping 先を変えて再診断）
└─ ping 到達するが POST が来ない
    ├─ どちらのファームが動いているか判別（下記コマンド）
    │   ├─ updater (app0) に滞留 → OTA 送信が途中で失敗した状態。
    │   │   §3 手順 3（curl で /ota 送信）を再実行すれば復帰する
    │   └─ wifi-climate なのに POST が来ない → サーバー IP 変更が原因かも
    │       （ファームは RASPI_IP=192.168.1.220 を焼き込み。Pi の IP を固定すること）
    └─ ポート 8080 も閉じている → ファームがクラッシュループ。§4 で復旧
```

どちらのファームが応答しているかの判別（副作用なし）:

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://<ESP32のIP>:8080/
# 400 = wifi-climate（運用ファーム）が稼働中
# 404 = updater に滞留中 → §3 手順 3 で wifi-climate を送り込む
```

## 3. OTA ファームウェア更新（シリアル不要・実機実証済み）

デュアルスロット構成: **app0 = ESP-IDF updater 常駐、app1 = wifi-climate 運用**。
wifi-climate 内でのフラッシュ書き込みは esp-wifi と競合してハングするため、
書き込みは updater（ESP-IDF が WiFi/フラッシュ共存を正しく処理）が担う。

開発マシン（Mac）の `mcu-hal-sim-rs` リポジトリで:

```bash
source ~/export-esp.sh   # xtensa ツールチェーン

# 1. 新ファームをビルドして OTA イメージを作成
cd firmware/original-esp32-wifi-climate
WIFI_SSID=TP_Link_Living WIFI_PSK=<psk> \
RASPI_IP=192.168.1.220 DEVICE_ID=work-room cargo build --release
espflash save-image --chip esp32 \
  target/xtensa-esp32-none-elf/release/original-esp32-wifi-climate /tmp/fw.bin

# 2. wifi-climate を updater に切り替える（ダブルリブート、~20秒）
curl -X POST http://<ESP32のIP>:8080/switch
#    → "switching to updater"

# 3. updater にファームを送信（620KB で 2〜3 分、ストリーミング書き込み）
sleep 20
curl -X POST -H "Content-Type: application/octet-stream" \
  --data-binary @/tmp/fw.bin --max-time 240 http://<ESP32のIP>:8080/ota
#    → "OTA OK" が返れば成功。自動再起動して新 wifi-climate が立ち上がる
```

更新後の確認（Pi 上で）:

```bash
bash scripts/diagnose-device.sh work-room   # 90秒以内に受信が再開すればOK
```

仕組み: `/switch` は RTC RAM にフラグを書いてリセットし、次回ブート冒頭
（WiFi 初期化前＝フラッシュ書き込みが安全な唯一の区間）で otadata を
seq-1 に書き換えて updater スロットを起動する。

## 4. シリアルが必要になるケース

通常運用では不要。以下の場合のみ USB 接続:

- **updater 自体を更新するとき**（updater 経由の OTA は反対スロット = app1 に
  書かれてしまうため、app0 の更新は USB のみ）
- otadata が壊れて両スロットとも起動しない場合の復旧

```bash
# Mac で。ポートを間違えないこと:
#   CP2102 (/dev/cu.usbserial-0001) = 対象 ESP32
#   CH340  (/dev/cu.usbserial-1130) = ESP32CAM（触らない）
espflash erase-region --port /dev/cu.usbserial-0001 0xe000 0x2000  # otadata 消去
espflash reset --port /dev/cu.usbserial-0001
# → otadata 空のときブートローダは app0 (updater) を起動する。
#   その後 §3 の手順 3 で wifi-climate を OTA すればよい
```

> **経緯（2026-07-05）**: no_std (esp-wifi + esp-storage) でのフラッシュ書き込みは
> WiFi 稼働中にハングすることが実機検証で確定（1 セクタ目の消去は成功、直後に
> ロック。poll 戦略に依らず再現）。このため書き込み担当を ESP-IDF ベースの
> updater (`firmware/original-esp32-ota-updater`) に分離した。
> `/switch` → updater → OTA → 復帰のフルサイクルをシリアルレスで実証済み。

## 5. 監視の自動化（任意）

Pi の cron で 5 分ごとに死活監視:

```cron
*/5 * * * * bash /home/ubuntu/raspi-iot-server/scripts/diagnose-device.sh work-room | grep -q '\[NG\]' && echo "ESP32 down $(date)" >> /tmp/esp32-alerts.log
```
